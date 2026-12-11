#!/usr/bin/env bash
# Compile a source-only resource overlay into a caller-selected work directory.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $# = 2 ]] || { echo "usage: $0 ims-rro|ims-audio-rro|aod-rro|carrier-rro|systemui-rro OUT.apk" >&2; exit 2; }
case "$1" in ims-rro|ims-audio-rro|aod-rro|carrier-rro|systemui-rro) src="$here/$1";; *) exit 2;; esac
sdk=${ANDROID_SDK_ROOT:-/mnt/spx-workspace/toolchains/sq2-graphics/sdk}
tools=${ANDROID_BUILD_TOOLS:-$sdk/android-15}
platform=${ANDROID_PLATFORM_JAR:-$sdk/android-35/android.jar}
out=$2
mkdir -p "$(dirname "$out")"
work=$(mktemp -d "$(dirname "$out")/.rro.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
"$tools/aapt2" compile --dir "$src/res" -o "$work/res.zip"
"$tools/aapt2" link -I "$platform" --manifest "$src/AndroidManifest.xml" --no-resource-removal --no-resource-deduping -o "$work/unsigned.apk" "$work/res.zip"
"$tools/zipalign" -f 4 "$work/unsigned.apk" "$work/aligned.apk"
key=${RRO_KEYSTORE:-$here/../out/rro-signing-local.jks}
alias=${RRO_KEY_ALIAS:-m2392}
: "${RRO_KEY_PASSWORD:=android}"
export RRO_KEY_PASSWORD
if [[ ! -f "$key" ]]; then
  [[ ! -v RRO_KEYSTORE ]] || { echo "RRO_KEYSTORE does not exist" >&2; exit 1; }
  mkdir -p "$(dirname "$key")"
  (umask 077; keytool -genkeypair -keystore "$key" -storepass:env RRO_KEY_PASSWORD -keypass:env RRO_KEY_PASSWORD -alias "$alias" -keyalg RSA -dname CN=m2392-local-RRO -validity 3650)
fi
"$tools/apksigner" sign --v4-signing-enabled false --ks "$key" --ks-key-alias "$alias" --ks-pass env:RRO_KEY_PASSWORD --out "$work/signed.apk" "$work/aligned.apk"
"$tools/apksigner" verify "$work/signed.apk"
mv -T "$work/signed.apk" "$out"
