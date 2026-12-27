# RT kernel input for the ISO

The image requires the binary package identified in
[packages/inputs.json](../packages/inputs.json). The release string
`6.12.107-eonox-rt-amd64` and package version `6.12.107-2+eonox1`
are used by the package list, initramfs hook, GRUB and inspection checks.
Keep these identifiers consistent. The installed GRUB menu also includes
a stock Debian recovery kernel.

## Rebuild on Debian amd64

Use a dedicated Debian 13 builder with Python 3, patch, dpkg-dev, xz-utils,
build-essential, debhelper, bc, bison, flex, libelf-dev, libssl-dev, kmod, cpio,
rsync and the Debian Linux build dependencies. Prepare inputs outside
the checkout. Keep private signing material outside the checkout too.

1. Obtain the two Debian inputs listed as `source_url` and `rt_patch_url`
   in [source-provenance.json](source-provenance.json). Use signed Debian
   archive metadata to verify the packages. If a mirror rotated them out,
   use the corresponding version from the Debian snapshot archive.
   Place `linux-source-6.12_6.12.107-1_all.deb` and
   `linux_6.12.107-1.debian.tar.xz` in the same input directory.
2. From the repository root, set `inputs` to that directory. Set `work`
   to a **new** path outside this checkout. Run as an ordinary user.

```sh
kernel/prepare.sh "$inputs" "$work"
(
  cd "$work/linux-source-6.12" || exit 1
  export KBUILD_BUILD_USER=eonox KBUILD_BUILD_HOST=builder
  export DEBFULLNAME="Eonox kernel builder" DEBEMAIL=builder@example.invalid
  export KDEB_PKGVERSION=6.12.107-2+eonox1 KDEB_COMPRESS=xz
  make olddefconfig &&
  make prepare &&
  test "$(make -s kernelrelease)" = 6.12.107-eonox-rt-amd64 &&
  make run-command KBUILD_RUN_COMMAND=./scripts/package/mkdebian &&
  dpkg-buildpackage --build=binary --no-pre-clean --unsigned-changes -j4 -aamd64
)
```

Run the packaging step from the shell so the Debian rules start with
their own Make flags. Adjust `-j4` to fit the builder.

The preparation script checks SHA-256 for both archives and all four local
patches. It applies the Debian RT series except the local version suffix,
then the ACS override, BDF selector, updated ACS implementation and managed
IRQ changes in order. The config supplies the release suffix. Ten optional
industrial PC watchdog, LED and battery module selections are omitted from
the public baseline. Review the resolved configuration for your hardware.
Keep the generated tree, module signing keys and build logs private.

3. Inspect the resulting package before use. From the repository root,
   with `work` still set, run the following commands.

```sh
deb=$(python3 -c 'import json; print(json.load(open("packages/inputs.json"))["kernel"]["path"])')
pkg="$work/$(basename "$deb")"
dpkg-deb -f "$pkg" Package Version Architecture
sha256sum "$pkg"
```

Check the package name, version and architecture against the manifest.
The pinned digest identifies a reference build. Local build metadata,
configuration and fresh signing keys can change the digest. For a reviewed
local rebuild, record the verified hash in `kernel.sha256` in your local
`packages/inputs.json`. Keep the reference pin in version control unless
deliberately updating the release. Never disable verification. Use
`make preflight KERNEL_DEB="$pkg"` and `make iso KERNEL_DEB="$pkg"` to
keep the reviewed input outside the checkout. Alternatively, place it
at the ignored path with `install -Dm0644 "$pkg" "$deb"`.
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
