"""Use disposable checkouts and simulated assembly. Never invoke sudo."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('image', Path(__file__).resolve().parents[1]/'scripts/image.py')
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)


class IsoOutput(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.object(image, 'ROOT', self.root))
        self.command = self.enterContext(patch.object(image, 'run', side_effect=AssertionError('unexpected command')))
        self.dist = self.root/'dist'
        self.final = self.dist/'iso/eonox-base-trixie-amd64.iso'
        self.work = self.root/'build-active'

    def reset(self):
        return image.reset_iso(self.root, 'base-', 'build-active', 'build-inputs.json')

    def test_build_replaces_export_after_inspection_only(self):
        cache = self.root/'downloads/packages'
        cache.mkdir(parents=True)
        (cache/'keep.deb').write_bytes(b'cached')
        for parent in (self.dist, self.work):
            old = parent/'base-test0001'
            old.mkdir(parents=True)
            (old/'build-inputs.json').write_text('{}')
            (old/'cache').symlink_to(cache)
        contents = iter([b'first', b'bad', b'last'])

        def prepare(intel):
            self.assertFalse(self.final.exists())
            job = self.work/'base-test0002'
            job.mkdir()
            (job/'build-inputs.json').write_text('{"intel_sriov": false}')
            return job

        def simulate_assembly(command):
            self.assertEqual(command[-2], '_assemble')
            (command[-1]/'fixture.hybrid.iso').write_bytes(next(contents))

        def inspect(iso):
            self.assertFalse(self.final.exists())
            if iso.read_bytes() == b'bad':
                raise ValueError('rejected')

        self.command.side_effect = simulate_assembly
        with patch.object(image, 'prepare', prepare), patch.object(image, 'public_inspect', inspect):
            image.public_iso()
            self.assertEqual(self.final.read_bytes(), b'first')
            with self.assertRaisesRegex(ValueError, 'rejected'):
                image.public_iso()
            self.assertFalse(self.final.exists())
            image.public_iso(True)
        self.assertEqual(self.final.read_bytes(), b'last')
        self.assertEqual(list(self.dist.iterdir()), [self.final.parent])
        self.assertEqual(list(self.work.iterdir()), [self.work/'base-test0002'])
        self.assertFalse(list(self.work.rglob('*.iso')))
        self.assertEqual((self.final.parent/'SHA256SUMS').read_text(),
                         image.sha(self.final)+'  '+self.final.name+'\n')
        self.assertEqual((cache/'keep.deb').read_bytes(), b'cached')

    def test_concurrent_build_cannot_clear_output(self):
        self.final.parent.mkdir(parents=True)
        self.final.touch()
        with image.iso_lock(self.root), self.assertRaisesRegex(ValueError, 'running'):
            image.public_iso()
        self.assertTrue(self.final.exists())

    def test_privileged_cleanup_is_limited_to_generated_work(self):
        self.reset()
        job = self.work/'base-test0001'
        job.mkdir()
        (job/'build-inputs.json').touch()
        self.command.side_effect = None
        with patch.object(image.shutil, 'rmtree', side_effect=PermissionError):
            self.reset()
            self.command.assert_called_once()
            self.assertEqual(self.command.call_args.kwargs['cwd'], self.work)
            self.assertEqual(self.command.call_args.args[0][-2:], ['--', job.name])
            self.final.parent.mkdir()
            with self.assertRaises(PermissionError):
                self.reset()
            self.command.assert_called_once()

    def test_refuse_symlink_mount_and_unknown_output(self):
        other = self.root/'other'
        other.mkdir()
        self.dist.symlink_to(other)
        with self.assertRaises(ValueError):
            self.reset()
        self.dist.unlink()
        self.dist.mkdir()
        self.final.parent.symlink_to(other)
        with self.assertRaises(ValueError):
            self.reset()
        self.final.parent.unlink()
        self.final.parent.mkdir()
        self.final.touch()
        with self.assertRaisesRegex(ValueError, 'Unrecognized'):
            self.reset()
        (self.final.parent/'build-inputs.json').touch()
        with patch.object(Path, 'read_text', return_value=f'1 2 3 / {self.final.parent}/nested rw'), \
                self.assertRaisesRegex(ValueError, 'Mounted'):
            self.reset()
        self.assertTrue(self.final.exists())

    def test_preserve_selected_preparation_and_unrelated_paths(self):
        self.reset()
        keep = self.work/'base-selected'
        keep.mkdir()
        (keep/'build-inputs.json').touch()
        other = self.dist/'base-personal'
        other.mkdir()
        image.reset_iso(self.root, 'base-', 'build-active', 'build-inputs.json', keep=keep)
        self.assertTrue(keep.exists())
        self.assertTrue(other.exists())
