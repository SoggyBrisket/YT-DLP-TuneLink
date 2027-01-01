#!/usr/bin/env bash
# Starts a virtual Pixel fold and runs a test app on it, unfolded and folded. Needs $ANDROID_HOME and KVM.
# Usage: run-on-fold.sh <folder for results> <test package> <apk>...
# FIRST=<test class> runs that one on its own before the others, and not again with them.
set -euo pipefail
out=$1
tests=$2
shift 2
image=${IMAGE:-system-images;android-36;google_apis;x86_64}
tools=$ANDROID_HOME/cmdline-tools/latest/bin
export PATH=$tools:$ANDROID_HOME/emulator:$ANDROID_HOME/platform-tools:$PATH
export ANDROID_AVD_HOME=${ANDROID_AVD_HOME:-$HOME/.android/avd}
mkdir -p "$out" "$ANDROID_AVD_HOME"

sdkmanager --install emulator platform-tools "$image" >"$out/sdk.txt" 2>&1 < <(yes) || { cat "$out/sdk.txt"; exit 1; }
emulator -version | head -1
avdmanager list device -c | grep -i fold || true
device=
for d in pixel_10_pro_fold pixel_9_pro_fold; do
    if avdmanager list device -c | grep -qx "$d"; then device=$d; break; fi
done
echo "device: ${device:?no Pixel fold in this SDK}"
echo no | avdmanager create avd --force --name fold --device "$device" --package "$image"
if [ "$device" = pixel_9_pro_fold ]; then
    # Google's tools don't know the Pixel 10 Pro Fold yet. Its outer screen is 1080x2364; the inner one is the same.
    sed -i 's/^hw.displayRegion.0.1.height=2424$/hw.displayRegion.0.1.height=2364/' "$ANDROID_AVD_HOME/fold.avd/config.ini"
fi
grep -E "hw.lcd|hw.sensor|displayRegion|posture|hinge" "$ANDROID_AVD_HOME/fold.avd/config.ini" || true

emulator -avd fold -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect >"$out/emulator.txt" 2>&1 &
trap 'adb logcat -d >"$out/logcat.txt" || true; adb emu kill || true' EXIT
timeout 300 adb wait-for-device
timeout 420 bash -c 'until [ "$(adb shell getprop sys.boot_completed | tr -d "\r")" = 1 ]; do sleep 3; done'
adb shell getprop ro.build.fingerprint
adb shell cmd device_state print-states || true
adb emu posture || true
for apk in "$@"; do adb install -r -t -g "$apk"; done
adb logcat -c
adb shell settings put secure immersive_mode_confirmations confirmed
adb shell svc power stayon true
adb shell settings put global hide_error_dialogs 1 # of other apps, when the virtual phone is slow
# As with "Continue using apps on fold: Always". The usual setting locks the phone when it is folded.
adb shell settings put system fold_lock_behavior_setting stay_awake_on_fold_key
adb shell locksettings set-disabled true || true

failed=0
skip=()
if [ -n "${FIRST:-}" ]; then
    timeout 300 adb shell am instrument -w -e class "$FIRST" "$tests/androidx.test.runner.AndroidJUnitRunner" | tee "$out/first.txt"
    grep -q "^OK (" "$out/first.txt" || failed=1
    skip=(-e notClass "$FIRST")
fi
for posture in unfold fold; do
    adb emu "$posture"
    sleep 5
    adb shell input keyevent KEYCODE_WAKEUP
    adb shell wm dismiss-keyguard
    sleep 1
    # What lies over the apps, if anything: a dialog of Android's own would hide them from the tests.
    adb shell dumpsys window windows >"$out/$posture-windows.txt" || true
    grep -E "mCurrentFocus|mFocusedApp" "$out/$posture-windows.txt" || true
    awk '/^ *Window #/ {w=$0} /DIM_BEHIND|dimAmount/ {print "dims:", w}' "$out/$posture-windows.txt" | sort -u || true
    echo "awake: $(adb shell dumpsys power | grep -m1 mWakefulness=)"
    echo "=== $posture: $(adb shell cmd device_state state | tr '\n' ' ') $(adb shell wm size | tr '\n' ' ')"
    adb shell screencap -p /data/local/tmp/screen.png >/dev/null && adb pull /data/local/tmp/screen.png "$out/$posture.png" >/dev/null || true
    timeout 900 adb shell am instrument -w ${skip[@]+"${skip[@]}"} "$tests/androidx.test.runner.AndroidJUnitRunner" | tee "$out/$posture.txt"
    grep -q "^OK (" "$out/$posture.txt" || failed=1
done
app=${tests%.test}
# Another build that only has to start, without tests: START="<apk> <package>".
if [ -n "${START:-}" ]; then
    read -r apk package <<<"$START"
    adb install -r -g "$apk"
    for posture in unfold fold; do
        adb emu "$posture"
        sleep 3
        adb shell input keyevent KEYCODE_WAKEUP
        adb shell wm dismiss-keyguard
        sleep 2
        adb shell monkey -p "$package" -c android.intent.category.LAUNCHER 1 >/dev/null
        sleep 25
        pid=$(adb shell pidof "$package" || true)
        echo "=== started $package, $posture: ${pid:-NOT RUNNING}; in front: $(adb shell dumpsys activity activities | grep -m1 -E "topResumedActivity=" || true)"
        [ -n "$pid" ] || failed=1
        adb shell screencap -p /data/local/tmp/screen.png >/dev/null && adb pull /data/local/tmp/screen.png "$out/start-$posture.png" >/dev/null || true
    done
fi
adb pull "/sdcard/Android/data/$app/files/pictures" "$out/" 2>/dev/null || true
exit $failed
