"""Failure guards for privileged image assembly and OS-only input selection."""
import gzip
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('image', Path(__file__).resolve().parents[1]/'scripts/image.py')
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)


class BuildGuards(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cpio'), 'requires cpio')
    def test_installer_and_login_share_plain_text_logo(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            shutil.copytree(image.ROOT/'image/config', stage/'config')
            image.stage_boot_policy(stage, False)
            issue = (stage/image.ISSUE).read_text('ascii')
            self.assertIn('Eonox', issue)
            # Reserve ten rows for management details and login on an 80x25 console.
            self.assertLessEqual(len(issue.splitlines()), 15)
            self.assertLessEqual(max(map(len, issue.splitlines())), 79)
            self.assertNotIn('\\', issue)  # getty escape sequences
            installer = stage/image.INSTALLER
            initrd = stage/'initrd.gz'

            def inspect():
                archive = subprocess.check_output(
                    ['cpio', '--quiet', '-o', '-H', 'newc'], cwd=installer,
                    input=f'./preseed.cfg\n./eonox-banner\n./eonox-finalize\n./{image.SPLASH}\n'.encode())
                initrd.write_bytes(gzip.compress(archive))
                return image.check_installer(initrd, issue)

            self.assertEqual(inspect(), (installer/'preseed.cfg').read_text())
            for name in ('eonox-banner', 'eonox-finalize', image.SPLASH):
                path = installer/name
                original = path.read_bytes()
                path.write_bytes(b'')
                with self.subTest(name=name), self.assertRaises(ValueError):
                    inspect()
                path.write_bytes(original)

    def test_os_helper_directory_does_not_hide_application_paths(self):
        self.assertFalse(image.forbidden_image_paths('squashfs-root/usr/lib/eonox/finalize-install\n'))
        for path in ('/usr/lib/eonoxd/eonoxd', '/usr/lib/virtmd/backend', '/etc/vmplatform', '/etc/eonoxd', '/var/lib/eonoxd/state',
                     '/usr/lib/systemd/system/eonoxd-agent.service', '/lib/modules/x710_noari.ko.zst'):
            with self.subTest(path=path):
                self.assertTrue(image.forbidden_image_paths('squashfs-root'+path+'\n'))

    def test_failed_tree_cannot_be_replayed_through_bootstrap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'build-started.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'already used'):
                image.ensure_unstarted(root)

    def test_host_paths_cannot_be_build_targets(self):
        for path in ('/', '/dev/sda', '/etc', image.ROOT):
            with self.subTest(path=path), self.assertRaises(ValueError):
                image.build_path(path)

    def test_container_skips_logind_but_still_isolates_mounts(self):
        for flag, first in [('1', 'unshare'), ('', 'systemd-inhibit')]:
            with patch.dict(image.os.environ, EONOX_CONTAINER=flag), \
                    patch.object(image.os, 'geteuid', return_value=0), \
                    patch.object(image, 'build_path', return_value='fixture'), \
                    patch.object(image, 'run') as command:
                image.build('fixture')
                args = command.call_args.args[0]
                self.assertEqual(args[0], first)
                self.assertEqual(args[args.index('unshare'):args.index('private')+1], [
                    'unshare', '--mount', '--pid', '--fork', '--mount-proc', '--propagation', 'private'])
                self.assertEqual(args[-2:], ['_build', 'fixture'])

    def test_changed_recipe_cannot_resume_a_prepared_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root/'build-active/base-fixture'
            target.mkdir(parents=True)
            (target/'build-inputs.json').write_text(json.dumps({'recipe_sha256': 'old'}))
            with patch.object(image, 'ROOT', root), patch.object(image, 'recipe_hash', return_value='new'):
                with self.assertRaisesRegex(ValueError, 'Recipe changed'):
                    image.build_path(target)

    def test_application_cannot_be_enabled_in_os_only_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs = Path(directory)/'inputs.json'
            inputs.write_text('{"eonoxd_included": true}')
            with patch.object(image, 'INPUTS', inputs):
                with self.assertRaisesRegex(ValueError, 'OS-only'):
                    image.inputs()

    def test_default_kernel_tracks_managed_irq_backport(self):
        kernel = json.loads(image.INPUTS.read_text())['kernel']
        source = image.ROOT/'kernel'
        provenance = json.loads((source/'source-provenance.json').read_text())
        self.assertEqual(kernel['version'], provenance['package_version'])
        self.assertEqual(kernel['release'], provenance['release'])
        self.assertEqual(image.sha(source/provenance['managed_irq_patch']),
                         provenance['managed_irq_patch_sha256'])
        self.assertEqual(provenance['managed_irq_abi'], 1)
        patch_text = (source/provenance['managed_irq_patch']).read_text()
        self.assertIn('__ATTR_RO(eonox_managed_irq)', patch_text)

    def test_kernel_identity_matches_boot_and_package_inputs(self):
        manifest = json.loads(image.INPUTS.read_text())
        kernel = manifest['kernel']
        config, = (image.ROOT/'kernel/configs').glob('*.config')
        suffix, = [line.split('"')[1] for line in config.read_text().splitlines()
                   if line.startswith('CONFIG_LOCALVERSION=')]
        self.assertEqual(suffix, '-eonox-rt-amd64')
        release = kernel['debian_version'].split('-', 1)[0] + suffix
        self.assertEqual(kernel['release'], release)
        self.assertEqual(kernel['package'], 'linux-image-'+release)
        self.assertEqual(Path(kernel['path']).name,
                         f"{kernel['package']}_{kernel['version']}_{manifest['architecture']}.deb")
        base = image.ROOT/'image/config'
        pin = (base/'archives/eonox-kernel.pref.chroot').read_text().splitlines()
        self.assertIn('Pin: version '+kernel['debian_version'], pin)
        self.assertIn(kernel['package'], (base/'package-lists/base.list.chroot').read_text().splitlines())
        for hook in ('0500-base-policy.hook.chroot', '0900-boot-menu.hook.binary'):
            self.assertIn('rt='+release, (base/'hooks/live'/hook).read_text().splitlines())

    def test_guest_firmware_and_tpm_packages(self):
        packages = (image.ROOT/'image/config/package-lists/base.list.chroot').read_text().splitlines()
        for package in ('ovmf', 'swtpm', 'swtpm-tools'):
            self.assertIn(package, packages)

    def test_recovery_must_match_rt_and_exclude_other_versions(self):
        kernel = image.manifest_inputs()['kernel']
        version = kernel['debian_version']
        recovery = version.split('-', 1)[0] + '+deb13-amd64'
        rt = f"{kernel['package']}\t{kernel['version']}\tamd64"
        meta = f'linux-image-amd64\t{version}\tamd64'
        stock = f'linux-image-{recovery}\t{version}\tamd64'
        other = 'linux-image-6.12.1+deb13-amd64\t6.12.1-1\tamd64'
        self.assertEqual(image.check_recovery_kernel(kernel, [rt, meta, stock]), recovery)
        for records in ([rt, meta], [rt, meta, other], [rt, meta, stock, other],
                        [rt, meta.replace(version, '6.12.1-1'), stock], [meta, stock]):
            with self.assertRaisesRegex(ValueError, 'recovery'):
                image.check_recovery_kernel(kernel, records)

    @unittest.skipUnless(all(shutil.which(x) for x in ('mksquashfs', 'unsquashfs', 'xorriso')),
                         'requires ISO and SquashFS tools')
    def test_live_kernel_order_matches_installed_files(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            boot, live = root/'system/boot', root/'media/live'
            boot.mkdir(parents=True)
            live.mkdir(parents=True)
            for number, release in enumerate(('rt', 'recovery'), 1):
                (boot/('vmlinuz-'+release)).write_text(release)
                (live/f'vmlinuz{number}').write_text(release)
            squash, iso = root/'filesystem.squashfs', root/'test.iso'
            subprocess.run(['mksquashfs', boot.parent, squash, '-processors', '1', '-noappend'],
                           check=True, capture_output=True)
            subprocess.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-o', iso, live.parent],
                           check=True, capture_output=True)
            image.check_live_kernels(iso, squash, 'rt', 'recovery')
            with self.assertRaisesRegex(ValueError, 'vmlinuz1'):
                image.check_live_kernels(iso, squash, 'recovery', 'rt')
            with self.assertRaisesRegex(ValueError, 'vmlinuz2'):
                image.check_live_kernels(iso, squash, 'rt', 'rt')

    def test_inspection_rejects_stale_kernel_and_grub_default(self):
        kernel = image.manifest_inputs()['kernel']
        grub = (image.ROOT/'image'/image.BASE_GRUB).read_text()
        with self.assertRaisesRegex(ValueError, 'ISO kernel'):
            image.check_kernel_identity(kernel, grub)
        kernel.update(sha256='1'*64, recipe_sha256='2'*64)
        cache = self.enterContext(patch.object(image, 'kernel_recipe'))
        cache.return_value.cached.return_value = (None, {'sha256': '1'*64, 'recipe_sha256': '2'*64})
        image.check_kernel_identity(kernel, grub)
        for field in ('package', 'release', 'version', 'sha256'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'ISO kernel'):
                image.check_kernel_identity(dict(kernel, **{field: 'old'}), grub)
        with self.assertRaisesRegex(ValueError, 'GRUB default'):
            image.check_kernel_identity(kernel, grub.replace(kernel['release'], 'stale'))

    def test_kernel_checksum_is_checked_before_package_use(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            kernel = root/'kernel.deb'
            kernel.write_bytes(b'corrupted input')
            with patch.dict(image.os.environ, EONOX_KERNEL_DEB=str(kernel)), \
                    patch.object(image, 'kernel_recipe') as recipe:
                recipe.return_value.cached.return_value = None
                with self.assertRaisesRegex(ValueError, 'No verified digest'):
                    image.resolve_kernel()
            inputs = root/'inputs.json'
            with patch.object(image, 'ROOT', root), patch.object(image, 'INPUTS', inputs), \
                    patch.dict(image.os.environ, EONOX_KERNEL_DEB=''):
                for pin, error in [(None, 'verified SHA-256'), ('0'*64, 'checksum mismatch')]:
                    inputs.write_text(json.dumps({'eonoxd_included': False,
                                                 'kernel': {'path': 'kernel.deb', 'sha256': pin}}))
                    with self.subTest(pin=pin), self.assertRaisesRegex(ValueError, error):
                        image.inputs()


if __name__ == '__main__':
    unittest.main()
