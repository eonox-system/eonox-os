#!/bin/bash
# Prepare an unpacked RT kernel in a new directory outside the checkout.
set -euo pipefail
export LC_ALL=C
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
if [[ $# != 2 ]]; then
    echo "Usage: $0 INPUT_DIRECTORY NEW_WORK_DIRECTORY" >&2
    exit 2
fi
inputs=$(realpath -e -- "$1")
work=$(realpath -m -- "$2")
case "$work/" in
    "$(dirname "$here")"/*) echo 'Choose a work directory outside the repository.' >&2; exit 2 ;;
esac
source_pkg=linux-source-6.12_6.12.107-1_all.deb
rt=linux_6.12.107-1.debian.tar.xz
patches=(acs_patch bdf_patch proxmox_style_patch managed_irq_patch)
provenance=$here/source-provenance.json
field() {
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$provenance" "$1"
}
verify() {
    local digest
    digest=$(field "$1")
    if [[ $(sha256sum < "$2" | cut -d' ' -f1) != "$digest" ]]; then
        echo "Checksum mismatch for $1" >&2
        exit 1
    fi
}
verify source_sha256 "$inputs/$source_pkg"
verify rt_debian_tar_sha256 "$inputs/$rt"
series=()
for key in "${patches[@]}"; do
    file="$here/$(field "$key")"
    verify "${key}_sha256" "$file"
    series+=("$file")
done
mkdir -m 700 -- "$work"
cd "$work"
dpkg-deb -x "$inputs/$source_pkg" package
tar -xf package/usr/src/linux-source-6.12.tar.xz
tar -xf "$inputs/$rt" debian/patches-rt
cd linux-source-6.12
while read -r name; do
    case "$name" in ''|'#'*|0043-Add-localversion-for-RT-release.patch) continue ;; esac
    patch --batch --forward --fuzz=0 -p1 < "../debian/patches-rt/$name"
done < ../debian/patches-rt/series
for file in "${series[@]}"; do
    patch --batch --forward --fuzz=0 -p1 < "$file"
done
cp "$here/configs/6.12.107-rt-acs.config" .config
grep -qx 'CONFIG_PREEMPT_RT=y' .config
printf 'Kernel source ready in %s\n' "$PWD"
