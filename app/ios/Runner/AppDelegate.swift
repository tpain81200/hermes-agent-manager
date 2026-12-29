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
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    if let r = engineBridge.pluginRegistry.registrar(forPlugin: "HermesNative") {
      native = Native(r.messenger())
    }
  }
}

/// The few things only iOS itself can do (lib/core/native.dart is the other side).
/// A call registered with CallKit also appears on the CarPlay screen, like any phone call. That needs no CarPlay
/// entitlement; an app icon on the CarPlay home screen would.
final class Native: NSObject, CXProviderDelegate, UNUserNotificationCenterDelegate {
  private let channel: FlutterMethodChannel
  private let provider: CXProvider
  private let calls = CXCallController()
  private var call: UUID?
  private var page: String?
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
    UNUserNotificationCenter.current().delegate = self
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
      result(page)
      page = nil
    default:
      result(FlutterMethodNotImplemented)
    }
  }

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

  // MARK: a tap on a notification

  func userNotificationCenter(
    _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
    withCompletionHandler completionHandler: @escaping () -> Void
  ) {
    let p = response.notification.request.content.userInfo["page"] as? String
    page = p
    channel.invokeMethod("open", arguments: p)
    completionHandler()
  }
}
