import ImageIO
import Intents
import UIKit
import UniformTypeIdentifiers

/// The entry in the share sheet. It puts what was shared into the folder it has in common with the app and opens the app,
/// which shows it in the composer. Nothing is sent from here.
final class ShareViewController: UIViewController {
  private let label = UILabel()
  private let done = UIButton(type: .system)
  private let mostFiles = 10
  private let mostBytes = 25 * 1024 * 1024

  override func viewDidLoad() {
    super.viewDidLoad()
    view.backgroundColor = .systemBackground
    label.text = "Adding to Hermes Agent Manager…"
    label.numberOfLines = 0
    label.textAlignment = .center
    label.font = .preferredFont(forTextStyle: .body)
    done.setTitle("Done", for: .normal)
    done.isHidden = true
    done.addTarget(self, action: #selector(close), for: .touchUpInside)
    let all = UIStackView(arrangedSubviews: [label, done])
    all.axis = .vertical
    all.spacing = 20
    all.translatesAutoresizingMaskIntoConstraints = false
    view.addSubview(all)
    NSLayoutConstraint.activate([
      all.centerYAnchor.constraint(equalTo: view.centerYAnchor),
      all.leadingAnchor.constraint(equalTo: view.layoutMarginsGuide.leadingAnchor, constant: 16),
      all.trailingAnchor.constraint(equalTo: view.layoutMarginsGuide.trailingAnchor, constant: -16),
    ])
    Task { @MainActor in await take() }
  }

  @objc private func close() { extensionContext?.completeRequest(returningItems: nil) }

  private func say(_ text: String) {
    label.text = text
    done.isHidden = false
  }

  @MainActor
  private func take() async {
    let info = Bundle.main.infoDictionary ?? [:]
    guard let group = info["HAMAppGroup"] as? String,
      let box = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)
    else { return say("Sharing does not work in this build: the app was signed without its app group.") }
    let dir = box.appendingPathComponent("shared").appendingPathComponent(UUID().uuidString)

    let items = extensionContext?.inputItems.compactMap { $0 as? NSExtensionItem } ?? []
    let providers = items.flatMap { $0.attachments ?? [] }
    var texts: [String] = [], files: [String] = [], lost = 0
    do {
      try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
      for p in providers {
        if let t = await text(p) {
          if !texts.contains(t) { texts.append(t) }
        } else if files.count < mostFiles, let f = await file(p, dir.appendingPathComponent("\(files.count)")) {
          files.append("\(files.count)/\(f)")
        } else {
          lost += 1
        }
      }
      if texts.isEmpty, let t = items.compactMap({ $0.attributedContentText?.string }).first(where: { !$0.isEmpty }) { texts = [t] }
      var note: [String: Any] = ["text": texts.joined(separator: "\n"), "files": files, "lost": lost]
      if let agent = (extensionContext?.intent as? INSendMessageIntent)?.conversationIdentifier { note["agent"] = agent }
      try JSONSerialization.data(withJSONObject: note).write(to: dir.appendingPathComponent("item.json"), options: .atomic)
    } catch {
      try? FileManager.default.removeItem(at: dir)
      return say("This could not be saved: \(error.localizedDescription)")
    }
    openApp(info["HAMScheme"] as? String ?? "")
  }

  /// iOS has no official way for a share extension to open its app; this one works through the responder chain. When it does
  /// not, what was shared waits until the app is opened by hand.
  private func openApp(_ scheme: String) {
    let wait = "Ready. Open Hermes Agent Manager to choose the chat and send it."
    guard let url = URL(string: "\(scheme)://share") else { return say(wait) }
    var r: UIResponder? = self
    while let now = r {
      if let app = now as? UIApplication {
        app.open(url, options: [:]) { [weak self] ok in ok ? self?.close() : self?.say(wait) }
        return
      }
      r = now.next
    }
    say(wait)
  }

  /// Text or a web address. Nil for a file.
  private func text(_ p: NSItemProvider) async -> String? {
    if p.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) { return nil }
    for t in [UTType.url, UTType.plainText] where p.hasItemConformingToTypeIdentifier(t.identifier) {
      let item = try? await p.loadItem(forTypeIdentifier: t.identifier)
      if let u = item as? URL { return u.isFileURL ? nil : u.absoluteString }
      if let s = item as? String { return s }
      if let d = item as? Data, p.suggestedName == nil { return String(data: d, encoding: .utf8) }
    }
    return nil
  }

  /// Copies a file. Photos in Apple's own format become JPEG. -> its name
  private func file(_ p: NSItemProvider, _ to: URL) async -> String? {
    let image = p.hasItemConformingToTypeIdentifier(UTType.image.identifier)
    let type = image ? UTType.image.identifier : UTType.data.identifier
    let most = mostBytes
    return await withCheckedContinuation { c in
      _ = p.loadFileRepresentation(forTypeIdentifier: type) { url, _ in
        // The file is gone when this function returns.
        c.resume(returning: url.flatMap { Self.copy($0, to, image: image, most: most) })
      }
    }
  }

  private static func copy(_ from: URL, _ to: URL, image: Bool, most: Int) -> String? {
    do {
      try FileManager.default.createDirectory(at: to, withIntermediateDirectories: true)
      let known = ["png", "jpg", "jpeg", "gif", "webp"].contains(from.pathExtension.lowercased())
      if image && !known {
        let name = from.deletingPathExtension().lastPathComponent + ".jpg"
        let options: [CFString: Any] = [
          kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
          kCGImageSourceThumbnailMaxPixelSize: 4096,
        ]
        guard let s = CGImageSourceCreateWithURL(from as CFURL, nil),
          let i = CGImageSourceCreateThumbnailAtIndex(s, 0, options as CFDictionary),
          let d = CGImageDestinationCreateWithURL(to.appendingPathComponent(name) as CFURL, UTType.jpeg.identifier as CFString, 1, nil)
        else { return nil }
        CGImageDestinationAddImage(d, i, [kCGImageDestinationLossyCompressionQuality: 0.9] as CFDictionary)
        return CGImageDestinationFinalize(d) ? name : nil
      }
      let size = try from.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
      guard size <= most else { return nil }
      try FileManager.default.copyItem(at: from, to: to.appendingPathComponent(from.lastPathComponent))
      return from.lastPathComponent
    } catch { return nil }
  }
}
