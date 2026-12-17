#!/usr/bin/env bash
# Run once inside this folder. Adds android/windows/linux runners if missing and
# the Android permissions (internet + microphone). Does NOT touch lib/ code.
set -e
flutter create --platforms=android,windows,linux --project-name net_ai_app .
M=android/app/src/main/AndroidManifest.xml
if [ -f "$M" ]; then
  grep -q "RECORD_AUDIO" "$M" || sed -i 's|<application|<uses-permission android:name="android.permission.RECORD_AUDIO"/>\n    <application|' "$M"
  grep -q "android.permission.INTERNET" "$M" || sed -i 's|<application|<uses-permission android:name="android.permission.INTERNET"/>\n    <application|' "$M"
fi
flutter pub get
echo "Done. Run:  flutter run -d linux | -d windows | -d <android-device>"
