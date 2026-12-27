"""Public ISO staging must be self-contained and use an explicit overlay."""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('image', ROOT/'scripts/image.py')
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)


class ImageInputs(unittest.TestCase):
    def test_static_profiles_are_local(self):
        profiles = image.tuned_profiles()
        self.assertEqual({p.parent.name for p in profiles}, {'eonox-default', 'eonox-realtime'})
        for p in profiles:
            self.assertTrue(p.resolve().is_relative_to(ROOT/'tuned'))

    def test_manifest_stages_both_variants(self):
        for intel in [False, True]:
            with tempfile.TemporaryDirectory() as work:
                build = Path(work)
                image.stage_image(build)
                image.stage_boot_policy(build, intel)
                self.assertTrue((build/'auto/config').is_file())
                self.assertTrue((build/'config/includes.chroot/usr/lib/eonox/finalize-install').stat().st_mode & 0o111)
                self.assertEqual((build/'config/includes.chroot'/image.INTEL_GRUB).exists(), intel)

    def test_unlisted_files_and_symlinks(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root/'packages').mkdir()
            (root/'image').mkdir()
            manifest = root/'packages/image-files.txt'
            (root/'image/unlisted').write_text('fixture')
            (root/'image/item').write_text('expected')
            (root/'image/link').symlink_to('unlisted')
            with patch.object(image, 'ROOT', root):
                manifest.write_text('item\n')
                image.stage_image(root/'stage')
                self.assertEqual([x.name for x in (root/'stage').iterdir()], ['item'])
                for name in ['../outside', '/absolute', 'link']:
                    manifest.write_text(name+'\n')
                    with self.subTest(name=name), self.assertRaises(ValueError):
                        image.stage_image(root/'stage')

    def test_verify_rejects_modified_kernel_and_unlisted_payload(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root/'packages').mkdir()
            (root/'packages/image-files.txt').write_text('')
            packages = root/'config/packages.chroot'
            packages.mkdir(parents=True)
            deb = packages/'fixture.deb'
            deb.write_bytes(b'expected')
            inputs = root/'packages/inputs.json'
            inputs.write_text(json.dumps({'kernel': {'path': deb.name, 'sha256': image.sha(deb)}}))
            with patch.object(image, 'INPUTS', inputs), patch.object(image, 'ROOT', root), \
                    patch.object(image, 'tuned_profiles', return_value=[]):
                image.verify_payload(root)
                hidden = root/'config/includes.binary/extra'
                hidden.parent.mkdir()
                hidden.write_text('unlisted')
                with self.assertRaisesRegex(ValueError, 'Unexpected staged overlay'):
                    image.verify_payload(root)
                hidden.unlink()
                deb.write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, 'kernel package changed'):
                    image.verify_payload(root)

    @unittest.skipUnless(shutil.which('xorriso'), 'requires ISO tools')
    def test_public_media_rejects_private_installer(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root/'dist').mkdir()
            folder = root/'fixture/eonox'
            folder.mkdir(parents=True)
            (folder/'eonoxd.deb').write_bytes(b'fixture')
            iso = root/'dist/example.iso'
            subprocess.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-o', iso, folder.parent],
                           check=True, capture_output=True)
            with patch.object(image, 'ROOT', root), self.assertRaisesRegex(ValueError, 'public media'):
                image.public_inspect(iso)
