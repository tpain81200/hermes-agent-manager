# Hermes Agent Manager App

A native app for a [Hermes Agent Manager](../README.md) server: one Flutter codebase for Android, iOS, Linux, macOS and
Windows. It talks to the server through the client API in [`docs/API.md`](../docs/API.md). You enter the address of your
server and your password; the app swaps the password for a token and keeps only the token, in the secure storage of the
device. Nothing else is sent anywhere.

It has the same pages, layout and words as the web app, on a phone and on a computer. How to reach your server, also behind a login page
that asks for a code: [`docs/CONNECT.md`](../docs/CONNECT.md). Calls in the car: [`docs/CAR.md`](../docs/CAR.md).

## Try it without Hermes

```sh
dart run tool/fake_server.dart      # address http://127.0.0.1:9199, password demo-password
flutter run -d linux                # or any other device
```

`tests/demo_server.py` in the main folder is the real server on invented data, with every page filled. `tool/screenshots.dart` takes
pictures of the app on it.

## Build

Flutter 3.50 or newer.

| For | On | Command | Result |
|---|---|---|---|
| Android | any computer with the Android SDK | `flutter build apk --release` | `build/app/outputs/flutter-apk/app-release.apk` |
| Linux | Linux | `flutter build linux --release` | `build/linux/x64/release/bundle/` |
| macOS | a Mac with Xcode | `flutter build macos --release` | `build/macos/Build/Products/Release/` |
| iOS | a Mac with Xcode | `flutter build ipa` (needs an Apple signing team) or `flutter build ios --no-codesign` | `build/ios/` |
| Windows | Windows with Visual Studio (C++ desktop) | `flutter build windows --release` | `build\windows\x64\runner\Release\` |

Linux needs the packages listed in `tool/linux/Dockerfile` to build, and `pulseaudio-utils` (`parecord`, `pactl`) to use
the microphone. Without a system key ring (`libsecret`) you sign in again at every start.

For a store, sign the Android app with your own key: put `storeFile`, `storePassword`, `keyAlias` and `keyPassword` into
`android/key.properties`. Without it the app is signed with the debug key, which is fine for installing by hand.

`ci/app.yml` is a GitHub Actions workflow that checks the code and builds all five. Copy it to `.github/workflows/` of
the repository to use it.

### Your own iPhone build

GitHub checks with every change that the iPhone app compiles (`.github/workflows/ios.yml`), without signing it. To install it you build it yourself:

1. Set your own `APP_BUNDLE_ID` in the build settings of the *project* Runner (three places in
   `ios/Runner.xcodeproj/project.pbxproj`). The ids of the app, the share extension and their app group follow from it. Do not
   change the bundle identifier of the single targets any more.
2. Choose your team for **both** targets, Runner and ShareExtension. Xcode then registers the app group `group.<APP_BUNDLE_ID>`.

3. With a free Apple account set `APP_PUSH = NO`, in the same three places. Such an account cannot sign push notifications; everything else
   works. With a paid account leave it at `YES`: [iPhone push](../docs/IOS-PUSH.md) says what else is needed.

The app group is how the share extension hands files to the app. If your account cannot sign it, delete
`CODE_SIGN_ENTITLEMENTS` from both targets: everything else works, and the entry in the share sheet says why it does not.

## Good to know

- **Sharing from other apps** (Android, iOS): text, links, pictures and files (up to 10) land in the composer of the agent you choose. You
  send it yourself. On Android your agents are in the share sheet directly. On iOS the system suggests an agent after
  you have written to it in the app, and decides itself when; otherwise share to the app and choose the agent there.
- **Loudspeaker** (Android, iOS): a Live call uses it unless headphones, Bluetooth or a car is connected. The button in the call
  switches it. Voice notes always play aloud, or on what is connected.
- Interrupting by voice needs echo cancellation. The app asks for it on Android, iOS and macOS. Linux and Windows do not
  have it here, so there it is off by default and a tap on the circle interrupts. With headphones you can turn it on.
- The screen stays on during a call. In the background a call only goes on with the setting *show it in the car* (Android, iOS).
- After hanging up, Android keeps a small notification until the agent is done, then tells you. iOS allows about half a minute after leaving
  the app; anything later is shown when you open it again, or comes through Apple when your server has a [push key](../docs/IOS-PUSH.md). Linux uses `notify-send`; Windows shows it inside the app only.
  Otherwise no push service and no account are involved. Notifications about new messages and their limits: [`docs/INSTALL.md`](../docs/INSTALL.md).
- Some browsers record voice notes as WebM, which this app cannot play. The words are shown.

## Code

| Path | What |
|---|---|
| `lib/core/` | API client, live socket, storage, state, one conversation |
| `lib/live/` | voice activity detection, sentence cutting, speaker, the call, microphone and sound |
| `lib/ui/` | pages |
| `test/` | tests; `test/support/fake_server.dart` is a small server with the same API |
