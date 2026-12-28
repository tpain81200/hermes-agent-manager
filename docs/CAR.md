# Live calls in the car

Checked in December 2026.

| | What you should get | What it needs |
|---|---|---|
| Android Auto | The call on the car's own call screen: name, mute, hang up | The setting *Live call: show it in the car* |
| CarPlay | The same, through iOS CallKit | The same setting, and an iOS app you build yourself |
| An app icon in the car that starts a call | Not built, see below | |

**State: prepared, not tried in a car.** The Android part compiles and is in the app. The iOS part is written but has never been compiled,
because that needs a Mac. Neither has run in a real car or on a phone, so the setting is off by default. Start the call on the phone before
you drive.

How it works: Android and iOS let any app register a call with the phone (Core-Telecom on Android 8 and newer, CallKit on iOS). The car
shows registered calls by itself.

## Why there is no icon in the car

- **Android Auto**: for now Google accepts calling apps with their own car screen only on Google Play's internal and closed test tracks
  ([source](https://developer.android.com/training/cars/communication/calling)). An app installed by hand is not enough.
- **CarPlay**: Apple has to grant an entitlement (`com.apple.developer.carplay-voice-based-conversation`, iOS 26.4 and newer). That takes a
  paid developer account, a request to Apple and a matching provisioning profile. Without it the code would do nothing, so it is not here.
