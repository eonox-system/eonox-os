"""Verify boot defaults without building an ISO or changing the host."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('image', ROOT/'scripts/image.py')
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)
CONFIG = ROOT/'image/config'
GRUB = CONFIG/'includes.chroot/etc/default/grub.d/60-eonox.cfg'
SELECTOR = 'downstream,multifunction'
FLAG = 'pcie_acs_override='+SELECTOR


class ACSDefault(unittest.TestCase):
    def grub(self, intel_sriov=False, **settings):
        script = """
        GRUB_DEVICE_UUID=fixture
        . "$1"
        if [ "$#" = 2 ]; then . "$2"; fi
        . "$1"
        if [ "$#" = 2 ]; then . "$2"; fi
        echo "$GRUB_DEFAULT"
        echo "$GRUB_TIMEOUT"
        echo "${GRUB_CMDLINE_LINUX-}"
        echo "${GRUB_CMDLINE_LINUX_DEFAULT-}"
        """
        inputs = [GRUB, image.INTEL_INPUT] if intel_sriov else [GRUB]
        default, timeout, common, normal = subprocess.check_output(
            ['sh', '-euc', script, 'test', *inputs], env=settings, text=True).splitlines()
        self.assertEqual(default, 'gnulinux-'+self.kernel['release']+'-advanced-fixture')
        self.assertEqual(timeout, '3')
        self.assertEqual(common, settings.get('GRUB_CMDLINE_LINUX', ''))
        return normal.split()

    def setUp(self):
        self.kernel = json.loads(image.INPUTS.read_text())['kernel']

    def test_normal_boot_and_explicit_choices(self):
        self.assertEqual(self.kernel['acs_boot_default'], SELECTOR)
        self.assertEqual(self.grub(), [FLAG])
        self.assertEqual(self.grub(GRUB_CMDLINE_LINUX_DEFAULT='quiet'), ['quiet', FLAG])
        self.assertEqual(self.grub(EONOX_ACS_OVERRIDE='native',
                                   GRUB_CMDLINE_LINUX_DEFAULT='quiet'), ['quiet'])
        target = 'pcie_acs_override=id:8086:1901'
        self.assertEqual(self.grub(GRUB_CMDLINE_LINUX=target), [])
        self.assertEqual(self.grub(GRUB_CMDLINE_LINUX_DEFAULT='quiet '+target),
                         ['quiet', target])

    def test_intel_sriov_normal_boot_and_opt_out(self):
        self.assertEqual(self.grub(True, GRUB_CMDLINE_LINUX_DEFAULT='quiet'),
                         ['quiet', FLAG, 'intel_iommu=on', 'pci=assign-busses'])
        self.assertEqual(self.grub(True, EONOX_PCI_REASSIGN='off'),
                         [FLAG, 'intel_iommu=on'])
        self.assertEqual(self.grub(True, EONOX_ACS_OVERRIDE='native'),
                         ['intel_iommu=on', 'pci=assign-busses'])
        for pci in ('pci=assign-busses,realloc', 'pci=nomsi,assign-busses',
                    'pci=realloc,assign-busses,noari'):
            self.assertEqual(self.grub(True, GRUB_CMDLINE_LINUX='intel_iommu=off '+pci),
                             [FLAG])

    def test_intel_sriov_staging_has_distinct_inputs(self):
        self.assertNotEqual(image.recipe_hash(True), image.recipe_hash(False))
        for enabled in (False, True):
            with tempfile.TemporaryDirectory() as work:
                stage = Path(work)
                shutil.copytree(CONFIG, stage/'config')
                image.stage_boot_policy(stage, enabled)
                self.assertEqual((stage/image.MENU).read_text(), image.boot_menu(enabled))
                grub = stage/'config/includes.chroot'/image.INTEL_GRUB
                self.assertEqual(grub.exists(), enabled)
                if enabled:
                    self.assertEqual(grub.read_bytes(), image.INTEL_INPUT.read_bytes())

    def test_build_refuses_modified_boot_policy(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            stage = root/'build-active/base-test'
            shutil.copytree(CONFIG, root/'image/config')
            shutil.copytree(CONFIG, stage/'config')
            image.stage_boot_policy(stage, True)
            embedded = stage/'config/includes.chroot/usr/share/eonox/build-inputs.json'
            embedded.parent.mkdir(parents=True, exist_ok=True)
            for path in (stage/'build-inputs.json', embedded):
                path.write_text(json.dumps({'recipe_sha256': 'fixture', 'intel_sriov': True}))
            with patch.object(image, 'ROOT', root), patch.object(image, 'recipe_hash', return_value='fixture'), \
                    patch.object(image, 'verify_payload'):
                self.assertEqual(image.build_path(stage), stage)
                for path in (stage/image.MENU, stage/image.BASE_GRUB,
                             stage/'config/includes.chroot'/image.INTEL_GRUB, embedded):
                    with self.subTest(path=path):
                        saved = path.read_bytes()
                        path.write_text('{}')
                        with self.assertRaisesRegex(ValueError, 'Staged PCI boot policy'):
                            image.build_path(stage)
                        path.write_bytes(saved)

    @unittest.skipUnless(Path('/usr/lib/syslinux/modules/bios/menu.c32').is_file(),
                         'requires the syslinux-common build dependency')
    def test_live_menus_exclude_installer_and_recovery(self):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            for name in ('live', 'boot/grub', 'isolinux', 'install'):
                (tree/name).mkdir(parents=True)
            recovery = self.kernel['debian_version'].split('-', 1)[0] + '+deb13-amd64'
            for kernel in (self.kernel['release'], '6.12.999+deb13-amd64'):
                for prefix in ('vmlinuz-', 'initrd.img-'):
                    (tree/'live'/(prefix+kernel)).write_text(kernel)
            for name in ('vmlinuz', 'initrd.gz'):
                (tree/'install'/name).write_text('installer')
            hook = CONFIG/'hooks/live/0900-boot-menu.hook.binary'
            self.assertNotEqual(subprocess.run(['sh', hook], cwd=tree).returncode, 0)
            for prefix in ('vmlinuz-', 'initrd.img-'):
                (tree/'live'/(prefix+recovery)).write_text(recovery)
            subprocess.run(['sh', CONFIG/'hooks/live/0900-boot-menu.hook.binary'],
                           cwd=tree, check=True)
            self.assertEqual((tree/'live/vmlinuz1').read_text(), self.kernel['release'])
            self.assertEqual((tree/'live/vmlinuz2').read_text(), recovery)
            self.assertEqual((tree/'live/initrd2.img').read_text(), recovery)
            bios = (tree/'isolinux/isolinux.cfg').read_text()
            uefi = (tree/'boot/grub/grub.cfg').read_text()
            labels = [line.strip().removeprefix('menu label ') for line in bios.splitlines()
                      if line.strip().startswith('menu label ')]
            self.assertEqual(len(labels), 3)
            for label in labels:
                self.assertLessEqual(len(label), 52)  # BIOS text menu
                self.assertIn("menuentry '"+label+"'", uefi)
            image.check_acs_menus(bios, uefi, SELECTOR)
            for invalid in (bios.replace('live-config.username=live', 'username=user', 1),
                            bios.replace('live-config.nocomponents=user-setup,sudo', '', 1),
                            bios.replace('priority=high', 'priority=high boot=live')):
                with self.assertRaisesRegex(ValueError, 'live console'):
                    image.check_acs_menus(invalid, uefi, SELECTOR)
            with self.assertRaisesRegex(ValueError, 'live console'):
                image.check_acs_menus(bios, uefi.replace('/live/eonox-console', '/missing'), SELECTOR)
            image.check_acs_menus(bios.replace(FLAG, ''), uefi.replace(FLAG, ''), None)
            for invalid in (bios.replace(FLAG, ''), bios.replace(FLAG, FLAG+' '+FLAG),
                            bios.replace('priority=high', FLAG)):
                with self.assertRaisesRegex(ValueError, 'BIOS'):
                    image.check_acs_menus(invalid, uefi, SELECTOR)
            with self.assertRaisesRegex(ValueError, 'UEFI'):
                image.check_acs_menus(bios, uefi.replace('/live/vmlinuz2',
                                                       '/live/vmlinuz2 '+FLAG), SELECTOR)
            if shutil.which('grub-script-check'):
                subprocess.run(['grub-script-check', tree/'boot/grub/grub.cfg'], check=True)
            subprocess.run(['sh', '-ec', image.boot_menu(True)], cwd=tree, check=True)
            bios = (tree/'isolinux/isolinux.cfg').read_text()
            uefi = (tree/'boot/grub/grub.cfg').read_text()
            image.check_acs_menus(bios, uefi, SELECTOR, True)
            with self.assertRaisesRegex(ValueError, 'BIOS'):
                image.check_acs_menus(bios, uefi, SELECTOR)
            for invalid in (uefi.replace('pci=assign-busses ---', '--- pci=assign-busses'),
                            uefi.replace('intel_iommu=on', ''),
                            uefi.replace('/live/vmlinuz2', '/live/vmlinuz2 pci=assign-busses')):
                with self.assertRaisesRegex(ValueError, 'UEFI'):
                    image.check_acs_menus(bios, invalid, SELECTOR, True)
            if shutil.which('grub-script-check'):
                subprocess.run(['grub-script-check', tree/'boot/grub/grub.cfg'], check=True)


if __name__ == '__main__':
    unittest.main()
