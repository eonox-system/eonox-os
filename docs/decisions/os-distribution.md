# Independent Eonox OS build

The default image installs a Debian host for Linux virtualization. It must
build from this repository alone. The optional [managed installer](../../image/README.md#managed-installer)
accepts a directory of separately built packages through `EONOX_DEBS`. Only installer
integration belongs here. Keep application code, binaries and combined media
out of the public tree and public releases. The checklist below covers
the OS-only image.

## Inputs for a complete public build

- Debian release, architecture, tool versions, package lists and a manifest of pinned inputs.
- Kernel source references, upstream versions, ordered patch series, configuration, local build steps and a way to verify the resulting package.
- Installer, boot configuration, static TuneD profiles and recovery procedures. Keep every required input accessible from a clean checkout or a documented public download.
- Attribution, notices, applicable source and rebuild instructions for the components being distributed.

## How to verify a release

1. Build on a clean machine using the documented inputs. Record changes in package hashes when rebuilding instead of assuming byte-for-byte identity.
2. Inspect the ISO and the installed filesystem for the expected kernel, recovery option and static profiles. Confirm that daemon binaries, services, management accounts and credentials have not been bundled.
3. Exercise BIOS and UEFI installation, reboot and recovery on disposable disks. Describe exactly which checks passed. Record physical tests separately and omit machine identifiers from published reports.
4. Document supported hardware and limitations. Report measured guest latency separately from host measurements.

The [REST overview](../api/README.md) applies only to hosts running the separate management application. An OS-only installation does not provide those endpoints.
