#!/usr/bin/env bash
# Requires Android SDK 35, Java, ECJ or javac, Python 3 and zip.
set -euo pipefail
cd "$(dirname "$0")"
sdk="${ANDROID_HOME:?set ANDROID_HOME first}"
bt="$sdk/build-tools/35.0.0"
lib="$sdk/platforms/android-35/android.jar"
target=pomera-android-0.7.87-mobile.2
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
python3 pack.py
mkdir -p "$work"/{gen,classes,dex}
"$bt/aapt2" compile --dir android/res -o "$work/res.zip"
"$bt/aapt2" link -o "$work/res.apk" -I "$lib" --manifest android/AndroidManifest.xml --java "$work/gen" -A build/assets "$work/res.zip"
if [[ -n "${ECJ_JAR:-}" ]]; then
  compiler=(java -jar "$ECJ_JAR" -1.8)
else
  compiler=(javac -source 8 -target 8)
fi
mapfile -t sources < <(find android/src "$work/gen" -name '*.java' | sort)
"${compiler[@]}" -encoding UTF-8 -proc:none -bootclasspath "$lib:$bt/core-lambda-stubs.jar" -d "$work/classes" "${sources[@]}"
mapfile -t classes < <(find "$work/classes" -name '*.class' | sort)
"$bt/d8" --lib "$lib" --min-api 26 --output "$work/dex" "${classes[@]}"
(cd "$work/dex" && zip -q -X ../res.apk classes.dex)
"$bt/zipalign" -f 4 "$work/res.apk" "$work/aligned.apk"
"$bt/apksigner" sign --ks "${POMERA_STORE:?set POMERA_STORE}" --ks-pass env:POMERA_PASS --out "build/$target.apk" "$work/aligned.apk"
"$bt/apksigner" verify --verbose --print-certs "build/$target.apk"
"$bt/zipalign" -c 4 "build/$target.apk"
"$bt/aapt2" dump badging "build/$target.apk" | head -16
