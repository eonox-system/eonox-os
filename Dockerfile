# syntax=docker/dockerfile:1
# BuildKit skips the Go toolchain when building the default OS target.
FROM debian:trixie-slim AS tools
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates dpkg-dev gcc libc6-dev make util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --user-group --create-home builder \
    && install -d -o builder -g builder /work
COPY --chmod=755 docker/entrypoint /usr/local/bin/eonox-build
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/eonox-build"]

# Optional, independent packaging target. No Go tools in the OS builder.
FROM tools AS app
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=golang:1.26-trixie /usr/local/go /usr/local/go
ENV PATH="/usr/local/go/bin:${PATH}" GOTOOLCHAIN=local

FROM tools AS os
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        bc bison build-essential cpio curl debhelper fakeroot flex kmod libelf-dev \
        libssl-dev openssl patch pkgconf rsync xz-utils zstd \
        apt-utils bzip2 debian-archive-keyring debootstrap dosfstools file \
        grub-efi-amd64-bin grub-pc-bin isolinux live-build=1:20250505+deb13u1 \
        mtools python3 gpg squashfs-tools sudo syslinux-common wget xorriso \
    && rm -rf /var/lib/apt/lists/* \
    && printf '%s\n' 'Defaults:builder env_keep += "EONOX_CONTAINER"' \
        'builder ALL=(root) NOPASSWD: /usr/bin/python3 * _assemble *' >/etc/sudoers.d/eonox \
    && chmod 0440 /etc/sudoers.d/eonox && visudo -cf /etc/sudoers.d/eonox
ENV EONOX_CONTAINER=1
CMD ["test"]
