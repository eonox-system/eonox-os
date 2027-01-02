"""Run the real host wrapper against a disposable Docker CLI stand-in."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CID = '1' * 64
CLI = r'''#!/usr/bin/python3
import hashlib, json, os, sys, time
from pathlib import Path
base = Path(__file__).parent
command, *args = sys.argv[1:]
with (base/'commands').open('a') as f:
    print(json.dumps(sys.argv[1:]), file=f)
failure = os.getenv('FAIL')
if command == 'build' and '--iidfile' in args:
    Path(args[args.index('--iidfile') + 1]).write_text('sha256:' + '2' * 64)
if command == 'create':
    Path(args[args.index('--cidfile') + 1]).write_text('1' * 64)
if command == 'wait':
    print(23 if failure == 'run' else 0)
if command == 'start':
    if failure == 'signal':
        (base/'started').touch()
        for i in range(500):
            if (base/'removed').exists():
                break
            time.sleep(.01)
if command == 'rm':
    assert args == ['-fv', '1' * 64]
    (base/'removed').touch()
if command == 'cp':
    name = args[0].removesuffix('/.').split('/')[-1]
    out = Path(args[1])
    if name == 'dist':
        (out/'eonoxd_1-2~alpha_amd64.deb').write_bytes(b'pkg')
        (out/'eonox-updater_1-1_amd64.deb').write_bytes(b'updater')
    else:
        file = {'managed':'eonox-amd64.iso', 'iso':'eonox-base-trixie-amd64.iso',
                'kernel':'linux-image-fixture.deb'}[name]
        (out/file).write_bytes(b'payload')
        checksum = hashlib.sha256(b'payload').hexdigest()
        if failure == 'checksum':
            checksum = '0' * 64
        (out/'SHA256SUMS').write_text(checksum + '  ' + file + '\n')
        if name != 'kernel':
            (out/('installer.json' if name == 'managed' else 'build-inputs.json')).write_text('{}')
if failure == command:
    sys.exit(23)
'''

class DockerBuild(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base/'os checkout'
        self.dist = self.root/'dist'
        for folder in ('scripts', 'image', 'packages', 'kernel', 'tuned', 'tests'):
            (self.root/folder).mkdir(parents=True)
        (self.root/'Makefile').touch()
        self.wrapper = self.root/'scripts/docker-build'
        shutil.copy2(ROOT/'scripts/docker-build', self.wrapper)
        cli = self.base/'docker'
        cli.write_text(CLI)
        cli.chmod(0o755)
        self.deb = self.base/'test package.deb'
        self.deb.write_bytes(b'input')
        self.env = {'PATH': str(self.base)+':/usr/bin:/bin'}
        self.commands = self.base/'commands'

    def invoke(self, *args, failure='', success=True, **extra):
        self.commands.unlink(missing_ok=True)
        result = subprocess.run([self.wrapper, *args], env=dict(self.env, FAIL=failure, **extra),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.assertFalse(list(self.dist.glob('.docker-*')))
        if failure in ('build', 'start', 'run', 'cp'):
            self.assertEqual(result.returncode, 23)
        if not self.commands.exists():
            return []
        commands = [json.loads(line) for line in self.commands.read_text().splitlines()]
        if any(c[0] == 'create' for c in commands):
            self.assertEqual(commands[-1], ['rm', '-fv', CID])
        return commands

    def test_managed_and_base_have_readonly_inputs_and_distinct_exports(self):
        self.invoke('iso')
        base = self.dist/'iso/eonox-base-trixie-amd64.iso'
        cmds = self.invoke('iso', 'EONOXD_DEB='+str(self.deb), 'INTEL_SRIOV=1')
        run = cmds[1]
        self.assertEqual([cmd[0] for cmd in cmds], ['build','create','start','wait','cp','rm'])
        self.assertIn('SYS_ADMIN', run)
        self.assertIn('sha256:' + '2' * 64, run)
        self.assertNotIn('--privileged', run)
        self.assertIn('INTEL_SRIOV=1', run)
        self.assertIn('EONOXD_DEB=/work/eonoxd.deb', run)
        self.assertIn(str(self.deb)+':/inputs/eonoxd.deb:ro', run)
        for i, arg in enumerate(run):
            if arg == '-v' and run[i+1].startswith('/'):
                self.assertTrue(run[i+1].endswith(':ro'))
        self.assertNotIn('docker.sock', str(run))
        for path in (base, self.dist/'managed/eonox-amd64.iso'):
            self.assertEqual(path.read_bytes(), b'payload')
            self.assertEqual(path.stat().st_uid, os.getuid())
        self.assertEqual(self.deb.read_bytes(), b'input')

    def test_folder_mounts_only_selected_regular_files(self):
        folder = self.base/'package inputs'
        folder.mkdir()
        option = 'EONOX_DEBS='+str(folder)
        self.assertEqual(self.invoke('iso', option, success=False), [])
        for name in ('daemon.deb', 'other package.deb', 'trusted.gpg', 'ignore.txt'):
            (folder/name).write_bytes(b'input')
        for action in ('preflight', 'iso-prepare', 'iso'):
            create = self.invoke(action, option)[1]
            self.assertIn('EONOX_DEBS=/work/debs', create)
            mounts = [v for v in create if ':/inputs/debs/' in v]
            self.assertEqual(len(mounts), 3)
            self.assertTrue(all(v.endswith(':ro') for v in mounts))
            self.assertNotIn('ignore.txt', str(create))
        self.assertTrue((self.dist/'managed/eonox-amd64.iso').exists())
        self.assertEqual(self.invoke('iso', option, 'EONOXD_DEB='+str(self.deb), success=False), [])
        (folder/'linked.deb').symlink_to(self.deb)
        self.assertEqual(self.invoke('iso', option, success=False), [])

    def test_failures_never_publish_partial_or_leave_stale_output(self):
        for failure in ('start', 'run', 'build', 'cp', 'checksum'):
            self.invoke('iso')
            commands = self.invoke('iso', failure=failure, success=False)
            self.assertFalse((self.dist/'iso').exists())
            if failure == 'run':
                self.assertNotIn('cp', [c[0] for c in commands])

    def test_cancel_removes_container_and_releases_checkout(self):
        proc = subprocess.Popen([self.wrapper, 'iso'], env=dict(self.env, FAIL='signal'))
        try:
            for _ in range(200):
                if (self.base/'started').exists():
                    break
                time.sleep(.01)
            self.assertTrue((self.base/'started').exists())
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=5), 143)
            self.assertTrue((self.base/'removed').exists())
            self.assertFalse(list(self.dist.iterdir()))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_prebuilt_image_and_nonprivileged_actions(self):
        for action in ('test', 'preflight', 'iso-prepare', 'kernel'):
            commands = self.invoke(action, EONOX_BUILDER_IMAGE='local-test:1')
            self.assertEqual(commands[0][0], 'create')
            self.assertIn('local-test:1', commands[0])
            self.assertIn('no-new-privileges', commands[0])
            self.assertNotIn('SYS_ADMIN', commands[0])
        self.assertTrue((self.dist/'kernel/linux-image-fixture.deb').exists())

    def test_package_export_and_failure_preserve_previous_package(self):
        app = self.base/'application'
        app.mkdir()
        for name in ('Makefile','README.md','go.mod','go.sum','cmd','internal','deployment'):
            (app/name).touch()
        opts = ['app', 'APP_DIR='+str(app), 'ALPHA_REVISION=2~alpha']
        cmds = self.invoke(*opts)
        self.assertIn('app', cmds[0])
        self.assertIn('no-new-privileges', cmds[1])
        self.assertNotIn(str(self.root), str(cmds[1]))
        self.invoke(*opts, failure='run', success=False)
        self.assertEqual((app/'dist/eonoxd_1-2~alpha_amd64.deb').read_bytes(), b'pkg')
        self.assertEqual((app/'dist/installer/eonoxd.deb').read_bytes(), b'pkg')
        self.assertEqual((app/'dist/installer/eonox-updater.deb').read_bytes(), b'updater')
        archive = app/'dist/eonoxd_1-2~alpha_amd64.deb'
        archive.write_bytes(b'old release')
        (app/'dist/installer/eonoxd.deb').write_bytes(b'stale')
        self.invoke(*opts)
        self.assertEqual(archive.read_bytes(), b'old release')
        self.assertEqual((app/'dist/installer/eonoxd.deb').read_bytes(), b'pkg')

    def test_invalid_inputs_and_concurrent_build_do_not_delete_output(self):
        self.invoke('iso')
        fd = os.open(self.root, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(self.invoke('iso', success=False), [])
        finally:
            os.close(fd)
        for bad in ['EONOXD_DEB=', 'EONOXD_DEB=/missing', 'INTEL_SRIOV=2', '--privileged']:
            self.assertEqual(self.invoke('iso', bad, success=False), [])
        self.assertTrue((self.dist/'iso').exists())
        (self.dist/'iso/build-inputs.json').unlink()
        self.assertEqual(self.invoke('iso', success=False), [])
        self.assertTrue((self.dist/'iso').exists())
