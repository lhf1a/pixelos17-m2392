#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
source ./target.conf
dist=../build_k618_root/dist
grep -Fxq "KREL=$KREL" "$dist/variant.txt"
mkdir -p inputs/{kernel,evox}
for n in boot vendor_boot dtbo vendor_dlkm system_dlkm; do cp "$dist/$n.img" inputs/kernel/; done
# Fixed linear extents from this exact EvoX super; the pinned digests below reject other builds.
dd if=../evox/super.img of=inputs/evox/odm_a.img bs=1M iflag=skip_bytes,count_bytes skip=1048576 count=11440128 status=none
dd if=../evox/super.img of=inputs/evox/vendor_a.img bs=1M iflag=skip_bytes,count_bytes skip=7948206080 count=3358572544 status=none
sha256sum -c inputs.sha256
