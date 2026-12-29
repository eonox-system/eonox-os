"""Build the pinned RT sources as an ordinary user. Never install a package."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_file(path, expected):
    if path.resolve() != path or not path.is_file() or digest(path) != expected:
        raise ValueError(f'Kernel input missing or checksum mismatch: {path.name}')


def check_config(path):
    options = set(path.read_text().splitlines())
    for name in ('PREEMPT_RT', 'PCI_QUIRKS', 'CPU_ISOLATION', 'MODULES'):
        if f'CONFIG_{name}=y' not in options:
            raise ValueError(f'Missing kernel option CONFIG_{name}')


class KernelBuild:
    def __init__(self, root, data):
        self.here = root/'kernel'
        self.cache = root/'downloads/kernel'
        self.arch = data['architecture']
        self.kernel = data['kernel']
        self.name = Path(self.kernel['path']).name
        self.release = self.kernel['release']
        self.version = self.kernel['version']
        self.jobs = int(os.getenv('KERNEL_JOBS') or '4')
        if self.jobs < 1:
            raise ValueError('KERNEL_JOBS must be positive')
        manifest = self.here/'source-provenance.json'
        src = json.loads(manifest.read_text())
        debian = self.kernel['debian_version']
        upstream = debian.split('-', 1)[0]
        if (self.release != f'{upstream}-eonox-rt-{self.arch}'
                or not self.version.startswith(debian+'+eonox')
                or src['source'] != f'linux-source-6.12_{debian}_all.deb'
                or Path(src['rt_patch_url']).name != f'linux_{debian}.debian.tar.xz'):
            raise ValueError('RT sources and recovery kernel must use the same Debian version')
        if (src['release'] != self.release or src['package_version'] != self.version
                or self.kernel['package'] != 'linux-image-'+self.release
                or self.name != f'linux-image-{self.release}_{self.version}_{self.arch}.deb'):
            raise ValueError('Kernel recipe and package identity disagree')
        for key in ('config', 'acs_patch', 'bdf_patch', 'proxmox_style_patch', 'managed_irq_patch'):
            check_file(self.here/src[key], src[key+'_sha256'])
        check_config(self.here/src['config'])
        # The provenance file pins both archives, the config and all local patches.
        self.key = hashlib.sha256(b''.join(
            p.read_bytes() for p in (manifest, self.here/'prepare.sh', self.here/'build.py')
        )).hexdigest()
        self.output = self.cache/self.key
        self.archives = [(src['source_url'], src['source_sha256']),
                         (src['rt_patch_url'], src['rt_debian_tar_sha256'])]
        if Path(src['source_url']).name != src['source']:
            raise ValueError('Kernel source filename mismatch')

    def cached(self):
        if self.output.resolve() != self.output:
            raise ValueError('Unexpected kernel cache symlink')
        if not self.output.exists():
            return None
        receipt = self.output/'kernel.json'
        if receipt.is_symlink() or not receipt.is_file():
            raise ValueError('Incomplete kernel cache')
        record = json.loads(receipt.read_text())
        if set(record) != {'recipe_sha256', 'sha256'} or record['recipe_sha256'] != self.key:
            raise ValueError('Kernel cache recipe mismatch')
        package = self.output/self.name
        check_file(package, record['sha256'])
        return package, record

    def sources(self, fetch):
        # A supplied directory is strictly offline and is never modified.
        supplied = os.getenv('KERNEL_INPUTS')
        inputs = Path(supplied).resolve() if supplied else self.cache/'sources'
        if inputs.resolve() != inputs:
            raise ValueError('Unexpected kernel source cache symlink')
        for url, expected in self.archives:
            path = inputs/Path(url).name
            if not supplied and not path.exists() and not path.is_symlink():
                if not fetch:
                    continue
                inputs.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=inputs) as tmp:
                    download = Path(tmp)/path.name
                    subprocess.run(['curl', '--fail', '--location', '--proto', '=https',
                                    '--retry', '2', '--output', download, url], check=True)
                    check_file(download, expected)
                    download.rename(path)
            check_file(path, expected)
        return inputs

    def prerequisites(self):
        tools = ('make gcc bc bison flex rsync openssl patch xz tar depmod cpio '
                 'dpkg-deb dpkg-buildpackage fakeroot dh')
        missing = [name for name in tools.split() if not shutil.which(name)]
        for header, package in [('libelf.h', 'libelf-dev'), ('openssl/ssl.h', 'libssl-dev')]:
            if not (Path('/usr/include')/header).is_file():
                missing.append(package)
        if not os.getenv('KERNEL_INPUTS') and not shutil.which('curl'):
            missing.append('curl')
        if missing:
            raise ValueError('Missing kernel build tools: '+', '.join(missing)+'. See kernel/README.md')
        self.sources(fetch=False)

    def compile(self, inputs, work):
        subprocess.run([self.here/'prepare.sh', inputs, work], check=True)
        tree = work/'linux-source-6.12'
        # Do not inherit an outer make jobserver, output directory or release.
        env = {k: os.environ[k] for k in ('HOME', 'PATH', 'TMPDIR') if k in os.environ}
        env.update(LC_ALL='C', KBUILD_BUILD_USER='eonox', KBUILD_BUILD_HOST='builder',
                   DEBFULLNAME='Eonox kernel builder', DEBEMAIL='builder@example.invalid',
                   KDEB_PKGVERSION=self.version, KDEB_COMPRESS='xz')
        def run(*cmd):
            subprocess.run(cmd, check=True, cwd=tree, env=env)
        run('make', 'olddefconfig')
        check_config(tree/'.config')
        run('make', 'prepare')
        release = subprocess.check_output(['make', '-s', 'kernelrelease'], cwd=tree, env=env, text=True)
        if release.strip() != self.release:
            raise ValueError('Unexpected compiled kernel release')
        run('make', 'run-command', 'KBUILD_RUN_COMMAND=./scripts/package/mkdebian')
        run('dpkg-buildpackage', '--build=binary', '--no-pre-clean', '--no-sign',
            '-j'+str(self.jobs), '-a'+self.arch)
        return work/self.name

    def build(self, verify_package):
        self.prerequisites()
        inputs = self.sources(fetch=True)
        # Keep the transient module signing key and source tree outside Git.
        with tempfile.TemporaryDirectory(prefix='eonox-kernel-') as tmp:
            work = Path(tmp)/'work'
            package = self.compile(inputs, work)
            if package.is_symlink() or not package.is_file():
                raise ValueError('Missing built kernel package')
            verify_package(package, self.kernel, self.arch)
            unpacked = work/'verify'
            subprocess.run(['dpkg-deb', '-x', package, unpacked], check=True)
            check_config(unpacked/'boot'/('config-'+self.release))
            image = unpacked/'boot'/('vmlinuz-'+self.release)
            if image.is_symlink() or not image.is_file() or not image.stat().st_size:
                raise ValueError('Kernel package is missing the boot image')
            if not any(module.is_file() and not module.is_symlink() and module.stat().st_size
                       for base in ('usr/lib/modules', 'lib/modules')
                       for module in (unpacked/base/self.release/'kernel').rglob('*.ko*')):
                raise ValueError('Kernel package is missing the module tree')
            record = {'recipe_sha256': self.key, 'sha256': digest(package)}
            with tempfile.TemporaryDirectory(dir=self.cache) as staging:
                pending = Path(staging)/'ready'
                pending.mkdir()
                shutil.copyfile(package, pending/self.name)
                check_file(pending/self.name, record['sha256'])
                (pending/'kernel.json').write_text(json.dumps(record, indent=2)+'\n')
                pending.rename(self.output)
        return self.cached()
