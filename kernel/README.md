# RT kernel input for the ISO

The image requires the binary package identified in
[packages/inputs.json](../packages/inputs.json). The release string
`6.12.122-eonox-rt-amd64` and package version `6.12.122-1+eonox1`
are used by the package list, initramfs hook, GRUB and inspection checks.
Keep these identifiers consistent. The installed GRUB menu also includes
a stock Debian recovery kernel, `6.12.122+deb13-amd64`.

Both use Debian Linux `6.12.122-1`. The [build-only APT preference](../image/config/archives/eonox-kernel.pref.chroot)
selects the matching `linux-image-amd64` package and its exact dependency.
If that version is unavailable, the ISO build stops. The preference is
removed before publication so installed hosts can receive Debian updates.
When updating the pin, verify both archive hashes against the signed Trixie
package and source indexes, update both kernel selections and boot entries,
then run `scripts/docker-build kernel` before rebuilding the ISO.

## Build on Debian amd64

Run as an ordinary user from the OS repository root. Install Python 3,
curl, ca-certificates, patch, dpkg-dev, xz-utils, build-essential,
debhelper, fakeroot, bc, bison, flex, libelf-dev, libssl-dev, openssl,
kmod, cpio, rsync and the Debian Linux build dependencies on your builder.
Use a writable `TMPDIR` outside the repository with enough disk space for
the extracted kernel, objects and packaging. The build removes its temporary
tree, including the module signing key, when it exits.

```sh
make kernel
```

This runs the same kernel stage as `make iso-prepare` and `make iso`.
It never installs a kernel on the builder. Kernel compilation defaults to
one job per available logical CPU, as reported by `nproc` on the builder.
Set `KERNEL_JOBS=8` to override the count. The final `KERNEL_PACKAGE=` line shows
the selected package. The ISO targets find it automatically.

### Sources and patches

On a cache miss the builder downloads the two HTTPS archives from
[source-provenance.json](source-provenance.json) into
`downloads/kernel/sources/`. It verifies their SHA-256 digests before
unpacking them. For offline kernel builds, supply both files in a directory
with `make kernel KERNEL_INPUTS=/absolute/path/to/inputs`. The directory
is read-only to the builder. If the mirror rotates the files out, use
the same versions from the Debian snapshot archive. Verify new pins against
signed Debian metadata before updating the recipe.

- `linux-source-6.12_6.12.122-1_all.deb`
- `linux_6.12.122-1.debian.tar.xz`

`kernel/prepare.sh` verifies the configuration and all four local patches.
It applies the Debian RT series except its local version suffix, followed
by the ACS override, BDF selector, updated ACS implementation and managed
IRQ changes in order. The configuration and patch filenames record their
original versions. The builder runs `make olddefconfig` on the selected
source tree with the existing RT configuration and Eonox suffix.
The builder checks the resolved RT configuration and kernel release before
running Debian packaging. Review the resolved configuration for your
hardware. Ten optional industrial PC watchdog, LED and battery module
selections are omitted from this baseline.

### Package verification and cache

The builder checks the package identity, boot image, RT configuration
and module tree. It stores the image package and its digest together under
`downloads/kernel/<recipe-sha256>/`. The cache key covers the source pins,
patch and configuration pins, and build scripts. A changed recipe selects
a new cache entry. If a checksum fails, investigate and remove only the
affected cache entry before retrying. Keep the matching receipt and
package for later verification of prepared images.

Build metadata and signing keys can change a local package digest. Each
image records the actual digest. An explicit `KERNEL_DEB` must match the
package name, version, architecture and verified digest. The builder uses
the `kernel.sha256` reference in [packages/inputs.json](../packages/inputs.json)
when present. This release uses the matching builder's local recipe cache
instead. Keep the cache available when passing a copy of its package.
An external package alone cannot establish its own digest.
Continue with the [ISO recipe](../image/README.md).

## Managed interrupts

The [managed IRQ patch](patches/managed-irq-6.12.107.patch) adapts the
upstream proposal linked in its header to this kernel. With a reviewed
`isolcpus=managed_irq,domain,<guest CPUs>` policy it targets managed
vectors at housekeeping CPUs and bounds storage queues to that pool.
The kernel exposes `/sys/kernel/eonox_managed_irq` and per-IRQ
`affinity_managed` attributes. Verify effective placement and latency
on the target hardware. The ISO sets no fixed guest CPU pool.

## ACS override boot policy

Normal RT entries pass `pcie_acs_override=downstream,multifunction`.
This changes software grouping and may allow peer-to-peer DMA outside
the IOMMU. Only use this default with trusted workloads. For native
grouping, remove the option at boot or set `EONOX_ACS_OVERRIDE=native`
in `/etc/default/grub`, remove explicit overrides and regenerate GRUB.
Recovery and installer entries omit the override. See the
[optional Intel policy](../image/README.md#choose-the-pci-boot-settings)
for PCI bus reassignment.
