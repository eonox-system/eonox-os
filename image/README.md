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

Supply a trusted local package explicitly. It will run with installation
privileges on the target. An on-media digest detects changes to the package
but cannot authenticate its publisher. Keep managed images, packages,
temporary directories and inspection records private.

```sh
deb=/absolute/path/to/eonoxd.deb
make preflight EONOXD_DEB="$deb" &&
make iso EONOXD_DEB="$deb"
```

Use `make iso-prepare EONOXD_DEB="$deb"` to stage only. Add
`INTEL_SRIOV=1` to either installer variant for the optional PCI policy.
Relative package paths start at the OS repository root, including with
`make -C`. The package must be a regular file. Passing an empty value or
setting it only in the environment is an error.

The [managed builder](../scripts/managed.py) checks the package identity,
amd64 architecture, required executables, both static TuneD profiles and
the managed IRQ helper. It uses the same kernel builder and live-build
recipe as the base image. The package stays outside the live filesystem.
The builder checks the finished media against the supplied package digest
and the [installer script](../scripts/install-management) before export.

The complete installer always goes to `dist/managed/eonox-amd64.iso`
in this OS checkout, regardless of the package location. Each full managed
build replaces `dist/managed/` and old `build/managed-*` jobs. It retains
`build/downloads/`, the input package and the OS-only export in `dist/iso/`.
The package directory is only an input. Keep the package outside generated
job and export directories.

Run `(cd dist/managed && sha256sum -c SHA256SUMS)` to check the ISO.
The adjacent `installer.json` records the application
version and digest. `live-packages.tsv` covers the base filesystem only.

Choose **Install Eonox with management**, select the management interface
and set a temporary web password. Debian Installer verifies the package,
finalizes the OS, installs the package offline and enables LAN management.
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
