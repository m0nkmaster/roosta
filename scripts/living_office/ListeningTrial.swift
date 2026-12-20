// One disposable conversation. Never retain a transcript or interpret arbitrary tool requests.
import Foundation

struct ListeningTrial {
    private static let months = ["January", "February", "March", "April", "May", "June",
                                 "July", "August", "September", "October", "November", "December"]
    private(set) var month: String?
    private var previous: String?
    private(set) var pending: String?
    private(set) var interrupted = false
    private(set) var stopped = false
    private(set) var recognisedStop = false
    private(set) var lastFrame: Int?
    private(set) var feedback: String?
    private var deadline = 0
    var secondsLeft: Int? {
        guard pending != nil, let lastFrame else { return nil }
        return (deadline - lastFrame + 999) / 1000
    }

    private mutating func reject(_ reason: String) {
        feedback = reason
        log("ignored: \(reason)")
    }
    private var lastSound: Int?
    private(set) var speaking = false
    private var awaiting = false
    private var ambiguous = false
    private var onset = 0
    private let log: (String) -> Void

    init(log: @escaping (String) -> Void) { self.log = log }

    mutating func stop() {
        pending = nil
        stopped = true
    }

    mutating func frame(loud: Bool, at ms: Int) {
        guard !stopped else { return }
        if let lastFrame, ms < lastFrame || ms - lastFrame >= 250 { stop(); return }
        lastFrame = ms
        if loud {
            lastSound = ms
            if !speaking {
                feedback = nil
                speaking = true
                ambiguous = awaiting
                awaiting = true
                onset = ms
                log("onset \(ms) ms")
            }
            if pending != nil {
                pending = nil
                interrupted = true
                log("interrupted \(ms) ms")
            }
        } else if speaking, let lastSound, ms - lastSound >= 400 {
            speaking = false
            log("last sound \(lastSound) ms, quiet confirmed \(ms) ms")
        }
        // A timer alone must never apply a change after the audio source stalls.
        if let pending, ms >= deadline {
            previous = month
            month = pending
            self.pending = nil
            log("simulated change \(ms) ms")
        }
    }

    mutating func final(_ text: String, at ms: Int) {
        guard !stopped else { return }
        let words = text.lowercased().trimmingCharacters(in: .punctuationCharacters)
            .replacingOccurrences(of: ",", with: "").split(whereSeparator: \.isWhitespace)
        if words == ["stop"] {
            recognisedStop = true
            log("recognised Stop \(ms) ms")
            stop()
            return
        }
        guard let lastFrame, ms - lastFrame < 250 else { stop(); return }
        guard awaiting else { return reject("No matching sound") }
        awaiting = false
        guard !ambiguous else { return reject("Overlapping sounds — retry") }
        log("final \(ms) ms, onset to final \(ms - onset) ms, last sound to final \(ms - (lastSound ?? ms)) ms")
        guard let last = words.last,
              let value = Self.months.first(where: { $0.lowercased() == last }) else {
            return reject("Expected a month at the end")
        }
        let intent = words.dropLast().joined(separator: " ")
        switch intent {
        case "set month to", "change month to", "actually call it", "change it to":
            guard month != nil || intent.hasSuffix("month to") else { return reject("Set a month first") }
            if value != month { previous = month; month = value }
            log("simulated change \(ms) ms")
        case "change it back to":
            guard previous == value else { return reject("Not the previous month") }
            pending = value
            deadline = ms + 6000
            log("pending \(ms) ms")
        default: return reject("Try the example wording")
        }
        interrupted = false
    }
}
