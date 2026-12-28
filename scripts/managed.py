"""Compose an offline installer from the OS recipe and a supplied application package."""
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

HERE = Path(__file__).resolve().parent
PACKAGE = 'config/includes.binary/eonox/eonoxd.deb'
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


def check_package(package):
    if package.is_symlink() or not package.is_file():
        raise ValueError('Expected a regular eonoxd package')
    digest = image.sha(package)
    for key, expected in [('Package', 'eonoxd'), ('Architecture', 'amd64')]:
        if image.output(['dpkg-deb', '-f', package, key]).strip() != expected:
            raise ValueError('Wrong package ' + key)
    version = image.output(['dpkg-deb', '-f', package, 'Version']).strip()
    image.run(['dpkg', '--validate-version', version])
    check_contents(package)
    return version, digest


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


def add_installer(job, package, sha):
    overlay = job/'image'
    deb = overlay/PACKAGE
    deb.parent.mkdir(parents=True)
    shutil.copyfile(package, deb)
    if image.sha(deb) != sha:
        raise ValueError('Package changed during preparation')
    script = (HERE/'install-management').read_text()
    if script.count('@SHA256@') != 1:
        raise ValueError('Installer must check the package hash')
    (overlay/INSTALL).write_text(script.replace('@SHA256@', sha))
    preseed = overlay/'config/includes.installer/preseed.cfg'
    if preseed.read_text().count('preseed/late_command') != 1:
        raise ValueError('Unexpected late command count')
    change(preseed, LATE+'in-target /usr/lib/eonox/finalize-install\n', COMMAND+'\n')
    menu = overlay/'config/hooks/live/0900-boot-menu.hook.binary'
    change(menu, ' /  OS only', ' /  Managed installer')
    for quote in ("menuentry '", 'menu label '):
        change(menu, quote+'Install Eonox OS (text, choose disk manually)',
               quote+'Install Eonox with management (choose disk manually)')
    change(overlay/'auto/config', 'Eonox development base - no eonoxd', 'Eonox with management')
    change(overlay/'auto/config', 'EONOX_OS_DEV', 'EONOX_MANAGED')
    with (job/'packages/image-files.txt').open('a') as manifest:
        manifest.write(PACKAGE+'\n'+INSTALL+'\n')


def load_builder(job):
    spec = importlib.util.spec_from_file_location('image', job/'scripts/image.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    return builder


def verify_installer(iso, sha):
    with tempfile.TemporaryDirectory(dir=iso.parent) as tmp:
        deb = Path(tmp)/'payload.deb'
        image.run(['xorriso', '-osirrox', 'on', '-indev', iso,
                   '-extract', '/eonox/eonoxd.deb', deb],
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if image.sha(deb) != sha:
            raise ValueError('Installer package hash mismatch')
    audit = iso.parent/'inspection'
    preseed = (audit/'installer-preseed.cfg').read_text()
    if [line for line in preseed.splitlines() if 'preseed/late_command' in line] != [COMMAND]:
        raise ValueError('Managed installer late command missing or duplicated')
    initrd = gzip.decompress((audit/'installer-initrd.gz').read_bytes())
    script = subprocess.check_output(
        ['cpio', '-i', '--to-stdout', '--quiet', 'eonox-install', './eonox-install'],
        input=initrd)
    if script != (HERE/'install-management').read_bytes().replace(b'@SHA256@', sha.encode()):
        raise ValueError('Managed installer script differs from reviewed input')


def private_dir(path):
    if path.resolve() != path:
        raise ValueError('Unexpected output symlink')
    path.mkdir(exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o002:
        raise ValueError('Expected an owner-controlled installer directory: ' + str(path))
    return path


def installer_root(package):
    # Preserve the existing export, cleanup scope and package cache for the
    # standard workspace. An arbitrary .deb never selects a cleanup directory.
    sibling = image.ROOT.parent/'eonoxd'
    if package.parent == sibling/'dist' and sibling.is_dir():
        if sibling.resolve() != sibling:
            raise ValueError('Unexpected installer root symlink')
        return sibling
    return private_dir(private_dir(image.ROOT/'.local')/'managed')


def prepare(root, package, intel):
    version, digest = check_package(package)
    inputs, kernel = image.resolve_kernel()
    work = private_dir(root/'build')
    job = Path(tempfile.mkdtemp(prefix='iso-', dir=work))
    (job/'.iso-job').touch()
    copy_recipe(job)
    # Pin this isolated job to the verified kernel, including a local rebuild's digest.
    (job/'packages/inputs.json').write_text(json.dumps(inputs, indent=2)+'\n')
    add_installer(job, package, digest)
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
    metadata = {'private_installer': True, 'package': 'eonoxd', 'version': version,
                'package_sha256': digest, 'intel_sriov': intel,
                'kernel': inputs['kernel']['version'], 'kernel_sha256': inputs['kernel']['sha256'],
                'recipe_sha256': builder.recipe_hash(intel)}
    (job/'installer.json').write_text(json.dumps(metadata, indent=2)+'\n')
    return builder, prepared, metadata


def compose(package, intel, *, assemble):
    root = installer_root(package)
    with image.iso_lock(root):
        if assemble:
            destination = image.reset_iso(root, 'iso-', 'build', 'installer.json')
        builder, prepared, metadata = prepare(root, package, intel)
        if not assemble:
            print('Managed installer prepared. No ISO assembled.')
            return
        iso = builder.assemble(prepared)
        receipt = builder.inspect(iso)
        verify_installer(iso, metadata['package_sha256'])
        export_installer(iso, metadata, receipt, destination)


def export_installer(iso, metadata, receipt, destination):
    pending = destination.parent/'.iso-pending'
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
    value = os.getenv('EONOXD_DEB', '')
    if not value.strip():
        parser.error('Supply EONOXD_DEB or omit it entirely for an OS-only build')
    package = Path(os.path.abspath(value))
    if args.action == 'preflight':
        version, digest = check_package(package)
        image.preflight()
        print(f'Installer payload: eonoxd {version} sha256={digest}')
    else:
        compose(package, args.intel_sriov, assemble=args.action == 'iso')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, tarfile.TarError) as error:
        sys.exit('ERROR: ' + str(error))
