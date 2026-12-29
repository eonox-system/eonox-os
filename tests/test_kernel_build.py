"""Exercise the source pipeline with tiny offline Debian archives and real patches."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('image', ROOT/'scripts/image.py')
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def archive(path, source, name):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, 'w:xz') as tar:
        tar.add(source, arcname=name)


def step(before, after):
    return f'--- a/order\n+++ b/order\n@@ -1 +1 @@\n-{before}\n+{after}\n'


class KernelBuild(unittest.TestCase):
    def test_checked_in_recipe_matches_every_pin(self):
        data = image.manifest_inputs()
        image.kernel_recipe(data)
        data['kernel']['debian_version'] = '6.12.1-1'
        with self.assertRaisesRegex(ValueError, 'same Debian version'):
            image.kernel_recipe(data)

    def test_build_uses_available_cpus_unless_overridden(self):
        data = image.manifest_inputs()
        with patch.dict(os.environ, KERNEL_JOBS=''), patch.object(image, 'output') as detect:
            for count in (1, 16, 64):
                detect.return_value = f'{count}\n'
                recipe = image.kernel_recipe(data)
                self.assertEqual(recipe.jobs, count)
                detect.assert_called_with(['nproc'])
            detect.reset_mock()
            os.environ['KERNEL_JOBS'] = '3'
            manual = image.kernel_recipe(data)
            self.assertEqual(manual.jobs, 3)
            self.assertEqual(manual.key, recipe.key)
            detect.assert_not_called()

    def fixture(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        root, sources, tree = base/'os', base/'inputs', base/'src'
        pins = json.loads((ROOT/'kernel/source-provenance.json').read_text())
        for item in ('packages/inputs.json', 'kernel/source-provenance.json', 'kernel/build.py',
                     'kernel/prepare.sh', 'kernel/'+pins['config']):
            (root/item).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT/item, root/item)
        self.enterContext(patch.object(image, 'ROOT', root))
        self.enterContext(patch.object(image, 'INPUTS', root/'packages/inputs.json'))
        self.enterContext(patch.dict(os.environ, KERNEL_INPUTS=str(sources),
                                     EONOX_KERNEL_DEB='', KERNEL_JOBS='2'))
        data = image.manifest_inputs()
        kernel = data['kernel']
        release, version = kernel['release'], kernel['version']
        name = kernel['package']
        manifest = root/'kernel/source-provenance.json'
        previous = 'rt'
        for key in ('acs_patch', 'bdf_patch', 'proxmox_style_patch', 'managed_irq_patch'):
            path = root/'kernel'/pins[key]
            write(path, step(previous, key))
            pins[key+'_sha256'] = image.sha(path)
            previous = key

        # Use a minimal Debian rules file instead of compiling Linux in unit tests.
        write(tree/'order', 'base\n')
        write(tree/'Makefile', f"""olddefconfig:
\tgrep -qx managed_irq_patch order
prepare:
\tgrep -qx CONFIG_PREEMPT_RT=y .config
kernelrelease:
\t@echo {release}
run-command:
\ttest "$(KBUILD_RUN_COMMAND)" = ./scripts/package/mkdebian
\ttest "$(KDEB_PKGVERSION)" = {version}
""")
        write(tree/'debian/control', f"""Source: linux-test
Section: kernel
Priority: optional
Maintainer: Test <test@example.invalid>
Rules-Requires-Root: no
Standards-Version: 4.7.0

Package: {name}
Architecture: amd64
Description: fixture
""")
        write(tree/'debian/changelog', f"""linux-test ({version}) unstable; urgency=medium

  * Fixture.

 -- Test <test@example.invalid>  Wed, 01 Jan 2025 00:00:00 +0000
""")
        write(tree/'debian/rules', f"""#!/usr/bin/make -f
build build-arch:
\ttrue
binary binary-arch:
\tmkdir -p debian/tmp/DEBIAN debian/tmp/boot debian/tmp/usr/lib/modules/{release}/kernel
\tcp .config debian/tmp/boot/config-{release}
\tcp order debian/tmp/boot/vmlinuz-{release}
\tcp order debian/tmp/usr/lib/modules/{release}/kernel/fixture.ko
\tdpkg-gencontrol
\tdpkg-deb --root-owner-group -b debian/tmp ..
""")
        (tree/'debian/rules').chmod(0o755)
        write(base/'source/DEBIAN/control', 'Package: linux-source-6.12\nVersion: 1\n'
              'Architecture: all\nMaintainer: Test <test@example.invalid>\nDescription: fixture\n')
        archive(base/'source/usr/src/linux-source-6.12.tar.xz', tree, 'linux-source-6.12')
        sources.mkdir()
        source = sources/pins['source']
        subprocess.run(['dpkg-deb', '--root-owner-group', '--build', base/'source', source], check=True)
        pins['source_sha256'] = image.sha(source)
        write(base/'rt/series', '# fixture\nrt.patch\n0050-Add-localversion-for-RT-release.patch\n')
        write(base/'rt/rt.patch', step('base', 'rt'))
        rt = sources/Path(pins['rt_patch_url']).name
        archive(rt, base/'rt', 'debian/patches-rt')
        pins['rt_debian_tar_sha256'] = image.sha(rt)
        write(manifest, json.dumps(pins))
        return root, source

    @unittest.skipUnless(all(shutil.which(x) for x in ('dpkg-buildpackage', 'patch', 'make')),
                         'requires Debian packaging tools')
    def test_build_cache_and_staged_digest(self):
        root, source = self.fixture()
        original = image.INPUTS.read_bytes()
        recipe = image.kernel_recipe(image.manifest_inputs())
        with patch.object(image, 'kernel_recipe', return_value=recipe), \
                patch.object(recipe, 'prerequisites'), patch.object(os, 'geteuid', return_value=1000):
            self.assertIsNone(image.resolve_kernel(check_only=True)[1])
            self.assertFalse(recipe.cache.exists())
            data, package = image.resolve_kernel()
            self.assertEqual(image.INPUTS.read_bytes(), original)
            self.assertEqual(data['kernel']['sha256'], image.sha(package))
            self.assertEqual(data['kernel']['recipe_sha256'], recipe.key)
            self.assertEqual(image.expected_kernel(data['kernel']), data['kernel'])
            self.assertFalse(list(root.rglob('*.pem')))
            source.unlink()
            with patch.object(recipe, 'compile', side_effect=AssertionError('unexpected rebuild')):
                self.assertEqual(image.resolve_kernel(), (data, package))
            external = root/'external.deb'
            shutil.copyfile(package, external)
            with patch.dict(os.environ, EONOX_KERNEL_DEB=str(external)):
                self.assertEqual(image.resolve_kernel(), (data, external))
                external.write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                    image.resolve_kernel()
            package.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                image.resolve_kernel()

    @unittest.skipUnless(shutil.which('dpkg-deb'), 'requires dpkg-deb')
    def test_downloads_verified_before_cache_publication(self):
        root, source = self.fixture()
        del os.environ['KERNEL_INPUTS']
        recipe = image.kernel_recipe(image.manifest_inputs())

        def download(cmd, check):
            self.assertEqual(cmd[0], 'curl')
            self.assertTrue(check)
            shutil.copyfile(source.parent/Path(cmd[-1]).name, cmd[-2])

        with patch.object(subprocess, 'run', side_effect=download) as fetch:
            inputs = recipe.sources(fetch=False)
            fetch.assert_not_called()
            self.assertEqual(recipe.sources(fetch=True), inputs)
            recipe.sources(fetch=True)
            self.assertEqual(fetch.call_count, 2)
            (inputs/source.name).unlink()
            source.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                recipe.sources(fetch=True)
            self.assertFalse((inputs/source.name).exists())
        write(root/'kernel/prepare.sh', '# edited recipe')
        self.assertNotEqual(recipe.key, image.kernel_recipe(image.manifest_inputs()).key)

    @unittest.skipUnless(shutil.which('dpkg-deb'), 'requires dpkg-deb')
    def test_bad_source_or_patch_stops_before_build(self):
        root, source = self.fixture()
        recipe = image.kernel_recipe(image.manifest_inputs())
        source.write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            recipe.sources(fetch=True)
        (root/'kernel/patches/acs-bdf-selector.patch').write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            image.kernel_recipe(image.manifest_inputs())
        self.assertFalse(recipe.output.exists())
