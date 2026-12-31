#!/usr/bin/env bash
# Starts a virtual watch and runs the watch app's tests on it, then lets the app update itself. Needs
# $ANDROID_HOME and KVM. Usage: run-on-watch.sh <folder for results> <app> <its tests> <newer app>
set -euo pipefail
out=$1 app=$2 tests=$3 newer=$4
export PATH=$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/emulator:$ANDROID_HOME/platform-tools:$PATH
export ANDROID_AVD_HOME=${ANDROID_AVD_HOME:-$HOME/.android/avd}
mkdir -p "$out" "$ANDROID_AVD_HOME"

sdkmanager --list 2>/dev/null | grep -oE 'system-images;android-[^ ]*wear[^ ]*x86_64' | sort -uV | tee "$out/images.txt"
image=${IMAGE:-$(grep -E 'android-[0-9.]+;android-wear;' "$out/images.txt" | tail -1)}
echo "image: ${image:?no virtual watch in this SDK}"
sdkmanager --install emulator platform-tools "$image" >"$out/sdk.txt" 2>&1 < <(yes) || { cat "$out/sdk.txt"; exit 1; }
echo no | avdmanager create avd --force --name watch --device wearos_large_round --package "$image"

emulator -avd watch -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect >"$out/emulator.txt" 2>&1 &
trap 'adb logcat -d >"$out/logcat.txt" || true; adb emu kill || true' EXIT
timeout 300 adb wait-for-device
timeout 420 bash -c 'until [ "$(adb shell getprop sys.boot_completed | tr -d "\r")" = 1 ]; do sleep 3; done'
# The connection can drop for a moment right after the start.
timeout 120 bash -c 'n=0; while [ $n -lt 5 ]; do if adb shell true 2>/dev/null; then n=$((n + 1)); else n=0; fi; sleep 2; done'
adb shell getprop ro.build.fingerprint
adb shell dumpsys package com.google.android.gms | grep -m1 versionName || true
adb shell svc power stayon true
adb install -r "$app"
adb install -r "$tests"
adb logcat -c
adb shell input keyevent KEYCODE_WAKEUP
# A new watch covers every app with "Starting..." for a while after it says that it has started.
clear=0
for _ in $(seq 60); do
    adb shell uiautomator dump /data/local/tmp/w.xml >/dev/null 2>&1 || true
    if adb shell cat /data/local/tmp/w.xml 2>/dev/null | grep -q '<node' && ! adb shell cat /data/local/tmp/w.xml | grep -q 'Starting'; then
        clear=$((clear + 1)); [ $clear -lt 3 ] || break
    else clear=0; fi
    sleep 3
done
echo "the watch is ready: $clear of 3 looks"

failed=0
run() { timeout 600 adb shell am instrument -w -e class "$1" app.tunelink.test/androidx.test.runner.AndroidJUnitRunner; }
run tunelink.watch.android.WatchAppTest | tee "$out/watch.txt"
grep -q "^OK (" "$out/watch.txt" || failed=1
adb pull /sdcard/Android/data/app.tunelink/files/pictures "$out/" 2>/dev/null || true

echo "=== where the watch asks about installing apps:"
adb shell cmd package resolve-activity --brief -a android.settings.MANAGE_UNKNOWN_APP_SOURCES -d package:app.tunelink || true
adb shell appops set app.tunelink REQUEST_INSTALL_PACKAGES allow
version() { adb shell dumpsys package app.tunelink | grep -m1 -oE 'versionCode=[0-9]+'; }
before=$(version)
adb shell mkdir -p /sdcard/Android/data/app.tunelink/files
adb push "$newer" /sdcard/Android/data/app.tunelink/files/newer.apk >/dev/null
run tunelink.watch.android.UpdateItself | tee "$out/update.txt" &
for _ in $(seq 30); do sleep 2; [ "$(version)" = "$before" ] || break; done
adb shell screencap -p /data/local/tmp/s.png && adb pull /data/local/tmp/s.png "$out/update.png" >/dev/null || true
echo "=== update: $before, then $(version)"
[ "$(version)" != "$before" ] || failed=1

# What was just installed is the small app, as people get it. It finds the newest release on GitHub, and gets it
# as far as Android's own check, which refuses it: only the real key may update the real app.
python3 "$(dirname "$0")/small-app.py" "$out" || failed=1
exit $failed
