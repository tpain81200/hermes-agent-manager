# iPhone: what a paid developer account would add

A note for whoever builds the iPhone app with a paid Apple developer account. None of this is built.

## Notifications

Today the iPhone app is told about new messages only while it is open and for about half a minute after
([Install, Notifications](INSTALL.md#notifications-native-app)). Alerts for a closed app need Apple Push Notifications (APNs):

- An APNs key, made in the developer account.
- The Push Notifications capability for the app's identifier and in the build.
- The app registers for notifications and sends its device token to each server it is signed in to, after sign-in and whenever it
  changes. Signing out removes it.
- The server keeps the tokens and sends through APNs for the same events it tells today, and drops tokens Apple reports as gone.
- The APNs key stays on the server (mode 600, like other secrets). Never in the repository or in the app.

## CarPlay

CarPlay needs an entitlement that Apple has to approve first: see [In the car](CAR.md).
