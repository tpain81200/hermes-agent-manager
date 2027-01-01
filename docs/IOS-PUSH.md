# iPhone: push and CarPlay

Both need a paid Apple developer account, and the app built with it.

## Notifications

Without push the iPhone app is told about news only while it is open and for about half a minute after
([Install, Notifications](INSTALL.md#notifications-native-app)). With a key for Apple's push service (APNs) your server also reaches a
closed app.

**On each server** (takes a minute):

1. Get the key file from whoever built your iPhone app.
2. In the web app or the app: Settings, Server, **iPhone notifications**, "Choose the key file", then "Save".
3. Open the app once on each iPhone, signed in to this server. Then delete the file.

Nothing has to be restarted. The same place shows for which app a key is installed, and has a Remove button. It never shows the key.
In a terminal: `./ham apple-push FILE`, and `./ham apple-push off` removes it.

**Whoever builds the app**, once:

- Set your own `APP_BUNDLE_ID` and your team ([Your own iPhone build](../app/README.md#your-own-iphone-build)), and leave `APP_PUSH = YES`.
- Turn on Push Notifications for the app's identifier and make a new provisioning profile. With automatic signing Xcode does both.
- Build for TestFlight or the App Store as usual (`flutter build ipa`). The entitlements file says `development`, as Xcode writes it itself;
  signing for TestFlight, the App Store or ad hoc makes it `production`. To check: unzip the .ipa, then
  `codesign -d --entitlements - Payload/Runner.app` has to show `aps-environment` with `production`.
- Make a key under Certificates, Identifiers & Profiles > Keys: Apple Push Notifications service, environment Production, restriction
  Topic Specific, only this app's identifier. Such a key cannot reach your other apps. Apple lets you download it once, as
  `AuthKey_ABCDE12345.p8`.
- Give it to the owner of each server in a private way. Either the .p8 file itself, with its key ID, your team ID and the app's bundle ID:
  Settings then asks for those three. Or one file that has them all, so that nobody has to type anything:

  ```json
  {"key_id": "ABCDE12345", "team_id": "TEAM123456", "app": "com.example.app", "key": "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----"}
  ```

**State: not tried on a real iPhone yet.** The server part, and the app's part outside iOS, have tests. The iOS part is checked to compile,
nothing more.

How it works:

- The app sends its device token to the server it is signed in to, after sign-in and when it changes. Signing out ends it, on the phone also without a connection. News from
  added servers comes through that server, so only that one needs the key.
- iOS asks for permission when Notifications is on in the app's settings. The choices there, *Notifications* and *Tell me when it is done*,
  also decide what comes through Apple.
- While the app is open it shows a card itself and iOS shows nothing. In the background, only the notification from Apple comes. Without a key,
  the app tells what it can itself, as before. A tap opens the conversation.
- The server sends for the same events it tells the app, and forgets devices Apple reports as gone.
- Apple delivers the title and a short preview and could read them. Known secrets are masked before.
- The key is in `data/secrets/` (mode 600). Never in the repository or in the app. Who has it can only send notifications to this app, and
  only to devices whose token they know.
- No background mode is needed for this: these are notifications to be seen, not silent ones.
- With a free Apple account set `APP_PUSH = NO`: the app then builds and signs without push.
- A build signed for development (Xcode or `flutter run` on your own phone) is recognised by the app itself. It uses Apple's test service. It needs a key for the environment
  Sandbox and `"sandbox": true` in the file. A server has one key, so it reaches one of the two kinds of build.

## CarPlay

CarPlay needs an entitlement that Apple has to approve first: see [In the car](CAR.md).
