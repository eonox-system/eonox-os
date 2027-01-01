# Build the Eonox development ISO

The default recipe excludes the eonoxd package and all its binaries/services. It
includes minimal Debian, QEMU/libvirt dependencies, custom RT/ACS and standard
recovery kernels, `rt-tests` (including cyclictest), Vim, OpenSSH server and the
text Debian Installer.

The pinned builder is live-build `1:20250505+deb13u1`. Additional host tools:
debootstrap, xorriso, squashfs-tools, dosfstools, mtools, cpio, isolinux,
syslinux-common, grub-pc-bin, grub-efi-amd64-bin, util-linux and systemd-inhibit.
Install builder tools separately; never run package installation on the host as
part of an image recipe. The first stage builds the kernel from pinned
sources or verifies its cached package. The [RT kernel documentation](../kernel/README.md)
lists the build dependencies, patches and native grouping opt-out. The live RT menus
and installed normal boot use `pcie_acs_override=downstream,multifunction`.
The installer and live recovery entries omit this option. Use this
compatibility default only with trusted workloads.

The recommended TuneD profile reads the kernel's `affinity_managed`
attributes at profile load time. It excludes kernel-managed interrupts
from affinity writes. Verify the profile with `tuned-adm verify` and check
effective interrupt placement separately before running RT workloads.

## Installer and login

Both **Live OS** entries open a local shell automatically as `live`.
The medium runs a live-config hook that creates this unprivileged user in
the temporary live filesystem. Its password is locked and it has no sudo
access. Anyone with console access can use the shell. The installer skips
this hook and asks you to create your own account. On both OS-only and
managed installations, the installer adds that account to the Debian
`sudo` group, even when you set a root password. Use your own login
password for `sudo`. Skipping user creation leaves group membership alone.

On the live system and installed hosts, pressing Ctrl+Alt+Del at the
console cannot reboot the server. The image masks `ctrl-alt-del.target`
and sets `CtrlAltDelBurstAction=none` for repeated presses. Administrators
can still use `systemctl reboot` for a planned restart.

The BIOS and UEFI install entries start the same text installer. It displays
the wide ASCII EX logo for two seconds before language selection. The installer
still asks for storage, networking and credentials. Edit
[`/etc/issue`](config/includes.chroot/etc/issue) to update both the installer
and local login. Use plain ASCII without getty escape sequences. Keep the
banner within 79 columns and 15 lines to leave room for management details
and the login prompt on an 80×25 console. The image inspector compares the
installed filesystem and the installer startup files with the recipe.

## Choose the PCI boot settings

The standard image keeps the kernel's usual PCI bus numbering. For Intel hosts
that need extra bus numbers for SR-IOV, use the following prepare command
in place of the standard one below.

```sh
python3 scripts/image.py prepare --intel-sriov
```

This adds `intel_iommu=on` and `pci=assign-busses` to the live RT and
normal installed boot. The installer uses `pci=assign-busses` to keep PCI
numbering consistent while configuring networking. Recovery entries omit
these additions. Check management interface names and storage mappings
before reusing configuration from another installation.

The option does not create VFs or select a specific NIC. The operator can
set `EONOX_PCI_REASSIGN=off` in `/etc/default/grub` and run `update-grub`
to omit the extra bus argument from generated entries. Existing Eonox
profiles retain their reviewed command lines.

## Make targets

From the repository root on a dedicated builder, run `make test` to check
the recipe and `make preflight` to check the builder, local inputs and
any cached package without downloading or compiling. Use `make kernel`
to run just the kernel stage. `make iso-prepare` runs the kernel stage
and stages the image without sudo.
Use `make iso` to start a fresh job, assemble and inspect a public
OS-only ISO. Run Make as an ordinary user. The builder uses sudo for assembly
and for old work trees that contain root-owned files.

For an external package, set `KERNEL_DEB` on the Make command line.
Its name, version, architecture and checksum must match the
[verified kernel](../kernel/README.md#package-verification-and-cache).
Use `make iso INTEL_SRIOV=1` to enable the optional Intel policy.
The final `ISO=` line points to `dist/iso/eonox-base-trixie-amd64.iso`. Check
`sha256sum -c SHA256SUMS` inside `dist/iso/`. To repeat the inspection,
use `make inspect ISO=dist/iso/eonox-base-trixie-amd64.iso`.
This build is independent of the management application and rejects
application packages on public media.

## Managed installer

Choose a dedicated folder containing the packages to install. Each package
can execute scripts as root on the target. Authenticate all inputs before
building. An on-media digest detects changes but cannot identify a trusted
publisher. Keep the inputs, combined image and inspection records private.

```sh
debs=/path/to/installer
make preflight EONOX_DEBS="$debs" &&
make iso EONOX_DEBS="$debs"
```

Use `make iso-prepare EONOX_DEBS="$debs"` to stage only. Add `INTEL_SRIOV=1`
for the optional PCI policy. Relative Make paths start at the OS repository
root. Passing an empty value or setting it only in the environment is an
error. The older `EONOXD_DEB=file` accepts a single daemon package for
compatibility. Choose one option per invocation.

- The builder reads ordinary, non-hidden `*.deb` files directly in the folder.
  Subdirectories and unrelated files are ignored. Symlinks, duplicate package
  names, empty selections and unsupported architectures fail validation.
  Use `amd64` or `all`. Include dependencies missing from the base image.
- Include `eonoxd` for management. The builder checks its amd64 architecture,
  executables, static TuneD profiles and managed IRQ helper. Without it the
  installer skips management questions and installs only the selected extras.
- Include `eonox-updater` together with `eonoxd` for offline updates. Optionally
  add the verified **public** keyring as `trusted.gpg` (binary `gpg --export`,
  at most 1 MiB). The native builder needs GnuPG for this check. The installer
  places the keyring at `/etc/eonox-updater/trusted.gpg`. If omitted, provision
  the key separately before using the updater. Never put signing keys here.

The [managed builder](../scripts/managed.py) keeps local packages outside
the live filesystem. It compares all payload hashes and the installer script
with the finished ISO and simulates offline dependency resolution against
the live package database before export. On the target, the installer
checks the entire manifest before installing packages from local files.
It checks each installed version. No online repository is needed for this step.

The complete installer always goes to `dist/managed/eonox-amd64.iso`
in this OS checkout, regardless of the package location. Each full managed
build replaces `dist/managed/` and old `build/managed-*` jobs. It retains
`build/downloads/`, the input folder and the OS-only export in `dist/iso/`.
The package directory is only an input. Keep the package outside generated
job and export directories.

Run `(cd dist/managed && sha256sum -c SHA256SUMS)` to check the ISO.
The adjacent `installer.json` records package names, architectures, versions
and digests, including a digest for the public keyring when supplied. `live-packages.tsv` covers the base filesystem only.

With `eonoxd` included, choose **Install Eonox with management**, select the management interface
and set a temporary web password. Debian Installer verifies the files,
finalizes the OS, installs the packages offline and enables LAN management.
After first boot use the HTTPS address on the console. Check the certificate
fingerprint there before signing in as `admin` and changing the password.

## Standard build

From the repository root, on a dedicated Debian amd64 builder with at least
12 GiB free after kernel preparation, run the following steps.

```sh
python3 scripts/image.py preflight
python3 scripts/image.py prepare
# Substitute the newly printed BUILD_DIRECTORY. Do not reuse a completed build.
python3 scripts/image.py build build-active/base-EXAMPLE
python3 scripts/image.py inspect dist/iso/eonox-base-trixie-amd64.iso
```

Each full build clears `dist/iso/`, previous generated `dist/base-*/` exports
and obsolete jobs under `build-active/`. The manual `build` command keeps
the selected unused preparation. Preparation alone leaves the export intact.
Builds in the same checkout are mutually exclusive. Both boot policies use
the same output path. A failed build leaves no replacement at that path.
The builder renames the entire export into place after inspection succeeds.

Preparation creates a fresh directory and stages the recipe with the
verified custom kernel input. Assembly runs in private mount and PID
namespaces with sleep inhibition.
No host image installation or existing VM lifecycle action is performed. Read
`build-active/base-EXAMPLE/build.log` while the build runs. Use a fresh build directory for each run.
Do not rerun a failed build or reuse an installer target. The build directory
must be on a filesystem that supports device nodes and normal Linux permissions.

The recipe stages only paths listed in [the image manifest](../packages/image-files.txt).
Review additions before changing the list. Keep the two static profiles in
`tuned/` and the overlay free of host-specific settings and keys.
Package and bootstrap downloads are reused through
`downloads/live-build-cache-aptutils-v1/`. The bootstrap includes apt-utils
to keep its version consistent with apt in the binary-stage helper chroot.
Kernel archives and verified packages are cached separately under
`downloads/kernel/`. A failed kernel build stops image preparation.
Generated build trees, caches and ISO files stay ignored. Each output directory
contains the ISO, SHA256SUMS, input/recipe manifest and, after inspection, a
package manifest and static audit receipt. Signed rolling Debian mirrors are
used; package manifests do not establish bit-for-bit reproducibility. Keep
build/boot/install/physical/latency evidence separate.

The installer late command runs `/usr/lib/eonox/finalize-install` inside the
marked target. It finalizes signed Debian trixie/updates/security sources,
hostname `eonox`, ordered SSH key generation and installed GRUB. With an EFI
partition mounted, it refreshes both Debian and removable boot paths and derives
their search UUID and GRUB prefix from the target filesystem. Existing EFI
vendor data is retained. Completed finalization refuses replay.

Image SSH host keys are removed before packaging. A first-boot unit generates
keys before `ssh.service`. Each installation receives its own keys. Console/SSH
user accounts and passwords are selected in the installer, not stored in the ISO.
