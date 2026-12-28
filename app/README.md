# Hermes Agent Manager App

A native app for a [Hermes Agent Manager](../README.md) server: one Flutter codebase for Android, iOS, Linux, macOS and
Windows. It talks to the server through the client API in [`docs/API.md`](../docs/API.md). You enter the address of your
server and your password; the app swaps the password for a token and keeps only the token, in the secure storage of the
device. Nothing else is sent anywhere.

- **Agents**: every agent, what it is doing, and a **Live** button.
- **Live**: a hands-free call. Talk, listen, interrupt, mute, end. It runs in the agent's real conversation.
- **Chats**: history, streaming answers, tools, queue and "send now", pictures and documents, voice notes.
- **Approvals, questions and private requests** are answered by a tap only, never by voice.
- **Settings**: Fish Audio key and voices, local voice, speech-to-text model, agent names, devices, password.

Scheduled jobs, skills, memory, logs and Claude Code sessions are in the web app only.

## Try it without Hermes

```sh
dart run tool/fake_server.dart      # address http://127.0.0.1:9199, password demo-password
flutter run -d linux                # or any other device
```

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

## Good to know

- Interrupting by voice needs echo cancellation. The app asks for it on Android, iOS and macOS. Linux and Windows do not
  have it here, so there it is off by default and a tap on the circle interrupts. With headphones you can turn it on.
- A call lasts while the app is on the screen. The screen stays on during a call.
- Some browsers record voice notes as WebM, which this app cannot play. The words are shown.

## Code

| Path | What |
|---|---|
| `lib/core/` | API client, live socket, storage, state, one conversation |
| `lib/live/` | voice activity detection, sentence cutting, speaker, the call, microphone and sound |
| `lib/ui/` | pages |
| `test/` | tests; `test/support/fake_server.dart` is a small server with the same API |
