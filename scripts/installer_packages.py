"""Validate explicitly selected local Debian packages for offline installation."""
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import tempfile

import image


@dataclass(frozen=True)
class Package:
    source: Path
    name: str
    version: str
    architecture: str
    sha256: str

    def record(self):
        return dict(package=self.name, version=self.version,
                    architecture=self.architecture, sha256=self.sha256)


@dataclass
class Payload:
    packages: dict[str, Package]
    key: Path | None = None
    key_sha256: str | None = None

    def files(self):
        for pkg in self.packages.values():
            yield pkg.name + '.deb', pkg.source, pkg.sha256
        if self.key:
            yield 'trusted.gpg', self.key, self.key_sha256

    def hashes(self):
        return {name: digest for name, _, digest in self.files()}


def public_key_digest(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024**2:
        raise ValueError('Expected a regular public trusted.gpg file up to 1 MiB')
    # Only accept a binary public export. A private key, text, appended data
    # or a local key database must never reach the installation medium.
    digest = image.sha(path)
    with tempfile.TemporaryDirectory() as work:
        ring = Path(work)/'public.gpg'
        ring.write_bytes(path.read_bytes())
        exported = subprocess.run(
            ['gpg', '--no-options', '--batch', '--homedir', work, '--no-default-keyring',
             '--no-auto-check-trustdb', '--lock-never', '--keyring', ring, '--export'],
            capture_output=True)
        if (exported.returncode or not exported.stdout or exported.stdout != ring.read_bytes()
                or image.sha(ring) != digest):
            raise ValueError('trusted.gpg must be a binary GnuPG public key export')
    return digest


def read_package(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected a regular Debian package: ' + path.name)
    digest = image.sha(path)

    def field(name):
        return image.output(['dpkg-deb', '-f', path, name]).strip()

    name, version, arch = field('Package'), field('Version'), field('Architecture')
    # Only validated package names become media filenames or installer input.
    if not re.fullmatch(r'[a-z0-9][a-z0-9+.-]+', name):
        raise ValueError('Invalid Package field in ' + path.name)
    if arch not in ('amd64', 'all') or (name == 'eonoxd' and arch != 'amd64'):
        raise ValueError(f'Unsupported Architecture for {name}: {arch}')
    image.run(['dpkg', '--validate-version', version])
    return Package(path, name, version, arch, digest)


def select(path, *, single=False):
    if single:
        paths = [path]
    else:
        if path.is_symlink() or not path.is_dir():
            raise ValueError('EONOX_DEBS must point to a package directory')
        paths = sorted(p for p in path.glob('*.deb') if not p.name.startswith('.'))
        if not paths:
            raise ValueError('No *.deb files in EONOX_DEBS')
    packages = {}
    for file in paths:
        pkg = read_package(file)
        if single and pkg.name != 'eonoxd':
            raise ValueError('Expected Package: eonoxd for EONOXD_DEB')
        if pkg.name in packages:
            raise ValueError(f'Duplicate package {pkg.name}. Keep just one build in EONOX_DEBS.')
        packages[pkg.name] = pkg
    result = Payload(dict(sorted(packages.items())))
    if 'eonox-updater' in packages:
        if 'eonoxd' not in packages:
            raise ValueError('Include eonoxd with eonox-updater for a fresh installation')
        key = path/'trusted.gpg'
        if key.exists() or key.is_symlink():
            result.key_sha256 = public_key_digest(key)
            result.key = key
    return result


def check_dependencies(squash, folder):
    # Simulate against the ISO's actual package database, without host sources,
    # package lists, or downloads. Fail before exporting an unusable installer.
    with tempfile.TemporaryDirectory(dir=squash.parent) as tmp:
        status = Path(tmp)/'status'
        with status.open('wb') as out:
            image.run(['unsquashfs', '-cat', squash, 'var/lib/dpkg/status'], stdout=out)
        sources = Path(tmp)/'empty.list'
        sources.touch()
        lists = Path(tmp)/'lists'
        lists.mkdir()
        image.run(['apt-get', '-s', '--no-remove', '--no-install-recommends',
                   '-o', 'Dir::State::status='+str(status),
                   '-o', 'Dir::Etc::sourcelist='+str(sources), '-o', 'Dir::Etc::sourceparts='+str(lists),
                   '-o', 'Dir::State::lists='+str(lists), 'install', *sorted(folder.glob('*.deb'))])
