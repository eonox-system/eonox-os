# Eonox OS

**Development image · Debian 13 amd64 · BIOS and UEFI**

Eonox OS runs real-time virtual machines with QEMU/KVM and libvirt.
It includes a PREEMPT_RT kernel, a Debian recovery kernel, two TuneD
profiles and latency tools.

See [how Eonox fits together](docs/composition.md) for diagrams of the
ISO build and the installed virtualization host.

Manage the base installation from the console or over SSH. The web
interface and [management API](docs/api/README.md) require a separate
application. The [managed installer](#include-the-management-application)
can install it offline. With LAN HTTPS enabled, its default management URL is
`https://<private-ip>:36669/`. The OS-only image has no web listener.

## Install on a host

Enable Intel VT-x or AMD-V and, for PCI passthrough, the IOMMU.
UEFI installations require Secure Boot to be disabled.

> [!WARNING]
> The default RT boot enables PCIe ACS override. Devices in separate
> software groups may still access each other through DMA. Use this
> default only with trusted workloads. Review [native IOMMU grouping](kernel/README.md#acs-override-boot-policy)
> before assigning devices to guests.

1. [Build the ISO](#build-the-iso), run `sha256sum -c SHA256SUMS` in its
   output directory and boot the verified image.
2. Select **Install Eonox OS (text, choose disk manually)**. Configure
   networking, storage and your account. **Partitioning can erase the
   selected disk.** Check the target before confirming.
3. Detach the installer and boot the RT kernel. The host generates SSH
   keys on first boot. Keep the Debian recovery entry available.

### Verify the first boot

```sh
uname -r
cat /sys/kernel/realtime
ls -l /dev/kvm
systemctl is-active ssh
```

Expect the RT kernel, `1`, a KVM device and an active SSH service.
Measure host and guest latency separately under representative load.

## Build the ISO

Run the build in **eonox-os**. Plain `make iso` produces the OS-only
image. To include management, [supply a local application package](#include-the-management-application).

### Docker

From the repository root, choose one [Docker build](docker/README.md).
The launcher builds the Debian tool image, starts a disposable container,
copies verified artifacts back to your account and removes the container.

```sh
# OS only
scripts/docker-build iso

# Complete installer with a directory of local packages
scripts/docker-build iso EONOX_DEBS=../eonoxd/dist/installer
```

The outputs are `dist/iso/eonox-base-trixie-amd64.iso` and
`dist/managed/eonox-amd64.iso` respectively. A full build clears the previous
export of that variant. Run ISO assembly on a trusted Linux amd64 runner.
See the [Docker guide](docker/README.md) for application packaging, runner
privileges, cache volumes and the CI smoke test.

### Native Debian builder

Use a dedicated Debian 13 amd64 builder with Debian mirror access and
12 GiB free after kernel preparation. Install the [image tools](image/README.md)
and [kernel build dependencies](kernel/README.md). The OS builds independently
of the management application. The first build downloads the pinned Debian
sources, applies the RT and Eonox patches and builds the kernel package.
Later builds can use the verified package for the same recipe. The RT and
Debian recovery kernels must share the [same Debian release](kernel/README.md).

Run as an ordinary user from the repository root. Assembly and cleanup of
root-owned build files use sudo.

```sh
make test
make preflight
make iso
```

The OS-only image is `dist/iso/eonox-base-trixie-amd64.iso`.
Each `make iso` clears the selected variant's previous export and old build jobs before starting.
Keep any image you need outside the generated directories.

| Option | Purpose |
| --- | --- |
| `make kernel` | Build or verify the cached RT kernel alone. The ISO targets run this step automatically. |
| `make iso-prepare` | Stage a fresh build without sudo or ISO assembly. |
| `KERNEL_DEB=/absolute/path/to/kernel.deb` | Use a copy matching a [verified kernel digest](kernel/README.md#package-verification-and-cache). |
| `make iso INTEL_SRIOV=1` | Enable [Intel IOMMU and PCI bus reassignment](image/README.md#choose-the-pci-boot-settings). Network interface names may change. |

### Include the management application

Put the trusted Debian packages for one installation in a dedicated directory.
Use one build per package. Include `eonoxd` for management and `eonox-updater`
for offline updates. A verified `trusted.gpg` public keyring alongside the
updater enables signature checks on first boot. Never include a private key.

When both packages are present, the installer also keeps one verified copy of
the installed management package and its checksum in the updater’s root-only
storage. Updater 1.2 and later can use it for the first rollback when an
offline application update skips releases. Allow space for that extra package.

```sh
make iso EONOX_DEBS=/path/to/installer
```

The same option works with `preflight` and `iso-prepare`. The installer takes
every top-level `*.deb` and reads the names and versions from package metadata.
See [Docker builds](docker/README.md#build-the-complete-installer) to prepare
the directory automatically. The complete image always goes to
`dist/managed/eonox-amd64.iso`. Keep that image and its manifests private.
Verify it with `(cd dist/managed && sha256sum -c SHA256SUMS)`.
See [managed image outputs and installation](image/README.md#managed-installer).

## Contribute

Run `make test` without root or a kernel package. Review changes to the
[image file list](packages/image-files.txt). Keep credentials, host keys
and generated files out of Git. For installer changes, follow the
[distribution checklist](docs/decisions/os-distribution.md#how-to-verify-a-release)
and test BIOS, UEFI and recovery on disposable disks.

## Manual security maintenance

On new installations APT uses only the signed Debian 13 security archive.
The automatic APT timers stay masked. During a maintenance window, finish
host operations, stop guests and check console access before updating.

```sh
sudo apt update
apt -s upgrade
sudo apt upgrade
```

Review the proposed packages first. Updates can restart networking, SSH or
virtualization services. The Debian recovery kernel can receive security
revisions. GRUB still selects the separate Eonox RT entry. The RT kernel
and management packages require trusted Eonox releases. Offline Eonox
rollback does not reverse Debian package upgrades. Avoid running two
package managers at once.

Only fixes available in `trixie-security` are offered. Packages or dependencies
available solely in the main Debian archive need a separate reviewed release.
This policy applies at installation time. Existing systems retain their APT
configuration. Changing system sources as root can override this policy.
