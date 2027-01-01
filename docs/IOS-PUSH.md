# iPhone: push and CarPlay

Both need a paid Apple developer account, and the app built with it.

## Notifications

Without push the iPhone app is told about news only while it is open and for about half a minute after
([Install, Notifications](INSTALL.md#notifications-native-app)). With a key for Apple's push service (APNs) your server also reaches a
closed app.

**Whoever builds the app**, once:

- Turn on Push Notifications for the app's identifier and make a new provisioning profile.
- Make a key under Certificates, Identifiers & Profiles > Keys: Apple Push Notifications service, environment Production, restriction
  Topic Specific, only this app's identifier. Such a key cannot reach your other apps. Apple lets you download it once.
- Put it in a file, and give that file to the owner of each server in a private way:

  ```json
  {"key_id": "ABCDE12345", "team_id": "TEAM123456", "app": "com.example.app", "key": "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----"}
  ```

**On each server**: `./ham apple-push FILE`, then delete the file. Open the app once on each iPhone. `./ham apple-push off` removes the key.

How it works:

- The app sends its device token to the server it is signed in to, after sign-in and when it changes. Signing out ends it, on the phone also without a connection. News from
  added servers comes through that server, so only that one needs the key.
- The server sends for the same events it tells the app, and forgets devices Apple reports as gone.
- Apple delivers the title and a short preview and could read them. Known secrets are masked before.
- The key is in `data/secrets/` (mode 600). Never in the repository or in the app. Who has it can only send notifications to this app, and
  only to devices whose token they know.
- A build signed for development (Xcode or `flutter run` on your own phone) uses Apple's test service. It needs a key for the environment
  Sandbox and `"sandbox": true` in the file. A server has one key, so it reaches one of the two kinds of build.

## CarPlay

CarPlay needs an entitlement that Apple has to approve first: see [In the car](CAR.md).
