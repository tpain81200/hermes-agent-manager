import AVFoundation

/// Where the sound goes. The microphone (record) and the player (soloud) leave the audio session to the app.
/// A Live call starts on the loudspeaker; headphones, Bluetooth or a car that is connected comes first. The button in the
/// call switches the loudspeaker on and off.
final class AudioRoute {
  private let tell: (String) -> Void
  private let session = AVAudioSession.sharedInstance()
  private var inCall = false
  /// The loudspeaker is wanted; `forced` also when headphones are connected.
  private var speaker = true
  private var forced = false

  init(_ tell: @escaping (String) -> Void) {
    self.tell = tell
    let n = NotificationCenter.default
    n.addObserver(self, selector: #selector(changed(_:)), name: AVAudioSession.routeChangeNotification, object: nil)
    n.addObserver(self, selector: #selector(interrupted(_:)), name: AVAudioSession.interruptionNotification, object: nil)
  }

  func use(_ what: String) {
    switch what {
    case "call":
      if !inCall {
        inCall = true
        speaker = true
        forced = false
      }
      apply()
    case "record":
      set(.playAndRecord, .default, [.defaultToSpeaker, .allowBluetooth])
      activate()
    case "play":
      guard !inCall else { return }
      set(.playback, .default, [])
      activate()
    case "end":
      // Back to plain playback: that never uses the earpiece. The session stays active, a player may still need it.
      inCall = false
      try? session.overrideOutputAudioPort(.none)
      set(.playback, .default, [])
    default: break
    }
  }

  func setSpeaker(_ on: Bool) {
    speaker = on
    forced = on
    apply()
  }

  /// Also after CallKit switched the session on, which puts a call on the earpiece.
  func apply() {
    guard inCall else { return }
    var options: AVAudioSession.CategoryOptions = [.allowBluetooth, .allowBluetoothA2DP]
    if speaker { options.insert(.defaultToSpeaker) }
    set(.playAndRecord, .voiceChat, options)
    activate()
    let loud = forced || (speaker && !external)
    do { try session.overrideOutputAudioPort(loud ? .speaker : .none) } catch { NSLog("audio route: \(error)") }
    report()
  }

  private var external: Bool {
    session.currentRoute.outputs.contains { $0.portType != .builtInReceiver && $0.portType != .builtInSpeaker }
  }

  private func set(_ c: AVAudioSession.Category, _ m: AVAudioSession.Mode, _ o: AVAudioSession.CategoryOptions) {
    if session.category == c && session.mode == m && session.categoryOptions == o { return }
    do { try session.setCategory(c, mode: m, options: o) } catch { NSLog("audio session: \(error)") }
  }

  private func activate() {
    do { try session.setActive(true) } catch { NSLog("audio session: \(error)") }
  }

  @objc private func changed(_ n: Notification) {
    let why = (n.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt).flatMap(AVAudioSession.RouteChangeReason.init)
    DispatchQueue.main.async { [weak self] in
      guard let self, self.inCall else { return }
      switch why {
      case .newDeviceAvailable:
        // What was just connected is meant to be used.
        self.forced = false
        self.speaker = true
        try? self.session.overrideOutputAudioPort(.none)
        self.report()
      case .oldDeviceUnavailable: self.apply()
      default: self.report()
      }
    }
  }

  @objc private func interrupted(_ n: Notification) {
    let type = (n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init)
    guard type == .ended else { return }
    DispatchQueue.main.async { [weak self] in self?.apply() }
  }

  private func report() {
    guard let out = session.currentRoute.outputs.first else { return }
    switch out.portType {
    case .builtInSpeaker: tell("speaker")
    case .builtInReceiver: tell("earpiece")
    case .carAudio: tell("car")
    case .bluetoothHFP, .bluetoothA2DP, .bluetoothLE: tell("bluetooth")
    case .headphones, .usbAudio, .lineOut: tell("headphones")
    default: tell("other")
    }
  }
}
