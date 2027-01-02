"""Exercise the optional installer with synthetic packages and disposable targets."""
import gzip
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import managed as build
from managed import image, installer_packages
sys.path.pop(0)


class Installer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.os = image.ROOT
        self.checkout = self.root/'eonox-os'
        self.checkout.mkdir()
        self.enterContext(patch.object(build, 'ROOT', self.checkout))
        self.deb = self.root/'fixture.deb'
        self.deb.write_bytes(b'isolated payload')
        self.sha = image.sha(self.deb)
        self.payload = installer_packages.Payload({
            'eonoxd': installer_packages.Package(self.deb, 'eonoxd', '1', 'amd64', self.sha)})
        self.app = build.PAYLOAD/'eonoxd.deb'

    def test_refuse_cross_tree_links(self):
        (self.root/'external').symlink_to(self.deb)
        for name in ['external', '../outside', '/etc/hosts']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                build.source(self.root, name)

    def package(self, *, name='eonoxd', arch='amd64', mismatch=False):
        root = self.root/'pkg'
        (root/'DEBIAN').mkdir(parents=True, exist_ok=True)
        (root/'DEBIAN/control').write_text(
            f'Package: {name}\nVersion: 1.2-3~alpha\nArchitecture: {arch}\n'
            'Maintainer: Test <test@example.invalid>\nDescription: fixture\n')
        for path in ('usr/lib/eonoxd/eonoxd', 'usr/lib/eonoxd/hostd', 'etc/eonoxd/backend.env'):
            (root/path).parent.mkdir(parents=True, exist_ok=True)
            (root/path).write_text('fixture')
            (root/path).chmod(0o755)
        for profile in image.tuned_profiles():
            target = root/'usr/lib/tuned/profiles'/profile.parent.name
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(profile, target/'tuned.conf')
        helper = 'usr/lib/tuned/profiles/eonox-realtime/managed-irqs'
        shutil.copy2(self.os/'image/config/includes.chroot'/helper, root/helper)
        if mismatch:
            (root/helper).write_text('different')
        subprocess.run(['dpkg-deb', '--root-owner-group', '--build', root, self.deb],
                       check=True, stdout=subprocess.DEVNULL)

    def test_validate_package_without_an_application_checkout(self):
        for args, reason in [({'name': 'other'}, 'Package'), ({'arch': 'arm64'}, 'Architecture'),
                             ({'mismatch': True}, 'TuneD')]:
            self.package(**args)
            with self.assertRaisesRegex(ValueError, reason):
                build.check_packages(self.deb, single=True)
        self.package()
        pkg = build.check_packages(self.deb, single=True).packages['eonoxd']
        self.assertEqual((pkg.version, pkg.sha256), ('1.2-3~alpha', image.sha(self.deb)))
        link = self.root/'alias.deb'
        link.symlink_to(self.deb)
        for invalid in [self.root/'missing.deb', link, self.root]:
            with self.assertRaises(ValueError):
                build.check_packages(invalid, single=True)

    def test_directory_uses_package_metadata_and_preserves_input(self):
        folder = self.root/'inputs'
        folder.mkdir()
        with self.assertRaisesRegex(ValueError, 'No .*deb'):
            build.check_packages(folder)
        for file, name, arch in [('first', 'eonoxd', 'amd64'), ('second', 'eonox-updater', 'amd64'),
                                 ('third build', 'extra-package', 'all')]:
            self.package(name=name, arch=arch)
            self.deb.rename(folder/(file+'.deb'))
        (folder/'nested').mkdir()
        (folder/'nested/broken.deb').touch()
        (folder/'ignore').touch()
        payload = build.check_packages(folder)
        self.assertEqual(list(payload.packages), ['eonox-updater', 'eonoxd', 'extra-package'])
        self.assertIsNone(payload.key)
        job = self.root/'job'
        build.copy_recipe(job)
        build.add_installer(job, payload)
        files = job/'image'/build.PAYLOAD
        self.assertEqual({p.name: image.sha(p) for p in files.iterdir()}, payload.hashes())
        self.assertEqual(image.sha(folder/'first.deb'), image.sha(files/'eonoxd.deb'))
        self.assertIn('sqv', (job/'image/config/package-lists/base.list.chroot').read_text())
        shutil.copyfile(folder/'first.deb', folder/'duplicate.deb')
        with self.assertRaisesRegex(ValueError, 'Duplicate package eonoxd'):
            build.check_packages(folder)
        (folder/'duplicate.deb').unlink()
        (folder/'first.deb').unlink()
        with self.assertRaisesRegex(ValueError, 'Include eonoxd'):
            build.check_packages(folder)
        (folder/'linked.deb').symlink_to(folder/'second.deb')
        with self.assertRaisesRegex(ValueError, 'regular'):
            build.check_packages(folder)

    def test_directory_with_only_custom_packages(self):
        self.package(name='custom-payload', arch='all')
        self.payload = build.check_packages(self.root)
        stage, builder = self.stage()
        self.assertIn('Install Eonox with local packages', (stage/builder.MENU).read_text())
        self.assertFalse((stage/self.app).exists())
        self.assertEqual(image.sha(stage/build.PAYLOAD/'custom-payload.deb'), image.sha(self.deb))

    @unittest.skipUnless(shutil.which('gpg'), 'requires GnuPG')
    def test_keyring_must_be_public_only(self):
        home = self.root/'keys'
        home.mkdir(mode=0o700)
        key = self.root/'trusted.gpg'
        def gpg(*args):
            return subprocess.check_output(['gpg', '--no-options', '--homedir', home, '--batch',
                                            '--pinentry-mode', 'loopback', '--passphrase-fd', '0',
                                            *args], input=b'\n', stderr=subprocess.DEVNULL)
        try:
            invalid_keys = [b'', b'invalid']
            if shutil.which('gpg-agent'):
                gpg('--quick-gen-key', 'Disposable installer test', 'ed25519', 'sign', '1d')
                public = gpg('--export')
                invalid_keys.append(gpg('--export-secret-keys'))
            else:
                # The slim container has only the public-key tools.
                public = gpg('--no-default-keyring', '--keyring',
                             '/usr/share/keyrings/debian-archive-keyring.gpg', '--export')
            self.assertTrue(public)
            key.write_bytes(public)
            self.assertEqual(installer_packages.public_key_digest(key), image.sha(key))
            for invalid in invalid_keys + [public+b'extra']:
                key.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    installer_packages.public_key_digest(key)
        finally:
            if shutil.which('gpg-agent'):
                subprocess.run(['gpgconf', '--homedir', home, '--kill', 'gpg-agent'], check=True)

    @unittest.skipUnless(shutil.which('mksquashfs'), 'requires SquashFS')
    def test_dependency_plan_uses_only_target_and_selected_packages(self):
        packages = self.root/'inputs'
        packages.mkdir()
        control = self.root/'control/DEBIAN/control'
        control.parent.mkdir(parents=True)
        for name, depends in [('fixture-addon', 'Depends: fixture-base\n'), ('fixture-base', '')]:
            control.write_text(f'Package: {name}\nVersion: 1\nArchitecture: all\n{depends}'
                               'Maintainer: Test <test@example.invalid>\nDescription: fixture\n')
            subprocess.run(['dpkg-deb', '--root-owner-group', '--build', control.parent.parent,
                            self.root/(name+'.deb')], check=True, stdout=subprocess.DEVNULL)
        status = self.root/'target/var/lib/dpkg/status'
        status.parent.mkdir(parents=True)
        status.touch()
        squash = self.root/'test.squashfs'
        subprocess.run(['mksquashfs', self.root/'target', squash, '-processors', '1',
                        '-no-progress', '-quiet'], check=True)
        (self.root/'fixture-addon.deb').rename(packages/'fixture-addon.deb')
        with self.assertRaises(subprocess.CalledProcessError):
            installer_packages.check_dependencies(squash, packages)
        (self.root/'fixture-base.deb').rename(packages/'fixture-base.deb')
        installer_packages.check_dependencies(squash, packages)

    def test_failed_export_never_publishes_partial_installer(self):
        destination = self.checkout/'managed'
        with self.assertRaises(FileNotFoundError):
            build.export_installer(self.deb, {}, {'iso_sha256': self.sha}, destination)
        self.assertFalse(destination.exists())

    def test_bad_kernel_stops_before_staging(self):
        self.package()
        with patch.object(image, 'resolve_kernel', side_effect=ValueError('bad kernel')), \
                self.assertRaisesRegex(ValueError, 'bad kernel'):
            build.prepare(self.payload, False)
        self.assertFalse((self.checkout/'build').exists())

    def stage(self, intel=True):
        job = self.root/'job'
        build.copy_recipe(job)
        build.add_installer(job, self.payload)
        image = build.load_builder(job)
        stage = self.root/'stage'
        image.stage_image(stage)
        image.stage_boot_policy(stage, intel)
        return stage, image

    def test_standard_menu_and_public_recipe_are_separate(self):
        stage, builder = self.stage(False)
        self.assertNotIn('intel_iommu=on', (stage/builder.MENU).read_text())
        self.assertNotIn('OS only', (stage/builder.MENU).read_text())
        public = self.root/'public'
        image.stage_image(public)
        self.assertFalse((public/self.app).exists())
        self.assertFalse((public/build.INSTALL).exists())
        self.assertIn('OS only', (public/image.MENU).read_text())
        self.assertNotIn(build.COMMAND, (public/image.INSTALLER/'preseed.cfg').read_text())

    def test_offline_installer_only(self):
        stage, image = self.stage()
        self.assertEqual(image.sha(stage/self.app), self.sha)
        self.assertNotIn(b'@SHA256SUMS@', (stage/build.INSTALL).read_bytes())
        self.assertFalse(list((stage/'config/includes.chroot').rglob('*.deb')))
        self.assertFalse((self.os/'image'/self.app).exists())
        self.assertIn('intel_iommu=on', (stage/image.MENU).read_text())
        self.assertNotIn('OS only', (stage/image.MENU).read_text())
        self.assertEqual((stage/image.INSTALLER/'preseed.cfg').read_text().count(build.COMMAND), 1)
        subprocess.run(['sh', '-n', stage/build.INSTALL], check=True)

    def test_changed_package(self):
        job = self.root/'job'
        build.copy_recipe(job)
        self.deb.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'changed'):
            build.add_installer(job, self.payload)

    def more_packages(self):
        for name in ('eonox-updater', 'extra'):
            path = self.root/(name + '.deb')
            path.write_bytes(name.encode())
            self.payload.packages[name] = installer_packages.Package(
                path, name, '1', 'amd64', image.sha(path))
        key = self.root/'trusted.gpg'
        key.write_bytes(b'fixture')
        self.payload.key = key
        self.payload.key_sha256 = image.sha(key)

    def test_late_command_checks_bytes_before_install(self):
        self.more_packages()
        stage, _ = self.stage()
        (stage/build.PAYLOAD/'unlisted.deb').write_bytes(b'ignore')
        # Run the reviewed shell logic against a private directory. Only the
        # hash verification and rollback cache run for real.
        target = self.root/'target'
        (target/'usr/share/eonox').mkdir(parents=True)
        (target/'usr/share/eonox/build-inputs.json').write_text('{}')
        (target/'var/tmp').mkdir(parents=True)
        (self.root/'nics/lan0/device').mkdir(parents=True)
        (self.root/'nics/lan1/device').mkdir(parents=True)
        conf = self.root/'confmodule'
        conf.write_text("""db_get() {
    case "$1" in
        netcfg/choose_interface) RET=$NIC ;;
        passwd/make-user) RET=true ;;
        passwd/username) RET=operator ;;
        eonox/interface) RET=lan1 ;;
        eonox/initial|eonox/confirm) RET=$(cat "$TEST_ROOT/input") ;;
        *) exit 1 ;;
    esac
}
db_x_loadtemplatefile() { grep -q '^Type: password' "$1"; }
db_subst() { test "$3" = "lan0, lan1"; }
db_fset() { :; }
db_input() {
    test "$1" = critical
    if [ "$2" = eonox/retry ]; then exit 42; fi
}
db_go() { :; }
db_set() { test -z "$2"; }
""")
        (self.root/'input').write_text(secrets.token_hex(4))
        chroot = self.root/'chroot'
        chroot.write_text("""#!/bin/sh
set -eu
test "$1" = "$TEST_ROOT/target"
test "$2" = /usr/sbin/runuser
test "$4" = eonoxd
test "$7" = init-installer-admin
cmp - "$TEST_ROOT/input"
""")
        chroot.chmod(0o755)
        (self.root/'backend.env').write_text('EONOXD_BACKEND_ARGS=-listen 127.0.0.1 -fixture\n')
        calls = self.root/'calls'
        helper = self.root/'in-target'
        helper.write_text("""#!/bin/sh
set -eu
if [ "$1" = /bin/sh ] && [ "$#" = 5 ] && [ "$4" = verify ]; then
    cd "$TEST_ROOT/target"
    exec /bin/sh -ec "$3" verify ".$5"
fi
if [ "$1" = /bin/sh ] && [ "$#" = 5 ] && [ "$4" = retain ]; then
    mkdir -p "$TEST_ROOT/target/var/lib/eonox-updater/private"
    exec /bin/sh -ec "$3" retain "$TEST_ROOT/target$5"
fi
if [ "$1" = /bin/sh ] && [ "$#" = 5 ] && [ "$4" = install ]; then
    cd "$TEST_ROOT/target$5"
    test -f eonoxd.deb
    test -f eonox-updater.deb
    test -f extra.deb
    test ! -f unlisted.deb
    test -f trusted.gpg
    echo apt-get >> "$TEST_ROOT/calls"
    mkdir -p "$TEST_ROOT/target/etc/eonoxd"
    cp "$TEST_ROOT/backend.env" "$TEST_ROOT/target/etc/eonoxd/"
fi
if [ "$1" = /usr/lib/eonox/finalize-install ]; then test "$2" = operator; fi
echo "$1" >> "$TEST_ROOT/calls"
""")
        helper.chmod(0o755)
        shell = (stage/build.INSTALL).read_text().replace('/target/', str(target)+'/')
        shell = shell.replace('#/target}', '#'+str(target)+'}')
        shell = shell.replace('dest=/var/lib/', 'dest="$TEST_ROOT"/target/var/lib/')
        shell = shell.replace('/cdrom/', str(stage/'config/includes.binary')+'/')
        shell = shell.replace('chroot /target ', 'chroot "$TEST_ROOT/target" ')
        shell = shell.replace('/sys/class/net/', str(self.root/'nics')+'/')
        shell = shell.replace('/usr/share/debconf/confmodule', str(conf))
        finalizer = stage/'config/includes.installer/eonox-finalize'
        finalizer.write_text(finalizer.read_text().replace('/usr/share/debconf/confmodule', str(conf)))
        shell = shell.replace('/bin/sh /eonox-finalize', '/bin/sh '+str(finalizer))
        def run(nic='lan1'):
            return subprocess.run(['sh', '-ec', shell], capture_output=True,
                                  env={'PATH': str(self.root)+':/usr/bin:/bin', 'TEST_ROOT': str(self.root), 'NIC': nic})
        for nic in ('lo', '../lan1', 'missing', 'lan1 -bad'):
            self.assertNotEqual(run(nic).returncode, 0)
            self.assertFalse(calls.exists())
        for size in (7, 1025):
            (self.root/'input').write_text(secrets.token_hex(size)[:size])
            self.assertEqual(run().returncode, 42)
            self.assertFalse(calls.exists())
        for selected, expected, size in [('auto', 'lan1', 8), ('lan0: test adapter', 'lan0', 32), ('lan1', 'lan1', 1024)]:
            (self.root/'input').write_text(secrets.token_hex(size)[:size])
            result = run(selected)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn((self.root/'input').read_bytes(), result.stdout+result.stderr)
            env = target/'etc/eonoxd/backend.env'
            self.assertIn('-management-interface '+expected+' ', env.read_text())
            self.assertNotIn('-listen 127.0.0.1', env.read_text())
            self.assertIn('AF_NETLINK', (target/'etc/systemd/system/eonoxd.service.d/management-interface.conf').read_text())
            self.assertEqual(calls.read_text().splitlines()[:2], ['/usr/lib/eonox/finalize-install', 'apt-get'])
            retained = target/'var/lib/eonox-updater/private/initial'
            self.assertEqual(retained.stat().st_mode & 0o777, 0o700)
            self.assertEqual((retained/'eonoxd.deb').stat().st_mode & 0o777, 0o600)
            self.assertEqual((retained/'eonoxd.deb').read_bytes(), self.deb.read_bytes())
            self.assertEqual((retained/'sha256').read_text().strip(), image.sha(self.deb))
            shutil.rmtree(retained)
            calls.unlink()
            env.unlink()
            env.parent.rmdir()
        for name in self.payload.hashes():
            file = stage/build.PAYLOAD/name
            original = file.read_bytes()
            file.write_bytes(b'tampered')
            self.assertNotEqual(run().returncode, 0)
            self.assertFalse(calls.exists())
            file.write_bytes(original)
        self.assertEqual(list((target/'var/tmp').iterdir()), [])

    @unittest.skipUnless(shutil.which('cpio') and shutil.which('xorriso'), 'requires ISO tools')
    def test_payload_and_initrd_readback(self):
        self.more_packages()
        stage, image = self.stage()
        iso = self.root/'fixture.iso'
        subprocess.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-o', iso,
                        stage/'config/includes.binary'], check=True, capture_output=True)
        audit = self.root/'inspection'
        audit.mkdir()
        installer = stage/image.INSTALLER
        archive = subprocess.check_output(['cpio', '--quiet', '-o', '-H', 'newc'],
                                          cwd=installer, input=b'./eonox-install\n./preseed.cfg\n')
        (audit/'installer-initrd.gz').write_bytes(gzip.compress(archive))
        shutil.copyfile(installer/'preseed.cfg', audit/'installer-preseed.cfg')
        plan = self.enterContext(patch.object(installer_packages, 'check_dependencies'))
        build.verify_installer(iso, self.payload.hashes())
        plan.assert_called_once()
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            build.verify_installer(iso, dict(self.payload.hashes(), **{'extra.deb': '0'*64}))
        (audit/'installer-preseed.cfg').write_text('')
        with self.assertRaisesRegex(ValueError, 'late command'):
            build.verify_installer(iso, self.payload.hashes())

    def test_build_replaces_only_managed_output(self):
        dest = self.checkout/'dist/managed'
        app_dist = self.root/'eonoxd/dist'
        app_dist.mkdir(parents=True)
        self.deb = app_dist/'local.deb'
        self.package()
        external = self.root/'external.deb'
        shutil.copyfile(self.deb, external)
        cache = self.checkout/'build/downloads/keep.deb'
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b'cache')
        public = self.checkout/'dist/iso/base.iso'
        public.parent.mkdir(parents=True)
        public.write_bytes(b'base')
        pending = self.checkout/'dist/.iso-pending'
        pending.mkdir()
        (self.checkout/'dist/.managed-pending').mkdir()
        inputs = image.manifest_inputs()
        kernel = self.root/'kernel.deb'
        kernel.write_bytes(b'local RT package')
        inputs['kernel'].update(sha256=image.sha(kernel), recipe_sha256='1'*64)
        self.enterContext(patch.object(image, 'resolve_kernel', return_value=(inputs, kernel)))
        builder = self.enterContext(patch.object(build, 'load_builder')).return_value
        builder.recipe_hash.return_value = '2'*64
        iso = self.root/'test.iso'
        builder.assemble.return_value = iso
        (iso.parent/'packages.tsv').write_text('inventory')
        check = self.enterContext(patch.object(build, 'verify_installer'))
        for package, data in [(app_dist, b'first'), (external, b'second')]:
            iso.write_bytes(data)
            builder.inspect.return_value = {'iso_sha256': image.sha(iso)}
            build.compose(package, False, assemble=True, single=package.is_file())
            check.assert_called_with(iso, {'eonoxd.deb': image.sha(self.deb)})
            job, = (self.checkout/'build').glob('managed-*')
            self.assertEqual(json.loads((job/'packages/inputs.json').read_text()), inputs)
            meta = json.loads((dest/'installer.json').read_text())
            self.assertEqual(meta['package_sha256'], image.sha(self.deb))
            self.assertEqual(meta['version'], '1.2-3~alpha')
            self.assertEqual(meta['files'], {'eonoxd.deb': image.sha(self.deb)})
            self.assertEqual(meta['packages'][0]['version'], meta['version'])
            self.assertEqual(meta['kernel_sha256'], image.sha(kernel))
            final = dest/'eonox-amd64.iso'
            self.assertEqual(final.read_bytes(), data)
            self.assertEqual((dest/'SHA256SUMS').read_text(), image.sha(final)+'  '+final.name+'\n')
            self.assertEqual((dest/'live-packages.tsv').read_text(), 'inventory')
        build.compose(self.deb, True, assemble=False, single=True)
        self.assertTrue(final.exists())
        with image.iso_lock(self.checkout), self.assertRaisesRegex(ValueError, 'running'):
            build.compose(self.deb, False, assemble=True, single=True)
        self.assertTrue(final.exists())
        check.side_effect = ValueError('rejected')
        with self.assertRaisesRegex(ValueError, 'rejected'):
            build.compose(self.deb, False, assemble=True, single=True)
        self.assertFalse(dest.exists())
        self.assertEqual(public.read_bytes(), b'base')
        self.assertEqual(cache.read_bytes(), b'cache')
        self.assertEqual(list(app_dist.iterdir()), [self.deb])
        self.assertFalse((app_dist.parent/'build').exists())
        self.assertTrue(pending.is_dir())
        self.assertTrue(external.is_file())

    def test_base_cleanup_preserves_managed_output(self):
        for name in ['managed', '.managed-pending']:
            (self.checkout/'dist'/name).mkdir(parents=True)
        iso = self.checkout/'dist/managed/eonox-amd64.iso'
        iso.write_bytes(b'managed')
        image.reset_iso(self.checkout, 'base-', 'build-active', 'build-inputs.json')
        self.assertEqual(iso.read_bytes(), b'managed')
        self.assertTrue((self.checkout/'dist/.managed-pending').is_dir())

    def test_make_requires_explicit_opt_in(self):
        def command(*args, **env):
            return subprocess.run(['make', '-n', 'iso', *args], cwd=self.os,
                                  env={'PATH': os.environ['PATH'], **env},
                                  text=True, capture_output=True)
        self.assertIn('scripts/image.py iso', command().stdout)
        explicit = command('EONOXD_DEB=local.deb', 'INTEL_SRIOV=1')
        self.assertIn('scripts/managed.py iso --intel-sriov', explicit.stdout)
        self.assertNotIn('scripts/image.py iso', explicit.stdout)
        self.assertNotEqual(command(EONOXD_DEB='local.deb').returncode, 0)
        self.assertIn('scripts/managed.py iso', command('EONOX_DEBS=local').stdout)
        self.assertNotEqual(command(EONOX_DEBS='local').returncode, 0)
        self.assertNotEqual(command('EONOX_DEBS=local', 'EONOXD_DEB=file').returncode, 0)
        with patch.object(sys, 'argv', ['managed.py', 'iso']), \
                patch.dict(os.environ, EONOXD_DEB=''), patch.object(os, 'geteuid', return_value=1000), \
                patch.object(sys, 'stderr'), patch.object(build, 'compose') as compose, self.assertRaises(SystemExit):
            build.main()
        compose.assert_not_called()
