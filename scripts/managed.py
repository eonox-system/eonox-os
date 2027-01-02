"""Compose an offline installer from the OS recipe and a directory of local packages."""
import argparse
import gzip
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

import image
import installer_packages

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PAYLOAD = Path('config/includes.binary/eonox')
INSTALL = 'config/includes.installer/eonox-install'
LATE = 'd-i preseed/late_command string '
COMMAND = LATE + '/bin/sh /eonox-install'


def source(root, name):
    path = root/name
    if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
        raise ValueError(f'Expected a regular file inside the OS checkout: {name}')
    return path


def copy_recipe(job):
    root = image.ROOT
    # A fresh workspace keeps downloads, staging, caches and exports private.
    listing = source(root, 'packages/image-files.txt')
    paths = ['scripts/image.py', 'packages/image-files.txt', 'packages/inputs.json',
             'packages/61-eonox-intel-sriov.cfg']
    paths.extend(p.relative_to(root) for p in image.tuned_profiles())
    for name in listing.read_text().splitlines():
        if Path(name).is_absolute() or '..' in Path(name).parts:
            raise ValueError('Invalid OS overlay path')
        paths.append('image/'+name)
    for name in paths:
        path = source(root, name)
        dest = job/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)


def change(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError('Unexpected OS recipe format: ' + path.name)
    path.write_text(text.replace(old, new))


def check_packages(path, *, single=False):
    payload = installer_packages.select(path, single=single)
    if 'eonoxd' in payload.packages:
        check_contents(payload.packages['eonoxd'].source)
    for pkg in payload.packages.values():
        print(f'Installer payload: {pkg.name} {pkg.version} {pkg.architecture} sha256={pkg.sha256}')
    if 'eonox-updater' in payload.packages:
        if payload.key:
            print('Update verification keyring sha256=' + payload.key_sha256)
        else:
            print('WARNING: No trusted.gpg supplied. Provision the public key before updating.')
    return payload


def check_contents(package):
    # Compare the actual packaged profiles. Do not unpack or run package scripts.
    profiles = {'usr/lib/tuned/profiles/' + p.parent.name + '/tuned.conf': p
                for p in image.tuned_profiles()}
    helper = 'usr/lib/tuned/profiles/eonox-realtime/managed-irqs'
    profiles[helper] = image.ROOT/'image/config/includes.chroot'/helper
    executables = {helper, 'usr/lib/eonoxd/eonoxd', 'usr/lib/eonoxd/hostd'}
    required = set(profiles) | executables | {'etc/eonoxd/backend.env'}
    seen = set()
    with subprocess.Popen(['dpkg-deb', '--fsys-tarfile', package], stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
            for member in archive:
                name = str(Path(member.name))
                if name not in required:
                    continue
                if name in seen or not member.isfile() or not member.size:
                    raise ValueError('Invalid package entry: ' + name)
                seen.add(name)
                if name in executables and not member.mode & 0o111:
                    raise ValueError('Missing executable bit: ' + name)
                if name in profiles:
                    expected = profiles[name].read_bytes()
                    if member.size != len(expected) or archive.extractfile(member).read() != expected:
                        raise ValueError('Packaged TuneD file differs from OS: ' + name)
        # Consume any remaining tar padding before checking the producer.
        while proc.stdout.read(65536):
            pass
        if proc.wait():
            raise ValueError('Failed to read application package')
    if required - seen:
        raise ValueError('Missing package entries: ' + ', '.join(sorted(required - seen)))


def installer_script(hashes):
    script = (HERE/'install-management').read_bytes()
    if script.count(b'@SHA256SUMS@') != 1:
        raise ValueError('Installer must check the package hashes')
    lines = [digest + '  ' + name for name, digest in sorted(hashes.items())]
    return script.replace(b'@SHA256SUMS@', '\n'.join(lines).encode('ascii'))


def add_installer(job, payload):
    overlay = job/'image'
    (overlay/PAYLOAD).mkdir(parents=True)
    for name, path, digest in payload.files():
        dest = overlay/PAYLOAD/name
        shutil.copyfile(path, dest)
        if image.sha(dest) != digest:
            raise ValueError('Installer input changed during preparation: ' + name)
    (overlay/INSTALL).write_bytes(installer_script(payload.hashes()))
    if 'eonox-updater' in payload.packages:
        with (overlay/'config/package-lists/base.list.chroot').open('a') as packages:
            packages.write('\npython3\nsqv\napt\nlibvirt-clients\n')
    preseed = overlay/'config/includes.installer/preseed.cfg'
    if preseed.read_text().count('preseed/late_command') != 1:
        raise ValueError('Unexpected late command count')
    change(preseed, LATE+'/bin/sh /eonox-finalize\n', COMMAND+'\n')
    menu = overlay/'config/hooks/live/0900-boot-menu.hook.binary'
    managed = 'eonoxd' in payload.packages
    label = 'Managed installer' if managed else 'Custom installer'
    title = 'Eonox with management' if managed else 'Eonox with local packages'
    change(menu, ' /  OS only', ' /  '+label)
    for quote in ("menuentry '", 'menu label '):
        change(menu, quote+'Install Eonox OS (text, choose disk manually)',
               quote+'Install '+title+' (choose disk manually)')
    change(overlay/'auto/config', 'Eonox development base - no eonoxd', title)
    change(overlay/'auto/config', 'EONOX_OS_DEV', 'EONOX_MANAGED')
    with (job/'packages/image-files.txt').open('a') as manifest:
        for name in payload.hashes():
            manifest.write(str(PAYLOAD/name)+'\n')
        manifest.write(INSTALL+'\n')


def load_builder(job):
    spec = importlib.util.spec_from_file_location('image', job/'scripts/image.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    return builder


def verify_installer(iso, hashes):
    with tempfile.TemporaryDirectory(dir=iso.parent) as tmp:
        folder = Path(tmp)/'payload'
        image.run(['xorriso', '-osirrox', 'on', '-indev', iso,
                   '-extract', '/eonox', folder],
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if {p.name for p in folder.iterdir()} != set(hashes):
            raise ValueError('Unexpected installer payload file list')
        for name, digest in hashes.items():
            path = folder/name
            if path.is_symlink() or not path.is_file() or image.sha(path) != digest:
                raise ValueError('Installer package hash mismatch: ' + name)
        installer_packages.check_dependencies(iso.parent/'inspection/filesystem.squashfs', folder)
    audit = iso.parent/'inspection'
    preseed = (audit/'installer-preseed.cfg').read_text()
    if [line for line in preseed.splitlines() if 'preseed/late_command' in line] != [COMMAND]:
        raise ValueError('Managed installer late command missing or duplicated')
    initrd = gzip.decompress((audit/'installer-initrd.gz').read_bytes())
    script = subprocess.check_output(
        ['cpio', '-i', '--to-stdout', '--quiet', 'eonox-install', './eonox-install'],
        input=initrd)
    if script != installer_script(hashes):
        raise ValueError('Managed installer script differs from reviewed input')


def private_dir(path):
    if path.resolve() != path:
        raise ValueError('Unexpected output symlink')
    path.mkdir(exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o002:
        raise ValueError('Expected an owner-controlled installer directory: ' + str(path))
    return path


def prepare(payload, intel):
    inputs, kernel = image.resolve_kernel()
    work = private_dir(ROOT/'build')
    job = Path(tempfile.mkdtemp(prefix='managed-', dir=work))
    (job/'.iso-job').touch()
    copy_recipe(job)
    # Pin this isolated job to the verified kernel, including a local rebuild's digest.
    (job/'packages/inputs.json').write_text(json.dumps(inputs, indent=2)+'\n')
    add_installer(job, payload)
    builder = load_builder(job)
    previous = os.environ.get('EONOX_KERNEL_DEB')
    try:
        os.environ['EONOX_KERNEL_DEB'] = str(kernel)
        prepared = builder.prepare(intel, downloads=private_dir(work/'downloads'))
    finally:
        if previous is None:
            del os.environ['EONOX_KERNEL_DEB']
        else:
            os.environ['EONOX_KERNEL_DEB'] = previous
    metadata = {'private_installer': True, 'packages': [p.record() for p in payload.packages.values()],
                'files': payload.hashes(), 'intel_sriov': intel,
                'kernel': inputs['kernel']['version'], 'kernel_sha256': inputs['kernel']['sha256'],
                'recipe_sha256': builder.recipe_hash(intel)}
    # Keep the original application fields for existing manifest consumers.
    if app := payload.packages.get('eonoxd'):
        metadata.update(package=app.name, version=app.version, package_sha256=app.sha256)
    (job/'installer.json').write_text(json.dumps(metadata, indent=2)+'\n')
    return builder, prepared, metadata


def compose(path, intel, *, assemble, single=False):
    with image.iso_lock(ROOT):
        if assemble:
            destination = image.reset_iso(ROOT, 'managed-', 'build', 'installer.json', export='managed')
        payload = check_packages(path, single=single)
        builder, prepared, metadata = prepare(payload, intel)
        if not assemble:
            print('Managed installer prepared. No ISO assembled.')
            return
        iso = builder.assemble(prepared)
        receipt = builder.inspect(iso)
        verify_installer(iso, metadata['files'])
        export_installer(iso, metadata, receipt, destination)


def export_installer(iso, metadata, receipt, destination):
    pending = destination.with_name(f'.{destination.name}-pending')
    pending.mkdir(mode=0o700)
    name = 'eonox-amd64.iso'
    metadata['iso_sha256'] = receipt['iso_sha256']
    (pending/'installer.json').write_text(json.dumps(metadata, indent=2)+'\n')
    (pending/'SHA256SUMS').write_text(metadata['iso_sha256']+'  '+name+'\n')
    shutil.copyfile(iso.parent/'packages.tsv', pending/'live-packages.tsv')
    shutil.move(iso, pending/name)
    pending.rename(destination)
    print('ISO=' + str(destination/name))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('preflight', 'prepare', 'iso'))
    parser.add_argument('--intel-sriov', action='store_true')
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run as an ordinary user. The builder invokes sudo when needed.')
    options = [k for k in ('EONOX_DEBS', 'EONOXD_DEB') if k in os.environ]
    if len(options) != 1 or not os.environ[options[0]].strip():
        parser.error('Supply one EONOX_DEBS directory or omit it for an OS-only build')
    single = options[0] == 'EONOXD_DEB'
    path = Path(os.path.abspath(os.environ[options[0]]))
    if args.action == 'preflight':
        check_packages(path, single=single)
        image.preflight()
    else:
        compose(path, args.intel_sriov, assemble=args.action == 'iso', single=single)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, tarfile.TarError) as error:
        sys.exit('ERROR: ' + str(error))
