#!/usr/bin/env bash
# Cerys for Android.  ./build.sh: build the app.  ./build.sh install: build it and put it on the phone on the USB cable.
# ./build.sh test-app: the test build that scripts/test_android.py uses in the emulator.
set -euo pipefail
cd "$(dirname "$0")"
export JAVA_HOME="${CERYS_JAVA_HOME:-/usr/lib/jvm/java-17-openjdk}" ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}"
# The wrapper JAR is checked before it is run; its distribution is pinned in gradle-wrapper.properties.
( cd gradle/wrapper && sha256sum --check --status gradle-wrapper.jar.sha256 ) || { echo "gradle-wrapper.jar doesn't match its checksum" >&2; exit 1; }
apk=app/build/outputs/apk/release/app-release.apk
case "${1:-build}" in
  build) ./gradlew -q :app:assembleRelease && echo "$PWD/$apk" ;;
  install) ./gradlew -q :app:assembleRelease && "$ANDROID_HOME/platform-tools/adb" -d install -r "$apk" ;;
  test-app) ./gradlew -q :app:assembleDebug && echo "$PWD/app/build/outputs/apk/debug/app-debug.apk" ;;
  *) echo "usage: ./build.sh [build|install|test-app]" >&2; exit 2 ;;
esac
