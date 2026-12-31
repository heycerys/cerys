# Cerys for Android

Her own pages, the ones the iPhone opens, in an app of their own. `web/` stays the only place her pages are made: a change there shows on both
phones, and the app is only rebuilt for changes in this folder or to her icon.

- `MainActivity.kt`: the window. Opens her address and nothing else, asks for permissions on first use, photos, Save, the back button.
- `VoiceService.kt`: the notification that lets voice chat go on with the screen locked or another app in front. It never says what is said.
- `Widgets.kt`: two widgets for the home screen, each on its own: her voice chat panel, and her core. `Drawing.kt` draws the thread and the core with
  the maths of `web/app.js` and `web/brain.js`; `Her.kt` holds what she is doing and her theme's colours. Change the panel in `web/` and change it here too.
- `DoorView.kt`: asks for her address, and says so when home can't be reached.
- `assets/native.js`: runs before her scripts, in this app only. Gives her pages what WebView lacks, and says Android where they say iPhone.

## Build and install

    ./build.sh              # build/outputs: app/build/outputs/apk/release/app-release.apk
    ./build.sh install      # and put it on the phone on the USB cable

On the phone, once: Settings > About phone > Software information > tap **Build number** seven times, then Settings > Developer options > **USB
debugging**. Newer Samsungs also block it under Settings > Security and privacy > **Auto Blocker**. Turn USB debugging off again afterwards.
Then: Tailscale on and logged in, open Cerys, enter the token, and set Settings > Apps > Cerys > Battery to **Unrestricted** (Samsung closes apps otherwise).

Needs JDK 17 and the Android SDK in `~/Android/Sdk` (platform 37.0, build-tools 36.0.0). `local.properties` (not in git) holds the SDK's place, her
address (`cerys.address`) and where the signing key's settings are (`cerys.signing`, in `~/.config/cerys-android/`, 0600). **Keep that key:** without it a
new version can't be installed over the old one. Libraries are pinned by checksum in `gradle/verification-metadata.xml`; after changing one, run
`./gradlew --write-verification-metadata sha256 :app:assembleRelease :app:assembleDebug` and read the difference.

## Test

`scripts/test_android.py` runs the test build (its own app id, http to localhost only) in an emulator against a throwaway brain:

    ./build.sh test-app
    ~/Android/Sdk/emulator/emulator -avd <name> -no-window -no-metrics -no-snapshot -port 5584 &
    .venv/bin/python scripts/test_android.py            # about 3 min; or one part: `pages`, `hands`, `home` (the widgets), at once on emulators of their own

Google's `sdkmanager` now runs its "Android CLI", which reports the commands used unless it gets `--no-metrics`. The emulator has the same switch.

## The widgets

Long-press the home screen > Widgets > Cerys. **Talk** (or a tap on the thread or the core) starts voice chat with the home screen still in front, if the
app is open behind it. If Android closed it, her window opens, starts her, and steps back by itself. They move only while voice chat is on and the screen is
lit, about twelve pictures a second, and use nothing at rest.

## Privacy

The widgets show her page's own labels ("Listening"), never anything that was said, and make no connection of their own. The colours of her theme are the only
thing kept for them. The microphone opens on a tap, never by itself, and Android shows its notification as always.

Https only, no backups to Google or Samsung, not debuggable, no picture among the recent apps, WebView's usage numbers and Safe Browsing look-ups off,
nothing from Google Play services. What stays on the phone: her address, and what her page keeps on the iPhone too (token, theme, settings). A photo
taken for her is a temporary file: the widget deletes it as soon as it has been read, and the page deletes it at the next pick or when the app closes. Location is approximate only.

## Next

1. Notifications straight from the computer over Tailscale, without Google's push (needs a door in `server/`).
2. Real alarms that ring with the computer off, and her as the phone's assistant button.
3. The wake word: heard on the phone itself, off by default.
