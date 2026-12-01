#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ $# = 1 ]] || { echo "usage: $0 OUT.apk" >&2; exit 2; }
out=$1
src="$here/hyperos-switch"
sdk=${ANDROID_SDK_ROOT:-/mnt/spx-workspace/toolchains/sq2-graphics/sdk}
tools=${ANDROID_BUILD_TOOLS:-$sdk/android-15}
platform=${ANDROID_PLATFORM_JAR:-$sdk/android-35/android.jar}
mkdir -p "$(dirname "$out")"
work=$(mktemp -d "$(dirname "$out")/.hyperos-switch.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/classes" "$work/dex"

"$tools/aapt2" compile --dir "$src/res" -o "$work/resources.zip"
"$tools/aapt2" link -I "$platform" --manifest "$src/AndroidManifest.xml" \
    --java "$work" -o "$work/unsigned.apk" "$work/resources.zip"
javac --release 8 -cp "$platform" -d "$work/classes" \
    "$src"/java/*.java "$work/org/skyward/m2392/hyperos/R.java"
jar cf "$work/classes.jar" -C "$work/classes" .
"$tools/d8" --lib "$platform" --min-api 34 --output "$work/dex" "$work/classes.jar"
python3 - "$work" <<'PYTHON'
from pathlib import Path
import sys
from zipfile import ZipFile

work = Path(sys.argv[1])
with ZipFile(work / "unsigned.apk", "a") as apk:
    apk.write(work / "dex/classes.dex", "classes.dex")
PYTHON
"$tools/zipalign" -f 4 "$work/unsigned.apk" "$work/aligned.apk"

key=${HYPEROS_SWITCH_KEYSTORE:-$here/../out/hyperos-switch.jks}
alias=${HYPEROS_SWITCH_KEY_ALIAS:-m2392-hyperos-switch}
: "${HYPEROS_SWITCH_KEY_PASSWORD:=android}"
export HYPEROS_SWITCH_KEY_PASSWORD
if [[ -v HYPEROS_SWITCH_KEYSTORE ]]; then
    [[ -f "$key" ]] || { echo "HYPEROS_SWITCH_KEYSTORE does not exist" >&2; exit 1; }
else
    mkdir -p "$(dirname "$key")"
    (
        umask 077
        flock 9
        if [[ ! -f "$key" ]]; then
            keytool -genkeypair -keystore "$key" -storepass:env HYPEROS_SWITCH_KEY_PASSWORD \
                -keypass:env HYPEROS_SWITCH_KEY_PASSWORD -alias "$alias" -keyalg RSA \
                -dname CN=m2392-HyperOS-switch -validity 3650
        fi
    ) 9>"$key.lock"
fi
"$tools/apksigner" sign --v4-signing-enabled false --ks "$key" --ks-key-alias "$alias" \
    --ks-pass env:HYPEROS_SWITCH_KEY_PASSWORD --out "$work/signed.apk" "$work/aligned.apk"
"$tools/apksigner" verify "$work/signed.apk"
mv -T "$work/signed.apk" "$out"
