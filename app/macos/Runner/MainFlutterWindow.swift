import Cocoa
import FlutterMacOS
import UserNotifications

class MainFlutterWindow: NSWindow {
  private var native: Native?

  override func awakeFromNib() {
    let flutterViewController = FlutterViewController()
    let windowFrame = self.frame
    self.contentViewController = flutterViewController
    self.setFrame(windowFrame, display: true)

    RegisterGeneratedPlugins(registry: flutterViewController)
    native = Native(flutterViewController.engine.binaryMessenger)

    super.awakeFromNib()
  }
}

/// Notifications (lib/core/native.dart is the other side).
final class Native: NSObject, UNUserNotificationCenterDelegate {
  private let channel: FlutterMethodChannel
  private var page: String?

  init(_ messenger: FlutterBinaryMessenger) {
    channel = FlutterMethodChannel(name: "hermes_agent_manager/native", binaryMessenger: messenger)
    super.init()
    UNUserNotificationCenter.current().delegate = self
    channel.setMethodCallHandler { [weak self] c, result in
      self?.handle(c, result) ?? result(FlutterMethodNotImplemented)
    }
  }

  private func handle(_ c: FlutterMethodCall, _ result: @escaping FlutterResult) {
    let a = c.arguments as? [String: Any] ?? [:]
    switch c.method {
    case "allow":
      UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
      result(nil)
    case "notify":
      let n = UNMutableNotificationContent()
      n.title = a["title"] as? String ?? ""
      n.body = a["text"] as? String ?? ""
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
    case "opened":
      result(page)
      page = nil
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  /// A tap on a notification.
  func userNotificationCenter(
    _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
    withCompletionHandler completionHandler: @escaping () -> Void
  ) {
    let p = response.notification.request.content.userInfo["page"] as? String
    page = p
    NSApp.activate(ignoringOtherApps: true)
    channel.invokeMethod("open", arguments: p)
    completionHandler()
  }
}
