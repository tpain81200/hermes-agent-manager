import Flutter
import Intents
import UIKit

/// What the share extension (ios/ShareExtension) left for the app, and the agents as suggestions in the share sheet.
enum Share {
  /// Both sides see this folder. Nil when the app was signed without its app group.
  private static var box: URL? {
    guard let id = Bundle.main.object(forInfoDictionaryKey: "HAMAppGroup") as? String else { return nil }
    return FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: id)?.appendingPathComponent("shared")
  }

  /// The oldest thing that was shared and not picked up yet.
  static func next() -> [String: Any]? {
    let fm = FileManager.default
    guard let box, let all = try? fm.contentsOfDirectory(at: box, includingPropertiesForKeys: [.creationDateKey]) else { return nil }
    func made(_ u: URL) -> Date { (try? u.resourceValues(forKeys: [.creationDateKey]))?.creationDate ?? .distantPast }
    for dir in all.sorted(by: { made($0) < made($1) }) {
      let note = dir.appendingPathComponent("item.json") // written last
      guard let d = try? Data(contentsOf: note), let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
        if made(dir) < Date(timeIntervalSinceNow: -3600) { try? fm.removeItem(at: dir) }
        continue
      }
      try? fm.removeItem(at: note)
      let files = (j["files"] as? [String] ?? []).map { f -> [String: String] in
        let u = dir.appendingPathComponent(f)
        return ["path": u.path, "name": u.lastPathComponent]
      }
      if files.isEmpty { try? fm.removeItem(at: dir) }
      var out: [String: Any] = ["text": j["text"] as? String ?? "", "files": files, "lost": j["lost"] as? Int ?? 0]
      if let a = j["agent"] as? String { out["agent"] = a }
      return out
    }
    return nil
  }

  private static var agents: [String: [String: Any]] = [:]
  private static let known = "share.agents"

  static func offer(_ list: [[String: Any]]) {
    agents = [:]
    for a in list { if let id = a["id"] as? String { agents[id] = a } }
    let gone = Set(UserDefaults.standard.stringArray(forKey: known) ?? []).subtracting(agents.keys)
    for id in gone { INInteraction.delete(with: id) { _ in } }
    UserDefaults.standard.set(Array(agents.keys), forKey: known)
  }

  /// iOS suggests conversations something was sent to; it decides itself which ones and when.
  static func used(_ id: String) {
    guard let a = agents[id] else { return }
    let label = a["label"] as? String ?? id
    let intent = INSendMessageIntent(
      recipients: nil, outgoingMessageType: .outgoingMessageText, content: nil,
      speakableGroupName: INSpeakableString(spokenPhrase: label), conversationIdentifier: id, serviceName: nil, sender: nil,
      attachments: nil)
    if let png = face(label, (a["picture"] as? FlutterStandardTypedData)?.data, a["color"] as? Int ?? 0x555555) {
      intent.setImage(INImage(imageData: png), forParameterNamed: \.speakableGroupName)
    }
    let i = INInteraction(intent: intent, response: nil)
    i.direction = .outgoing
    i.groupIdentifier = id
    i.donate { e in if let e { NSLog("share suggestion: \(e)") } }
  }

  /// The agent's picture, or its first letter.
  private static func face(_ label: String, _ picture: Data?, _ color: Int) -> Data? {
    if let picture { return picture }
    let size = CGSize(width: 180, height: 180)
    return UIGraphicsImageRenderer(size: size).pngData { c in
      UIColor(
        red: CGFloat(color >> 16 & 255) / 255, green: CGFloat(color >> 8 & 255) / 255, blue: CGFloat(color & 255) / 255, alpha: 1
      ).setFill()
      c.fill(CGRect(origin: .zero, size: size))
      let s = NSAttributedString(
        string: String(label.prefix(1)).uppercased(),
        attributes: [.font: UIFont.boldSystemFont(ofSize: 90), .foregroundColor: UIColor.white])
      let b = s.size()
      s.draw(at: CGPoint(x: (size.width - b.width) / 2, y: (size.height - b.height) / 2))
    }
  }
}
