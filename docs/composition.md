# How Eonox fits together

Eonox OS is a Debian 13 amd64 virtualization host. One ISO carries a
text installer and two ways to boot the same live filesystem. The installed
host can run virtual machines independently of the optional web application.

## From source to ISO

The arrows show what each build step consumes. The two kernels reach
the image by different paths.

```mermaid
flowchart TD
    sources["Pinned Debian Linux sources<br/>RT series and four local patches"] --> build["Build with the Eonox RT config"]
    build --> rt["Verified RT kernel .deb"]
    reuse["Matching cache entry<br/>or verified package copy"] --> rt
    rt --> stage["Stage a fresh job<br/>lb config"]
    recipe["Image files and boot policy<br/>Two TuneD profiles"] --> stage
    stage --> assemble["Debian live-build<br/>lb build"]
    debian["Debian packages<br/>including the matching recovery kernel"] --> assemble
    assemble --> media["Hybrid BIOS and UEFI ISO<br/>Live filesystem and text installer"]
    deb["Optional package directory<br/>EONOX_DEBS"] -. Installer payload only .-> assemble
    media --> inspect["Inspect packages, kernels,<br/>boot menus and installer"]
    inspect -->|Default| base["OS-only ISO<br/>dist/iso/"]
    inspect -->|With verified payload| managed["Managed ISO<br/>dist/managed/"]
```

1. **Resolve the RT kernel.** The [kernel builder](../kernel/README.md)
   checks its cache against the recipe. On a miss it verifies the source
   archives, applies the Debian RT series, then applies the ACS override,
   BDF selector, updated ACS implementation and managed IRQ patches in order.
   It builds the kernel with the Eonox configuration. An explicit `KERNEL_DEB`
   must match the [verified package](../kernel/README.md#package-verification-and-cache) exactly.
2. **Stage the recipe.** [The image builder](../scripts/image.py) copies the
   [listed image files](../packages/image-files.txt), the RT package and
   both [TuneD profiles](../tuned/) into a fresh job. It records the recipe
   and kernel digests in `build-inputs.json`. `make iso-prepare` stops after
   configuration and leaves any existing ISO in place.
3. **Assemble the medium.** [Debian live-build](../image/auto/config) builds
   a minimal system from signed Debian repositories and the staged inputs.
   The [package list](../image/config/package-lists/base.list.chroot) requests
   QEMU, libvirt, OVMF for UEFI guests, TuneD, `rt-tests`, OpenSSH and both
   kernels. A build-only APT preference pins `linux-image-amd64` to the
   Debian version used by the RT recipe. The inspector rejects missing,
   mismatched or additional kernel packages.
   The builder compresses the live filesystem as SquashFS and adds the
   installer and [boot menus](../image/config/hooks/live/0900-boot-menu.hook.binary).
4. **Inspect and export.** The default OS builder checks the finished medium and
   rejects any bundled management package. A successful build puts
   `eonox-base-trixie-amd64.iso`, `SHA256SUMS`, `build-inputs.json`,
   `packages.tsv` and `inspection/result.json` under `dist/iso/`.
   The inspector generates `packages.tsv` from the final live system's
   package database, including dependencies and installed versions.

For a [managed ISO](../image/README.md#managed-installer), put the daemon,
updater and any additional Debian packages in one folder. Pass the folder to
`make iso EONOX_DEBS=...` in this repository. The OS builder stages a fresh
recipe with each package on the medium and its checksum in the installer.
It exports the complete image to `dist/managed/eonox-amd64.iso`. Both variants use the same OS
recipe. Neither takes an existing ISO as input. The managed installer
installs the selected packages on the target disk after OS finalization.

> [!IMPORTANT]
> A full `make iso` removes the selected variant's previous export and old jobs **before**
> starting. It can reuse verified kernel inputs, Debian downloads and the
> bootstrap cache. If the build fails, the export path stays empty.
> See the [build instructions](../image/README.md#make-targets).

## From ISO to running host

**Live OS** boots either kernel with the same compressed filesystem and
a temporary console account. **Install** starts Debian Installer with its
own kernel. It asks for the disk, network and account, then copies the
prepared filesystem to disk. The [installer configuration](../image/config/includes.installer/preseed.cfg)
runs [finalize-install](../image/config/includes.chroot/usr/lib/eonox/finalize-install)
in the target to configure APT, the hostname and GRUB. On first boot the
host generates its own SSH keys before starting SSH.

```mermaid
flowchart TD
    console["Console or SSH"] -->|Host tools| libvirt["libvirt"]
    browser["Browser or API client"] -. HTTPS .-> app["Optional eonoxd application"]
    app -. VM management .-> libvirt
    libvirt -->|Manages| qemu["QEMU virtual machines"]
    qemu -->|Hardware acceleration| kvm["KVM in the running Linux kernel"]
    grub["Installed GRUB"] -->|Boots one kernel| kernel["Eonox RT by default<br/>Debian for recovery"]
    kernel -->|Provides| kvm
    tuned["TuneD"] -->|Applies host settings| kernel
```

The dashed path requires the separate management application. The OS-only
image provides console and SSH access. The web UI and [management API](api/README.md)
become available with the application. When LAN HTTPS is enabled, use the
host's configured address and port, normally `https://<private-ip>:36669/`.

The [base policy](../image/config/hooks/live/0500-base-policy.hook.chroot)
selects `eonox-realtime` and also ships `eonox-default`. The image leaves
guest CPU placement to the operator. Review the [ACS override policy](../kernel/README.md#acs-override-boot-policy)
before assigning devices. Verify boot, hardware isolation and latency on
the target host separately from the static ISO checks.
