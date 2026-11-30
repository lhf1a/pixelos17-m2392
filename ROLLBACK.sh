#!/bin/sh
set -eu
[ "$#" -eq 1 ] && [ -f "$1" ] || exit 2
cat > "$1" <<'BASELINE'
VARIANT=root
KREL=6.18.33-android17-6-lhf1a-g8736a06ec5b5
KSU=BakaSU-builtin
SUSFS=v2.4.0
BASELINE
