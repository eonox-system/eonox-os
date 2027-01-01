#!/usr/bin/env python3
"""Prepare/build/audit an OS-only image; never install it or access host disks."""
import argparse
from contextlib import contextmanager
import fcntl
import gzip
import hashlib
import json
import os
import re
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
os.environ['PATH'] = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
INPUTS = ROOT / 'packages/inputs.json'
MENU = Path('config/hooks/live/0900-boot-menu.hook.binary')
LIVE_CONSOLE = Path('config/includes.binary/live/eonox-console')
CONSOLE_POLICY = 'etc/systemd/system.conf.d/80-eonox-console.conf'
ISSUE = Path('config/includes.chroot/etc/issue')
INSTALLER = Path('config/includes.installer')
SPLASH = 'etc/rcS.d/S90eonox'
BASE_GRUB = Path('config/includes.chroot/etc/default/grub.d/60-eonox.cfg')
INTEL_GRUB = Path('etc/default/grub.d/61-eonox-intel-sriov.cfg')
INTEL_INPUT = ROOT/'packages'/INTEL_GRUB.name
INTEL_ARGS = ('intel_iommu=on', 'pci=assign-busses')
TOOLS = ('lb', 'debootstrap', 'xorriso', 'mksquashfs', 'unsquashfs', 'mformat',
         'mkfs.vfat', 'cpio', 'unshare', 'dpkg-deb', 'sudo')


def inhibitor():
    # A Docker runner has no host logind session. Keep the mount/PID
    # namespaces and the same privileged payload checks in both cases.
    if os.environ.get('EONOX_CONTAINER') == '1':
        return []
    return ['systemd-inhibit', '--what=sleep:idle', '--who=eonox builder',
            '--why=Image assembly']


def run(args, **kw):
    return subprocess.run([str(a) for a in args], check=True, **kw)


def output(args, **kw):
    return subprocess.check_output([str(a) for a in args], text=True, **kw)


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def forbidden_image_paths(listing):
    # OS helpers live in /usr/lib/eonox; the application owns /usr/lib/eonoxd.
    # Match complete path components rather than rejecting the shared prefix.
    directories = [root + name for root in ('/usr/lib/', '/etc/', '/var/lib/')
                   for name in ('eonoxd', 'eonox-updater', 'virtmd', 'vmplatform')]
    if any(re.search(re.escape(path) + r'(?:/|\s|$)', listing) for path in directories):
        return True
    return bool(re.search(r'/(?:(?:eonoxd|virtmd|vmplatform)(?:-agent)?\.service|x710_noari\.ko(?:\.(?:xz|zst|gz))?)(?:\s|$)', listing))


def manifest_inputs():
    data = json.loads(INPUTS.read_text())
    if data.get('eonoxd_included') is not False:
        raise ValueError('This recipe supports only the OS-only milestone')
    kernel = data['kernel']
    if 'sha256' in kernel and not re.fullmatch('[0-9a-f]{64}', kernel['sha256'] or ''):
        raise ValueError('RT kernel needs a verified SHA-256 pin. See kernel/README.md.')
    return data


def verify_package(path, kernel, architecture):
    for field, value in [('Package', kernel['package']), ('Version', kernel['version']),
                         ('Architecture', architecture)]:
        if output(['dpkg-deb', '-f', path, field]).strip() != value:
            raise ValueError('Kernel ' + field + ' mismatch')


def inputs():
    data = manifest_inputs()
    kernel = data['kernel']
    path = Path(os.environ.get('EONOX_KERNEL_DEB') or ROOT/kernel['path']).resolve()
    if not path.is_file():
        raise ValueError('Missing RT kernel package. See kernel/README.md or set KERNEL_DEB when running make.')
    # Local module signing makes each rebuild's digest specific to the builder.
    # Only trust an explicit reference pin or the matching local build receipt.
    if 'sha256' not in kernel:
        cached = kernel_recipe(data).cached()
        if cached is None:
            raise ValueError('No verified digest for KERNEL_DEB. Build the matching kernel first.')
        kernel.update(cached[1])
    if sha(path) != kernel['sha256']:
        raise ValueError('Kernel checksum mismatch: ' + str(path))
    verify_package(path, kernel, data['architecture'])
    return data, path


def kernel_recipe(data):
    recipe = runpy.run_path(str(ROOT/'kernel/build.py'))['KernelBuild'](ROOT, data)
    # Parallelism is local to this invocation, independent of the cached recipe.
    if not os.getenv('KERNEL_JOBS'):
        recipe.jobs = int(output(['nproc']))
    return recipe


def resolve_kernel(*, check_only=False):
    if os.environ.get('EONOX_KERNEL_DEB'):
        return inputs()
    if os.geteuid() == 0:
        raise ValueError('Run the kernel builder as an ordinary user')
    data = manifest_inputs()
    if output(['dpkg', '--print-architecture']).strip() != data['architecture']:
        raise ValueError('Native amd64 kernel builder required')
    recipe = kernel_recipe(data)
    if check_only:
        cached = recipe.cached()
        if cached is None:
            recipe.prerequisites()
            return data, None
    else:
        if recipe.cache.resolve() != recipe.cache:
            raise ValueError('Unexpected kernel cache symlink')
        recipe.cache.mkdir(parents=True, mode=0o700, exist_ok=True)
        with iso_lock(recipe.cache):
            cached = recipe.cached() or recipe.build(verify_package)
    package, record = cached
    data['kernel'].update(record)
    verify_package(package, data['kernel'], data['architecture'])
    return data, package


def expected_kernel(selected):
    # A rebuild can have a new module signing key. Resolve its digest from
    # the local recipe cache, never from an ISO or a staged manifest alone.
    data = json.loads(INPUTS.read_text())
    kernel = data['kernel']
    if 'recipe_sha256' in selected and 'recipe_sha256' not in kernel:
        cached = kernel_recipe(data).cached()
        if cached is None:
            raise ValueError('Missing kernel build receipt')
        kernel.update(cached[1])
    return kernel


def builder_version():
    return output(['dpkg-query', '-W', '-f=${Version}', 'live-build']).strip()


def preflight(*, prepare_kernel=False):
    data = manifest_inputs()
    missing = [x for x in (*TOOLS, *inhibitor()[:1]) if not shutil.which(x)]
    free = shutil.disk_usage(ROOT).free
    errors = []
    if missing:
        errors.append('Missing tools: ' + ', '.join(missing))
    if free < 12 * 1024**3:
        errors.append('Need at least 12 GiB free for this development recipe')
    if output(['dpkg', '--print-architecture']).strip() != data['architecture']:
        errors.append('Native amd64 build host required')
    if shutil.which('lb') and builder_version() != data['live_build_version']:
        errors.append('live-build version differs from packages/inputs.json')
    package = None
    if not errors:
        data, package = resolve_kernel(check_only=not prepare_kernel)
    print(json.dumps({'free_gib': round(free/1024**3, 2), 'missing': missing,
                      'errors': errors, 'kernel_hash_verified': package is not None,
                      'eonoxd_in_live_root': False}, indent=2))
    if errors:
        raise SystemExit(1)
    return data, package


def tuned_profiles():
    source = ROOT/'tuned'
    profiles = [source/name/'tuned.conf' for name in ('eonox-realtime', 'eonox-default')]
    if any(p.resolve() != p or not p.is_file() for p in profiles):
        raise ValueError('Expected both static TuneD profiles inside this checkout')
    return profiles


def recipe_hash(intel_sriov=False):
    h = hashlib.sha256()
    h.update(Path(__file__).read_bytes())
    h.update(b'intel-sriov' if intel_sriov else b'standard')
    for base in ('image', 'packages', 'kernel'):
        for p in sorted((ROOT/base).rglob('*')):
            if p.is_symlink():
                raise ValueError('Unexpected symlink in recipe')
            if p.is_file():
                h.update(str(p.relative_to(ROOT)).encode() + b'\0' + p.read_bytes())
    for profile in tuned_profiles():
        h.update(profile.parent.name.encode() + b'\0' + profile.read_bytes())
    return h.hexdigest()


def boot_menu(intel_sriov):
    source = (ROOT/'image'/MENU).read_text()
    if not intel_sriov:
        return source
    # Keep the installer's PCI enumeration consistent with the target so
    # device names used for management networking can survive the first boot.
    # Arguments before --- are installer-only. GRUB owns the installed policy.
    for anchor, replacement in (
        ('priority=high ---', 'priority=high pci=assign-busses ---'),
        (' pcie_acs_override=', ' ' + ' '.join(INTEL_ARGS) + ' pcie_acs_override='),
    ):
        if source.count(anchor) != 2:
            raise ValueError('Expected one BIOS and one UEFI menu entry for '+anchor)
        source = source.replace(anchor, replacement)
    return source


def stage_boot_policy(build, intel_sriov):
    (build/MENU).write_text(boot_menu(intel_sriov))
    shutil.copyfile(build/ISSUE, build/INSTALLER/'eonox-banner')
    (build/INSTALLER/SPLASH).chmod(0o755)
    if intel_sriov:
        shutil.copy2(INTEL_INPUT, build/'config/includes.chroot'/INTEL_GRUB)


def stage_image(build):
    # Ignore all other files, including untracked local credentials and caches.
    base = ROOT/'image'
    for name in (ROOT/'packages/image-files.txt').read_text().splitlines():
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or not relative.parts:
            raise ValueError('Unsafe image manifest path')
        source = base/relative
        if source.resolve() != source or not source.is_file():
            raise ValueError('Expected a regular image input: ' + name)
        dest = build/relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        dest.chmod(0o755 if source.stat().st_mode & 0o111 else 0o644)


@contextmanager
def iso_lock(root):
    # Lock the checkout itself so clearing generated directories cannot drop the lock.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another ISO job is running in this checkout') from None
        yield
    finally:
        os.close(fd)


def remove_job(path, *, work=False):
    if path.resolve() != path or not path.is_dir():
        raise ValueError(f'Unsafe ISO directory: {path}')
    for line in Path('/proc/self/mountinfo').read_text(errors='surrogateescape').splitlines():
        mount = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4])
        if Path(mount).is_relative_to(path):
            raise ValueError(f'Mounted filesystem in ISO directory: {path}')
    try:
        shutil.rmtree(path)
    except PermissionError:
        if not work:
            raise
        # live-build leaves root-owned chroots. Anchor removal in the validated
        # parent and never follow a link or cross into a different filesystem.
        # A partial rmtree may have removed the manifest before reaching the
        # chroot. Keep the job identifiable if the user cancels sudo.
        marker = path/'.iso-job'
        if not marker.exists():
            marker.touch(exist_ok=False)
        run(['sudo', '--', '/usr/bin/rm', '-rf', '--one-file-system', '--preserve-root=all',
             '--', path.name], cwd=path.parent)


def reset_iso(root, prefix, work_dir, manifest, *, keep=None, export='iso'):
    """Retire only our exports and generated jobs. Leave packages and caches alone."""
    dist = root/'dist'
    work = root/work_dir
    for directory in (dist, work):
        if directory.resolve() != directory:
            raise ValueError(f'Unexpected ISO directory link: {directory}')
        directory.mkdir(mode=0o700, exist_ok=True)
    generated = re.compile(re.escape(prefix) + r'[a-z0-9_]{8}')
    for directory in (dist, work):
        for path in list(directory.iterdir()):
            if path == keep:
                continue
            if directory == dist and path.name in (export, f'.{export}-pending'):
                if path.is_symlink() or not path.is_dir():
                    raise ValueError(f'Unsafe ISO directory: {path}')
                if path.name == export and any(path.iterdir()) and (
                        (path/manifest).is_symlink() or not (path/manifest).is_file()):
                    raise ValueError(f'Unrecognized ISO output: {path}')
                remove_job(path)
            elif generated.fullmatch(path.name) and not path.is_symlink():
                markers = [path/manifest]
                if directory == work:
                    markers.append(path/'.iso-job')
                if any(m.is_file() and not m.is_symlink() for m in markers):
                    remove_job(path, work=directory == work)
    return dist/export


def prepare(intel_sriov=False, *, downloads=None):
    data, kernel = preflight(prepare_kernel=True)
    active = ROOT/'build-active'
    active.mkdir(exist_ok=True)
    if active.is_symlink():
        raise ValueError('Active build root must be a real directory')
    build = Path(tempfile.mkdtemp(prefix='base-', dir=active))
    (build/'.iso-job').touch()
    stage_image(build)
    stage_boot_policy(build, intel_sriov)
    # Bootstrap cache identity changes when the minbase include set changes.
    # Keep apt-utils in the raw bootstrap: live-build's binary stage installs
    # tools with --no-upgrade and otherwise cannot pair security apt-utils with
    # an older cached apt. Signed payload updates still run normally.
    cache = (downloads or ROOT/'downloads')/'live-build-cache-aptutils-v1'
    if cache.resolve() != cache:
        raise ValueError('Unexpected cache directory link')
    cache.mkdir(parents=True, exist_ok=True)
    (build/'cache').symlink_to(cache)
    for p in (build/'auto').rglob('*'):
        if p.is_file():
            p.chmod(0o755)
    for p in (build/'config/hooks').rglob('*.hook.*'):
        p.chmod(0o755)
    packages = build/'config/packages.chroot'
    packages.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(kernel, packages/Path(data['kernel']['path']).name)
    for source in tuned_profiles():
        dest = build/'config/includes.chroot/etc/tuned/profiles'/source.parent.name
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest/'tuned.conf')
    includes = build/'config/includes.chroot/usr/share/eonox'
    includes.mkdir(parents=True, exist_ok=True)
    manifest = {'inputs': data, 'recipe_sha256': recipe_hash(intel_sriov),
                'intel_sriov': intel_sriov,
                'live_build_version': builder_version(),
                'created_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                'repository_policy': 'signed rolling trixie; resolved package manifest recorded',
                'eonoxd_included': False}
    (build/'build-inputs.json').write_text(json.dumps(manifest, indent=2)+'\n')
    shutil.copy2(build/'build-inputs.json', includes/'build-inputs.json')
    run(['lb', 'config'], cwd=build)
    build_path(build)
    print('BUILD_DIRECTORY=' + str(build), flush=True)
    return build


def build_path(value):
    path = Path(value).resolve()
    if (ROOT/'build-active').is_symlink() or path.parent != (ROOT/'build-active').resolve() or not (path/'build-inputs.json').is_file():
        raise ValueError('Expected a prepared directory directly under build-active')
    saved = json.loads((path/'build-inputs.json').read_text())
    intel_sriov = saved.get('intel_sriov', False)
    if not isinstance(intel_sriov, bool) or saved['recipe_sha256'] != recipe_hash(intel_sriov):
        raise ValueError('Recipe changed since prepare; prepare a new build directory')
    overlay = path/'config/includes.chroot'
    grub = overlay/INTEL_GRUB
    for staged, source in [(ISSUE, ISSUE), (INSTALLER/'eonox-banner', ISSUE),
                           (INSTALLER/SPLASH, INSTALLER/SPLASH)]:
        if (path/staged).read_bytes() != (ROOT/'image'/source).read_bytes():
            raise ValueError('Staged Eonox banner differs from the recipe')
    if (json.loads((overlay/'usr/share/eonox/build-inputs.json').read_text()) != saved
            or (path/MENU).read_text() != boot_menu(intel_sriov)
            or (path/BASE_GRUB).read_bytes() != (ROOT/'image'/BASE_GRUB).read_bytes()
            or grub.exists() != intel_sriov
            or (intel_sriov and grub.read_bytes() != INTEL_INPUT.read_bytes())):
        raise ValueError('Staged PCI boot policy differs from the prepared image')
    # Never run a modified overlay or package as root after preparation.
    verify_payload(path)
    return path


def verify_payload(build):
    selected = json.loads((build/'build-inputs.json').read_text())['inputs']['kernel']
    kernel = expected_kernel(selected)
    if selected != kernel or not kernel.get('sha256'):
        raise ValueError('Staged kernel identity changed')
    packages = build/'config/packages.chroot'
    deb = packages/Path(kernel['path']).name
    if deb.is_symlink() or set(packages.glob('*.deb')) != {deb} or sha(deb) != kernel['sha256']:
        raise ValueError('Staged kernel package changed')
    for profile in tuned_profiles():
        target = build/'config/includes.chroot/etc/tuned/profiles'/profile.parent.name/'tuned.conf'
        if target.is_symlink() or target.read_bytes() != profile.read_bytes():
            raise ValueError('Staged TuneD profile changed')
    listed = (ROOT/'packages/image-files.txt').read_text().splitlines()
    for folder in ('config/includes.binary', 'config/includes.installer', 'config/includes.chroot'):
        for path in (build/folder).rglob('*'):
            if path.is_symlink():
                raise ValueError('Unexpected symlink in staged overlay')
            if not path.is_dir() and str(path.relative_to(build)) not in listed and path not in {
                build/INSTALLER/'eonox-banner', build/'config/includes.chroot'/INTEL_GRUB,
                build/'config/includes.chroot/usr/share/eonox/build-inputs.json',
                *(build/'config/includes.chroot/etc/tuned/profiles'/p.parent.name/'tuned.conf'
                  for p in tuned_profiles())
            }:
                raise ValueError('Unexpected staged overlay input: ' + path.name)
    for name in listed:
        if Path(name) == MENU:
            continue  # Validated against the selected boot policy by build_path.
        staged = build/name
        if staged.resolve() != staged or sha(staged) != sha(ROOT/'image'/name):
            raise ValueError('Staged recipe input changed: ' + name)


def ensure_unstarted(path):
    if (path/'build-started.json').exists() or (path/'.build/bootstrap').exists():
        raise ValueError('Build tree already used; prepare a fresh directory with cached downloads')


def build(value, inner=False):
    if os.geteuid() != 0:
        raise ValueError('Build needs root for the disposable chroot; use sudo')
    path = build_path(value)
    if not inner:
        # Mount propagation cannot expose chroot mounts to the workstation.
        run([*inhibitor(), 'unshare', '--mount', '--pid', '--fork',
             '--mount-proc', '--propagation', 'private', sys.executable,
             Path(__file__).resolve(), '_build', path])
        return
    if (path/'build-complete.json').exists():
        raise ValueError('Build already completed; inspect/reuse its artifact')
    ensure_unstarted(path)
    # The caller may protect private receipts with umask 077. Generated OS
    # directories need normal traversal permissions for unprivileged services.
    os.umask(0o022)
    (path/'build-started.json').write_text(json.dumps({
        'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())})+'\n')
    env = dict(os.environ, DEBIAN_FRONTEND='noninteractive')
    with (path/'build.log').open('a') as log:
        run(['lb', 'build'], cwd=path, env=env, stdout=log, stderr=subprocess.STDOUT)


def assemble(path):
    # Export and inspect as the invoking user, even for an interrupted build.
    start = time.monotonic()
    run(['sudo', '--', sys.executable, Path(__file__).resolve(), '_assemble', path])
    images = list(path.glob('*.hybrid.iso'))
    if len(images) != 1 or images[0].is_symlink() or not images[0].is_file():
        raise ValueError('Expected exactly one regular hybrid ISO')
    dest = ROOT/'dist/.iso-pending'
    dest.mkdir(parents=True, exist_ok=False)
    image = dest/'eonox-base-trixie-amd64.iso'
    shutil.copy2(images[0], image)
    images[0].unlink()
    for p in path.glob('*.packages'):
        shutil.copy2(p, dest/p.name)
    shutil.copy2(path/'build-inputs.json', dest/'build-inputs.json')
    checksum = sha(image)
    (dest/'SHA256SUMS').write_text(checksum+'  '+image.name+'\n')
    receipt = {'iso': image.name, 'sha256': checksum,
               'intel_sriov': json.loads((path/'build-inputs.json').read_text())['intel_sriov'],
               'seconds': round(time.monotonic()-start, 2),
               'eonoxd_in_live_root': False,
               'installer_payload': (path/'config/includes.binary/eonox').is_dir()}
    (path/'build-complete.json').write_text(json.dumps(receipt, indent=2)+'\n')
    print(json.dumps(receipt, indent=2), flush=True)
    return image


def check_live_console(args, installer, firmware):
    # live-config and the independent systemd getty generator must agree.
    expected = [] if installer else [
        'boot=live', 'components', 'live-config.nocomponents=user-setup,sudo',
        'live-config.username=live', 'live-config.hooks=file:///run/live/medium/live/eonox-console']
    keys = {'boot', 'components', 'nocomponents', 'username', 'hooks', 'noautologin', 'nottyautologin'}
    actual = [arg for arg in args if arg.removeprefix('live-config.').split('=', 1)[0] in keys]
    if actual != expected:
        raise ValueError('Incorrect live console settings in '+firmware+' boot menu')


def check_acs_menus(bios, uefi, selector, intel_sriov=False):
    """Verify live console and PCI policy on both firmware paths."""
    for name, menu, rt, installer in [
            ('BIOS', bios, 'initrd=/live/initrd1.img', 'initrd=/install/initrd.gz'),
            ('UEFI', uefi, '/live/vmlinuz1', '/install/vmlinuz')]:
        lines = [line.split() for line in menu.splitlines()
                 if line.strip().startswith(('append ', 'linux '))]
        if len(lines) != 3 or any(sum(token in line for line in lines) != 1
                                  for token in (rt, installer)):
            raise ValueError('Missing or ambiguous '+name+' boot entries')
        for line in lines:
            check_live_console(line, installer in line, name)
            flags = [arg for arg in line if arg.startswith('pcie_acs_override=')]
            expected = ['pcie_acs_override='+selector] if selector and rt in line else []
            if flags != expected:
                raise ValueError('Incorrect ACS override in '+name+' boot menu')
            pci = [arg for arg in line if arg.startswith(('intel_iommu=', 'pci='))]
            wanted = []
            if intel_sriov and rt in line:
                wanted = list(INTEL_ARGS)
            elif intel_sriov and installer in line:
                wanted = ['pci=assign-busses']
                if '---' not in line or wanted[0] not in line[:line.index('---')]:
                    raise ValueError('Incorrect PCI arguments in '+name+' installer')
            if pci != wanted:
                raise ValueError('Incorrect PCI arguments in '+name+' boot menu')


def check_installer(initrd, issue):
    archive = gzip.decompress(initrd.read_bytes())

    def extract(name):
        return subprocess.check_output(
            ['cpio', '--extract', '--to-stdout', '--quiet', name, './'+name],
            input=archive, stderr=subprocess.DEVNULL).decode()

    if issue != (ROOT/'image'/ISSUE).read_text() or extract('eonox-banner') != issue:
        raise ValueError('Installer and login must display the Eonox banner')
    if extract(SPLASH) != (ROOT/'image'/INSTALLER/SPLASH).read_text():
        raise ValueError('Eonox installer startup script missing or modified')
    if extract('eonox-finalize') != (ROOT/'image'/INSTALLER/'eonox-finalize').read_text():
        raise ValueError('Installer account finalizer missing or modified')
    return extract('preseed.cfg')


def check_kernel_identity(kernel, grub):
    expected = expected_kernel(kernel)
    if kernel != expected or not kernel.get('sha256'):
        raise ValueError('ISO kernel differs from the selected RT kernel')
    default = 'GRUB_DEFAULT="gnulinux-'+expected['release']+'-advanced-${GRUB_DEVICE_UUID}"'
    if [line for line in grub.splitlines() if line.startswith('GRUB_DEFAULT=')] != [default]:
        raise ValueError('Installed GRUB default does not select the RT kernel')


def check_recovery_kernel(kernel, records):
    version = kernel['debian_version']
    release = version.split('-', 1)[0] + '+deb13-amd64'
    expected = {f'linux-image-amd64\t{version}\tamd64',
                f'linux-image-{release}\t{version}\tamd64',
                f"{kernel['package']}\t{kernel['version']}\tamd64"}
    installed = {line for line in records if line.startswith('linux-image-')}
    if installed != expected:
        raise ValueError('Expected only the Eonox RT and Debian recovery kernels for '+version)
    return release


def check_live_kernels(image, squash, rt, recovery):
    # BIOS and UEFI use the numbered files. Check them against the exact
    # kernel binaries Debian Installer copies from the live filesystem.
    with tempfile.TemporaryDirectory(dir=squash.parent) as tmp:
        for number, release in enumerate((rt, recovery), 1):
            name = f'vmlinuz{number}'
            target = Path(tmp)/name
            run(['xorriso', '-osirrox', 'on', '-indev', image, '-extract', '/live/'+name, target],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            installed = subprocess.check_output(['unsquashfs', '-cat', squash, 'boot/vmlinuz-'+release])
            if target.is_symlink() or not installed or target.read_bytes() != installed:
                raise ValueError(f'Live {name} differs from installed kernel {release}')


def check_console_reboot_policy(listing, policy):
    mask = 'squashfs-root/etc/systemd/system/ctrl-alt-del.target -> /dev/null'
    if not any(line.endswith(' ' + mask) for line in listing.splitlines()):
        raise ValueError('Ctrl+Alt+Del target is not masked')
    if policy != (ROOT/'image/config/includes.chroot'/CONSOLE_POLICY).read_text():
        raise ValueError('Ctrl+Alt+Del burst policy differs from the recipe')


def inspect(value):
    image = Path(value).resolve()
    if not image.is_file() or not image.is_relative_to(ROOT/'dist'):
        raise ValueError('Expected an ISO file under dist')
    audit = image.parent/'inspection'
    audit.mkdir(exist_ok=True)
    squash = audit/'filesystem.squashfs'
    if squash.exists():
        squash.unlink()
    run(['xorriso', '-osirrox', 'on', '-indev', image,
         '-extract', '/live/filesystem.squashfs', squash],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def cat(name):
        return output(['unsquashfs', '-cat', squash, name])
    manifest = json.loads(cat('usr/share/eonox/build-inputs.json'))
    kernel = manifest['inputs']['kernel']
    selector = kernel.get('acs_boot_default')
    intel_sriov = manifest.get('intel_sriov', False)
    with tempfile.TemporaryDirectory(dir=audit) as work:
        bios, uefi = Path(work)/'isolinux.cfg', Path(work)/'grub.cfg'
        console = Path(work)/'eonox-console'
        run(['xorriso', '-osirrox', 'on', '-indev', image,
             '-extract', '/isolinux/isolinux.cfg', bios,
             '-extract', '/live/eonox-console', console,
             '-extract', '/boot/grub/grub.cfg', uefi],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if console.is_symlink() or console.read_bytes() != (ROOT/'image'/LIVE_CONSOLE).read_bytes():
            raise ValueError('Live console hook differs from the recipe')
        check_acs_menus(bios.read_text(), uefi.read_text(), selector, intel_sriov)
    if any(line.startswith('live:') for line in cat('etc/passwd').splitlines()):
        raise ValueError('Live console account must not be in the installed filesystem')
    grub = cat('etc/default/grub.d/60-eonox.cfg')
    check_kernel_identity(kernel, grub)
    if selector and 'pcie_acs_override='+selector not in grub:
        raise ValueError('Installed GRUB ACS default missing')
    # Read the final database, after live-build has removed build-only tools.
    # The embedded hook-time list precedes that cleanup and is only diagnostic.
    records = []
    for stanza in cat('var/lib/dpkg/status').split('\n\n'):
        fields = dict(line.split(': ', 1) for line in stanza.splitlines()
                      if ': ' in line and not line.startswith((' ', '\t')))
        if fields.get('Status') == 'install ok installed':
            records.append('\t'.join(fields[key] for key in ('Package', 'Version', 'Architecture')))
    packages = '\n'.join(sorted(records))+'\n'
    names = {line.split('\t')[0].split(':')[0] for line in packages.splitlines()}
    if {'eonoxd', 'eonox-updater', 'virtmd', 'vmplatform'} & names:
        raise ValueError('Application package present')
    required = {kernel['package'], 'linux-image-amd64', 'live-config', 'live-config-systemd',
                'passwd', 'bash',
                'libvirt-daemon-system', 'qemu-system-x86', 'systemd-timesyncd',
                'ovmf', 'swtpm', 'swtpm-tools',
                'tuned', 'rt-tests', 'htop', 'tcpdump', 'net-tools', 'ethtool', 'lsof', 'curl', 'jq',
                'debconf-i18n', 'libtext-iconv-perl', 'e2fsprogs', 'eject',
                'vim', 'openssh-server', 'grub2-common', 'grub-efi-amd64-bin', 'grub-pc-bin'}
    if required - names:
        raise ValueError('Missing required packages: ' + str(required-names))
    recovery = check_recovery_kernel(kernel, records)
    check_live_kernels(image, squash, kernel['release'], recovery)
    listing = output(['unsquashfs', '-ll', squash])
    if 'squashfs-root/etc/apt/preferences.d/eonox-kernel.pref' in listing:
        raise ValueError('Build-only recovery kernel pin found on installed system')
    check_console_reboot_policy(listing, cat(CONSOLE_POLICY))
    if (('squashfs-root/'+str(INTEL_GRUB) in listing) != intel_sriov
            or intel_sriov and cat(str(INTEL_GRUB)) != INTEL_INPUT.read_text()):
        raise ValueError('Installed Intel SR-IOV policy does not match image manifest')
    (audit/'filesystem-list.txt').write_text(listing)
    for directory in ('var/cache/apt', 'var/cache/apt/archives', 'var/lib/apt/lists'):
        if not re.search(r'^drwxr-xr-x .* squashfs-root/'+re.escape(directory)+r'$', listing, re.M):
            raise ValueError('APT fetcher cannot traverse image directory: '+directory)
    if forbidden_image_paths(listing):
        raise ValueError('Application or workstation-specific files present')
    if '/etc/ssh/ssh_host_' in listing:
        raise ValueError('Image must not contain generated SSH host keys')
    if 'NAME="Eonox"' not in cat('etc/os-release').splitlines():
        raise ValueError('Embedded OS identity differs from Eonox')
    if cat('etc/hostname').strip() != 'eonox':
        raise ValueError('Embedded hostname differs from eonox')
    for profile in tuned_profiles():
        if cat('etc/tuned/profiles/'+profile.parent.name+'/tuned.conf') != profile.read_text():
            raise ValueError('Incorrect TuneD profile: ' + profile.parent.name)
    for path, expected in [('active_profile', 'eonox-realtime'), ('profile_mode', 'manual'),
                           ('recommend.d/00-eonox.conf', '[eonox-realtime]')]:
        if cat('etc/tuned/'+path).strip() != expected:
            raise ValueError('Incorrect TuneD selection: ' + path)
    if '/multi-user.target.wants/tuned.service ->' not in listing:
        raise ValueError('TuneD service is not enabled')
    for filename in ('sources.list.d/eonox.sources', 'preferences.d/90-eonox-managed.pref',
                     'apt.conf.d/99eonox-rt'):
        rel = 'etc/apt/' + filename
        if cat(rel) != (ROOT/'image/config/includes.chroot'/rel).read_text():
            raise ValueError('Incorrect installed APT policy: ' + filename)
    for item in ('irqbalance', 'cups', 'avahi-daemon', 'bluez'):
        if item in names:
            raise ValueError('Excluded daemon present: ' + item)
    firmware = {name for name in names if name.startswith('firmware-')}
    allowed_firmware = {'firmware-linux-free', 'firmware-misc-nonfree', 'firmware-realtek'}
    if firmware - allowed_firmware:
        raise ValueError('Unexpected firmware bundle: ' + str(sorted(firmware-allowed_firmware)))
    for name in names:
        if name in {'build-essential', 'gcc', 'g++', 'make', 'gdb', 'xserver-xorg',
                    'gdm3', 'lightdm', 'sddm'} or name.startswith(('linux-headers-', 'task-')):
            raise ValueError('Unexpected desktop/development package: ' + name)
    boot = output(['xorriso', '-indev', image, '-report_el_torito', 'plain'],
                  stderr=subprocess.STDOUT)
    if 'UEFI' not in boot or 'BIOS' not in boot:
        raise ValueError('Missing BIOS/UEFI El Torito entry')
    (audit/'boot-layout.txt').write_text(boot)
    area = output(['xorriso', '-indev', image, '-report_system_area', 'plain'],
                  stderr=subprocess.STDOUT)
    if 'MBR' not in area or 'isohybrid' not in area:
        raise ValueError('Missing hybrid USB system area')
    (audit/'system-area.txt').write_text(area)
    initrd = audit/'installer-initrd.gz'
    initrd.unlink(missing_ok=True)
    run(['xorriso', '-osirrox', 'on', '-indev', image,
         '-extract', '/install/initrd.gz', initrd],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    preseed = check_installer(initrd, cat('etc/issue'))
    if 'd-i live-installer/enable boolean true' not in preseed:
        raise ValueError('Missing live filesystem installer preseed')
    for line in preseed.splitlines():
        if line.startswith('d-i ') and any(x in line for x in ('partman/', 'partman-auto/', 'passwd/')):
            raise ValueError('Unexpected automatic disk/account preseed')
    (audit/'installer-preseed.cfg').write_text(preseed)
    (image.parent/'packages.tsv').write_text(packages)
    receipt = {'iso_sha256': sha(image), 'packages': len(names),
               'rt_kernel_release': kernel['release'], 'recovery_kernel_release': recovery,
               'acs_boot_default': selector,
               'intel_sriov': intel_sriov,
               'application_absent_from_live_root': True, 'bios_uefi_entries': True,
               'hybrid_usb_system_area': True, 'interactive_disk_and_credentials': True,
               'installer_and_login_banner': True,
               'required_packages_present': sorted(required),
               'tuned_recommended_profile': 'eonox-realtime',
               'evidence_tier': 'static ISO inspection; boot/install not proved'}
    (audit/'result.json').write_text(json.dumps(receipt, indent=2)+'\n')
    print(json.dumps(receipt, indent=2))
    return receipt


def public_inspect(image):
    path = Path(image).resolve()
    if not path.is_file() or not path.is_relative_to(ROOT/'dist'):
        raise ValueError('Expected an ISO file under dist')
    files = output(['xorriso', '-indev', path, '-find', '/', '(',
                    '-name', 'eonoxd*.deb', '-o', '-name', 'eonox-updater*.deb',
                    '-o', '-wholename', '/eonox/*', ')'],
                   stderr=subprocess.DEVNULL)
    if files.strip():
        raise ValueError('Management package present on public media')
    return inspect(path)


def public_iso(intel_sriov=False, prepared=None):
    with iso_lock(ROOT):
        if prepared is not None:
            prepared = build_path(prepared)
            ensure_unstarted(prepared)
        destination = reset_iso(ROOT, 'base-', 'build-active', 'build-inputs.json', keep=prepared)
        image = assemble(prepared or prepare(intel_sriov))
        public_inspect(image)
        image.parent.rename(destination)
        print('ISO=' + str(destination/image.name))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['kernel', 'preflight', 'prepare', 'build', '_assemble', '_build', 'inspect', 'iso'])
    parser.add_argument('path', nargs='?')
    parser.add_argument('--intel-sriov', action='store_true',
                        help='prepare an Intel image with VT-d and PCI bus reassignment')
    args = parser.parse_args()
    if args.intel_sriov and args.action not in ('prepare', 'iso'):
        parser.error('--intel-sriov is a prepare option')
    if args.action in ('build', '_assemble', '_build', 'inspect') and not args.path:
        parser.error('This command requires a path')
    if args.action in ('iso', 'build', 'prepare', 'kernel') and os.geteuid() == 0:
        parser.error('Run as an ordinary user. The builder invokes sudo when needed.')
    if args.action in ('iso', 'build'):
        public_iso(args.intel_sriov, args.path if args.action == 'build' else None)
    elif args.action == 'kernel':
        _, package = resolve_kernel()
        print('KERNEL_PACKAGE=' + str(package))
    elif args.action == 'preflight': preflight()
    elif args.action in ('_assemble', '_build'): build(args.path, args.action == '_build')
    else:
        with iso_lock(ROOT):
            if args.action == 'prepare':
                prepare(args.intel_sriov)
            else:
                public_inspect(args.path)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, subprocess.CalledProcessError, OSError) as error:
        print('ERROR:', error, file=sys.stderr)
        sys.exit(1)
