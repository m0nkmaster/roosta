// Only the Talk Test speaks. The main queue serialises audio frames and synthesizer callbacks.
@preconcurrency import AVFoundation

@MainActor
final class ReplyVoice: NSObject, @preconcurrency AVSpeechSynthesizerDelegate {
    private let synth = AVSpeechSynthesizer()
    private let voice = AVSpeechSynthesisVoice(identifier: "com.apple.voice.compact.en-GB.Daniel")
    private var current: AVSpeechUtterance?
    private var revokedAt: Int?
    private var requested = 0
    private var finished = false
    private(set) var started = false
    private(set) var verifiedInterruption = false
    var active: Bool { current != nil }

    func speak(_ text: String, muted: Bool, at ms: Int) {
        guard let voice, !active, revokedAt == nil else { exit(2) }
        let utterance = AVSpeechUtterance(string: text)
        utterance.voice = voice
        utterance.volume = muted ? 0 : 1
        current = utterance
        requested = ms
        started = false
        finished = false
        synth.delegate = self
        synth.speak(utterance)
    }

    func interrupt(at ms: Int) {
        guard active else { return }
        current = nil
        if started && !finished && synth.isSpeaking { revokedAt = ms }
        if !finished && !synth.stopSpeaking(at: .immediate) { exit(2) }
        print("speech revoked \(ms) ms")
    }

    // Only release history on a fresh controller/frame check, never directly from a callback.
    func completed(at ms: Int) -> Bool {
        // macOS can omit didCancel. Check the synthesizer itself before accepting another reply.
        if let revokedAt {
            guard ms - revokedAt < 250 else { exit(2) }
            if !synth.isSpeaking {
                self.revokedAt = nil
                verifiedInterruption = true
                print("synthesizer idle \(ms) ms")
            }
        }
        guard active else { return false }
        guard ms - requested < 30000 else { exit(2) }
        guard finished else { return false }
        current = nil
        print("speech finished \(ms) ms")
        return true
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didStart utterance: AVSpeechUtterance) {
        if utterance === current { started = true }
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        if utterance === current && started { finished = true }
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        if utterance === current { exit(2) }
    }
}
