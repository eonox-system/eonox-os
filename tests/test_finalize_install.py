"""Installer policy and stale EFI regression tests without host boot access."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

FINALIZE = Path(__file__).resolve().parents[1] / 'image/config/includes.chroot/usr/lib/eonox/finalize-install'


class Finalization(unittest.TestCase):
    def fixture(self, work, uuid, prefix='/boot/grub', efi=True):
        root = work / 'target'
        for name in ['usr/share/eonox', 'usr/share/keyrings', 'etc/apt/sources.list.d', 'etc/ssh', 'boot/grub']:
            (root / name).mkdir(parents=True, exist_ok=True)
        (root / 'usr/share/eonox/build-inputs.json').write_text('{}')
        (root / 'usr/share/keyrings/debian-archive-keyring.gpg').write_text('fixture keyring')
        (root / 'etc/apt/sources.list').write_text('deb cdrom:[old] trixie main\n')
        (root / 'etc/apt/sources.list.d/live.list').write_text('deb file:/run/live/medium trixie main\n')
        (root / 'etc/hosts').write_text('127.0.0.1 localhost\n127.0.1.1 old-name\n::1 localhost\n')
        (root / 'etc/ssh/ssh_host_ed25519_key').write_text('fixture build key')
        for name in ['var/cache/apt', 'var/cache/apt/archives', 'var/lib/apt/lists']:
            (root / name).mkdir(parents=True, exist_ok=True)
            (root / name).chmod(0o700)
        (root / 'probe.json').write_text(json.dumps({'uuid': uuid, 'prefix': prefix, 'efi': efi}))
        mock = work / 'mock'
        mock.mkdir()
        chroot = mock / 'chroot'
        chroot.write_text('''#!/usr/bin/python3
import json,sys
from pathlib import Path
r=Path(sys.argv[1]);command=sys.argv[2:];probe=json.loads((r/'probe.json').read_text())
with (r/'calls').open('a') as log:log.write(json.dumps(command)+'\\n')
if command[0]=='mountpoint':sys.exit(0 if probe['efi'] else 1)
elif command[0]=='grub-probe':print(probe['uuid'])
elif command[0]=='grub-mkrelpath':print(probe['prefix'])
elif command[0]=='grub-install':
 target=r/'boot/efi/EFI'/('BOOT' if '--removable' in command else 'debian')
 target.mkdir(parents=True,exist_ok=True)
 (target/('BOOTX64.EFI' if '--removable' in command else 'grubx64.efi')).write_text('fixture binary')
elif command[0]=='update-grub':(r/'boot/grub/grub.cfg').write_text('fixture main GRUB')
elif command[0] in ('chown','usermod'):pass
else:sys.exit('unexpected native command')
''')
        systemctl = mock / 'systemctl'
        systemctl.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$EONOX_OS_ROOT/service-calls"\n')
        sync = mock / 'sync'
        sync.write_text('#!/bin/sh\nexit 0\n')
        for command in [chroot, systemctl, sync]:
            command.chmod(0o755)
        env = dict(os.environ, EONOX_OS_ROOT=str(root), PATH=str(mock) + ':' + os.environ['PATH'])
        return root, env

    def invoke(self, env, success=True, user=None):
        result = subprocess.run(['sh', str(FINALIZE)] + ([] if user is None else [user]), env=env, text=True, capture_output=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def test_only_selected_login_joins_sudo(self):
        for user in ('operator', None, 'root', 'daemon', 'missing', '-invalid'):
            with self.subTest(user=user), tempfile.TemporaryDirectory() as directory:
                root, env = self.fixture(Path(directory), '1111-2222', efi=False)
                (root/'etc/passwd').write_text('root:x:0:0::/:/bin/sh\ndaemon:x:1:1::/:/bin/false\n'
                                               'other:x:1000:1000::/:/bin/sh\noperator:x:1001:1001::/:/bin/sh\n')
                self.invoke(env, user in ('operator', None), user)
                calls = (root/'calls').read_text().splitlines() if (root/'calls').exists() else []
                groups = [json.loads(c) for c in calls if 'usermod' in c]
                self.assertEqual(groups, [['usermod', '-aG', 'sudo', 'operator']] if user == 'operator' else [])

    def test_fresh_target_has_signed_sources_unique_keys_and_hostname(self):
        with tempfile.TemporaryDirectory() as directory:
            root, env = self.fixture(Path(directory), '11111111-2222-3333-4444-555555555555')
            self.invoke(env)
            sources = (root / 'etc/apt/sources.list.d/eonox.sources').read_text()
            recipe = FINALIZE.parents[3]/'etc/apt'
            self.assertEqual(sources, (recipe/'sources.list.d/eonox.sources').read_text())
            self.assertEqual([line for line in sources.splitlines() if line.startswith('Suites:')],
                             ['Suites: trixie-security'])
            self.assertEqual(sources.count('URIs:'), 1)
            self.assertIn('URIs: https://security.debian.org/debian-security', sources)
            self.assertEqual(sources.count('Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg'), 1)
            pin = (recipe/'preferences.d/90-eonox-managed.pref').read_text()
            self.assertIn('linux-image-*-eonox-rt-amd64 eonoxd eonox-updater', pin)
            self.assertIn('Pin-Priority: -1', pin)
            self.assertIn('NeverAutoRemove', (recipe/'apt.conf.d/99eonox-rt').read_text())
            hook = FINALIZE.parents[4]/'hooks/live/0500-base-policy.hook.chroot'
            self.assertIn('mask apt-daily.timer apt-daily-upgrade.timer', hook.read_text())
            self.assertFalse((root / 'etc/apt/sources.list.d/live.list').exists())
            self.assertNotIn('cdrom:', (root / 'etc/apt/sources.list').read_text())
            self.assertFalse((root / 'etc/ssh/ssh_host_ed25519_key').exists())
            self.assertEqual((root / 'etc/hostname').read_text(), 'eonox\n')
            self.assertIn('127.0.0.1 localhost', (root / 'etc/hosts').read_text())
            self.assertIn('127.0.1.1\teonox', (root / 'etc/hosts').read_text())
            self.assertIn('eonox-ssh-hostkeys.service', (root / 'service-calls').read_text())
            self.assertEqual((root / 'var/lib/apt/lists').stat().st_mode & 0o777, 0o755)
            self.assertEqual((root / 'var/cache/apt/archives').stat().st_mode & 0o777, 0o755)

    def test_installed_console_clears_previous_banner_on_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            root, env = self.fixture(Path(directory), '1111-2222')
            self.invoke(env)
            units = root / 'etc/systemd/system'
            dropin = units / 'getty@.service.d/20-eonox-banner.conf'
            # Keep Debian's login arguments and let agetty clear the virtual console.
            self.assertEqual(dropin.read_text().splitlines(), [
                '[Service]',
                'ExecStart=',
                r"ExecStart=-/sbin/agetty -o '-- \\u' --noreset - ${TERM}",
            ])
            self.assertFalse((units / 'serial-getty@.service.d').exists())

    def test_reused_efi_files_are_replaced_from_current_boot_filesystem(self):
        with tempfile.TemporaryDirectory() as directory:
            uuid = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
            root, env = self.fixture(Path(directory), uuid, '/grub')
            for vendor in ['debian', 'BOOT']:
                target = root / 'boot/efi/EFI' / vendor
                target.mkdir(parents=True)
                (target / 'grub.cfg').write_text('search --fs-uuid old-uuid\n')
            keep = root / 'boot/efi/keep-other-vendor'
            keep.write_text('retained data')
            self.invoke(env)
            for vendor in ['debian', 'BOOT']:
                config = (root / 'boot/efi/EFI' / vendor / 'grub.cfg').read_text()
                self.assertIn(uuid, config)
                self.assertIn('set prefix=($root)/grub', config)
                self.assertIn('configfile $prefix/grub.cfg', config)
                self.assertNotIn('old-uuid', config)
            self.assertEqual(keep.read_text(), 'retained data')
            self.assertTrue((root / 'boot/efi/EFI/BOOT/BOOTX64.EFI').is_file())

    def test_bios_does_not_write_an_unmounted_efi_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root, env = self.fixture(Path(directory), '1111-2222', efi=False)
            self.invoke(env)
            self.assertFalse((root / 'boot/efi').exists())

    def test_unmarked_host_and_completed_installation_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root, env = self.fixture(Path(directory), '1111-2222')
            marker = root / 'usr/share/eonox/build-inputs.json'
            marker.unlink()
            self.assertIn('image marker', self.invoke(env, False).stderr)
            marker.write_text('{}')
            self.invoke(env)
            self.assertIn('already finalized', self.invoke(env, False).stderr)

    def test_invalid_uuid_cannot_be_written_into_grub(self):
        with tempfile.TemporaryDirectory() as directory:
            root, env = self.fixture(Path(directory), 'bad-uuid; injected')
            self.assertIn('Invalid target boot filesystem UUID', self.invoke(env, False).stderr)
            self.assertFalse((root / 'boot/efi/EFI/debian/grub.cfg').exists())


if __name__ == '__main__':
    unittest.main()
