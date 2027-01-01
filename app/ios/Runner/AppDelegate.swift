import AVFAudio
import CallKit
import Flutter
import UIKit
import UserNotifications

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  private var native: Native?

  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    UNUserNotificationCenter.current().delegate = Taps.shared // now: later would miss the tap that starts the app
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    if let r = engineBridge.pluginRegistry.registrar(forPlugin: "HermesNative") {
      native = Native(r.messenger())
    }
  }

  // MARK: Apple's push service (docs/IOS-PUSH.md)

  override func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
    native?.pushToken(deviceToken)
    super.application(application, didRegisterForRemoteNotificationsWithDeviceToken: deviceToken)
  }

  /// Also in a build without push (APP_PUSH = NO): the app then tells what it can itself.
  override func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
    NSLog("no Apple push: \(error.localizedDescription)")
  }
}

/// A tap on a notification, the app's own or one that came through Apple: both carry the page. While the app is on the
/// screen iOS shows neither, because there is no `willPresent` here; the app then shows a card itself.
final class Taps: NSObject, UNUserNotificationCenterDelegate {
  static let shared = Taps()
  /// The page of the notification that started the app.
  var page: String?
  var tell: ((String?) -> Void)?

  func userNotificationCenter(
    _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
    withCompletionHandler completionHandler: @escaping () -> Void
  ) {
    page = response.notification.request.content.userInfo["page"] as? String
    tell?(page)
    completionHandler()
  }
}

/// The few things only iOS itself can do (lib/core/native.dart is the other side).
/// A call registered with CallKit also appears on the CarPlay screen, like any phone call. That needs no CarPlay
/// entitlement; an app icon on the CarPlay home screen would.
final class Native: NSObject, CXProviderDelegate {
  private let channel: FlutterMethodChannel
  private let provider: CXProvider
  private let calls = CXCallController()
  private var call: UUID?
  private var task = UIBackgroundTaskIdentifier.invalid
  private lazy var audio = AudioRoute { [weak self] route in self?.channel.invokeMethod("route", arguments: route) }

  init(_ messenger: FlutterBinaryMessenger) {
    channel = FlutterMethodChannel(name: "hermes_agent_manager/native", binaryMessenger: messenger)
    let c = CXProviderConfiguration()
    c.supportsVideo = false
    c.maximumCallGroups = 1
    c.maximumCallsPerCallGroup = 1
    c.supportedHandleTypes = [.generic]
    c.includesCallsInRecents = false
    provider = CXProvider(configuration: c)
    super.init()
    provider.setDelegate(self, queue: nil)
    Taps.shared.tell = { [weak self] in self?.channel.invokeMethod("open", arguments: $0) }
    channel.setMethodCallHandler { [weak self] c, result in
      self?.handle(c, result) ?? result(FlutterMethodNotImplemented)
    }
  }

  private func handle(_ c: FlutterMethodCall, _ result: @escaping FlutterResult) {
    let a = c.arguments as? [String: Any] ?? [:]
    let text = a["text"] as? String ?? ""
    switch c.method {
    case "notify":
      let n = UNMutableNotificationContent()
      n.title = a["title"] as? String ?? ""
      n.body = text
      n.sound = .default
      n.userInfo = ["page": a["page"] as? String ?? ""]
      if let d = (a["picture"] as? FlutterStandardTypedData)?.data {
        let f = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".png")
        if (try? d.write(to: f)) != nil, let x = try? UNNotificationAttachment(identifier: "", url: f) { n.attachments = [x] }
      }
      let tag = a["tag"] as? String ?? UUID().uuidString
      UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: tag, content: n, trigger: nil)) { e in
        DispatchQueue.main.async { result(e == nil) }
      }
    case "allow":
      UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
      result(nil)
    case "wait":
      // iOS gives an app about half a minute after it leaves the screen. Longer needs Apple's push service.
      UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
      endTask()
      task = UIApplication.shared.beginBackgroundTask { [weak self] in self?.endTask() }
      result(true)
    case "waitEnd":
      endTask()
      result(nil)
    case "call":
      let id = UUID()
      call = id
      let start = CXStartCallAction(call: id, handle: CXHandle(type: .generic, value: text))
      start.contactIdentifier = text
      calls.request(CXTransaction(action: start)) { [weak self] e in
        DispatchQueue.main.async {
          if e == nil { self?.provider.reportOutgoingCall(with: id, connectedAt: Date()) } else { self?.call = nil }
          result(e == nil)
        }
      }
    case "callEnd":
      if let id = call {
        call = nil
        calls.request(CXTransaction(action: CXEndCallAction(call: id))) { _ in }
      }
      result(nil)
    case "audio":
      audio.use(a["use"] as? String ?? "")
      result(nil)
    case "speaker":
      audio.setSpeaker(a["on"] as? Bool ?? true)
      result(nil)
    case "shared":
      result(Share.next())
    case "agents":
      Share.offer(a["list"] as? [[String: Any]] ?? [])
      result(nil)
    case "used":
      Share.used(a["id"] as? String ?? "")
      result(nil)
    case "opened":
      result(Taps.shared.page)
      Taps.shared.page = nil
    case "push":
      // The token comes back through the AppDelegate, each time and when it changes. Ending it needs no connection.
      if a["on"] as? Bool == true {
        UIApplication.shared.registerForRemoteNotifications()
      } else {
        UIApplication.shared.unregisterForRemoteNotifications()
      }
      result(nil)
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  func pushToken(_ token: Data) {
    channel.invokeMethod(
      "pushToken",
      arguments: [
        "token": token.map { String(format: "%02x", $0) }.joined(), "app": Bundle.main.bundleIdentifier ?? "",
        "sandbox": Native.sandbox,
      ])
  }

  /// Which of Apple's two services the token is for. That is decided when the app is signed, not by Debug or Release: a build
  /// signed for development has a profile inside that says so; one from TestFlight or the App Store has none.
  private static let sandbox: Bool = {
    guard let u = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision"), let d = try? Data(contentsOf: u),
      let s = String(data: d, encoding: .isoLatin1)
    else { return false }
    return s.range(of: "<key>aps-environment</key>\\s*<string>development</string>", options: .regularExpression) != nil
  }()

  private func endTask() {
    guard task != .invalid else { return }
    UIApplication.shared.endBackgroundTask(task)
    task = .invalid
  }

  // MARK: the car's and the phone's own buttons

  func providerDidReset(_ provider: CXProvider) {
    if call != nil { channel.invokeMethod("hangUp", arguments: nil) }
    call = nil
  }

  /// CallKit has just switched the sound on, on the earpiece.
  func provider(_ provider: CXProvider, didActivate audioSession: AVAudioSession) { audio.apply() }

  func provider(_ provider: CXProvider, perform action: CXStartCallAction) { action.fulfill() }

  func provider(_ provider: CXProvider, perform action: CXEndCallAction) {
    if call != nil { channel.invokeMethod("hangUp", arguments: nil) }
    call = nil
    action.fulfill()
  }

  func provider(_ provider: CXProvider, perform action: CXSetMutedCallAction) {
    channel.invokeMethod("mute", arguments: action.isMuted)
    action.fulfill()
  }
}
