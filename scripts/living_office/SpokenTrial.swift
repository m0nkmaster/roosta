// Only the four fixed utterances in the bundled synthetic recording are accepted.
import Foundation

private enum Intent: String, CaseIterable {
    case march = "change month to march"
    case correction = "actually, call it april"
    case repeatMarch = "change it back to march"
    case stop = "stop"

    init?(transcript: String) {
        var text = transcript.lowercased()
        if text.last == "." { text.removeLast() }
        self.init(rawValue: text)
    }
}

// Updated on the audio producer, not the queue delivering final transcripts.
private final class AudioVeto: @unchecked Sendable {
    private let lock = NSLock()
    private var last: UInt64 = 0
    private var onsets = 0
    private var failed = false

    func frame(_ onset: Bool, _ stamp: UInt64) {
        lock.withLock {
            if last != 0 && (stamp <= last || stamp - last >= 250_000_000) { failed = true }
            last = stamp
            if onset { onsets += 1 }
        }
    }

    func count(fresh: Bool = true) -> Int? {
        lock.withLock {
            let now = clock_gettime_nsec_np(CLOCK_MONOTONIC)
            if fresh && (last == 0 || now < last || now - last >= 250_000_000) { failed = true }
            return failed ? nil : onsets
        }
    }
}

final class SpokenTrial: @unchecked Sendable {
    typealias Change = (_ before: String, _ after: String, _ allowed: () -> Bool) -> Bool
    private let audio = AudioVeto()
    private let started = DispatchTime.now().uptimeNanoseconds
    private let change: Change
    private let verify: (String) -> Bool
    private let finish: (Bool) -> Void
    private var remaining = Intent.allCases[...]
    private var vetoed = false
    private var ended = false

    init(change: @escaping Change, verify: @escaping (String) -> Bool, finish: @escaping (Bool) -> Void) {
        self.change = change
        self.verify = verify
        self.finish = finish
    }

    private func log(_ message: String) {
        let elapsed = (DispatchTime.now().uptimeNanoseconds - started) / 1_000_000
        print("\(elapsed) ms: \(message)")
    }

    // Except for the locked frame counter, all trial state lives on the main queue.
    func run(_ recording: URL) {
        guard #available(macOS 26, *) else { return finish(false) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 25) { self.finish(false) }
        Task.detached {
            do {
                try await transcribe(recording, frame: { [audio = self.audio] onset, stamp in
                    audio.frame(onset, stamp)
                }, finalText: { text in
                    DispatchQueue.main.async { self.receive(text) }
                })
                DispatchQueue.main.async {
                    self.ended = true
                    self.complete()
                }
            } catch {
                DispatchQueue.main.async { self.finish(false) }
            }
        }
    }

    private func receive(_ text: String) {
        guard let intent = Intent(transcript: text), remaining.first == intent else { return finish(false) }
        remaining.removeFirst()
        log("recognised: \(intent)")
        switch intent {
        case .march: apply("January", "March", 1)
        case .correction: apply("March", "April", 2)
        case .repeatMarch:
            guard audio.count() == 3, verify("April") else { return finish(false) }
            log("repeat pending")
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) { self.apply("April", "March", 3) }
        case .stop:
            guard audio.count(fresh: false) == 4 else { return finish(false) }
        }
    }

    private func apply(_ before: String, _ after: String, _ expected: Int) {
        log("dispatch: \(after)")
        guard let count = audio.count() else { return finish(false) }
        if expected == 3 && count == 4 {
            guard verify("April") else { return finish(false) }
            vetoed = true
            log("repeat blocked by sound onset")
            complete()
            return
        }
        guard count == expected, change(before, after, { self.audio.count() == expected }), verify(after)
        else { return finish(false) }
        log("read-back: \(after)")
        if expected == 3 { finish(false) } // A late stop cannot be counted as a pass.
    }

    private func complete() {
        guard ended else { return }
        guard remaining.isEmpty, audio.count(fresh: false) == 4 else { return finish(false) }
        if vetoed { finish(verify("April")) }
    }
}
