// Only the signed conversation build speaks this protocol, over an inherited socket pair.
import Foundation

struct LiveSession {
    let model: String
    let generated: Bool
    private var input = Data()
    private var heartbeat: UInt64 = 0
    private var turn = 0
    private enum Phase { case listening, thinking, replying, speaking }
    private var phase = Phase.listening
    private var samples = 0
    private var onset: Double?
    private var firstOnset = 0.0
    private var fragments = ""
    private var readyAt: Int?
    private var soundEnd = 0.0
    private var lastSound = 0
    private var lastEnd = 0.0
    private(set) var lastFrame: Int?
    private(set) var stopped = false
    private(set) var status = "Listening"
    private(set) var reply = ""

    init() {
        let args = CommandLine.arguments
        guard args.count == 3, ["--generated", "--microphone"].contains(args[1]) else { exit(64) }
        var address = sockaddr()
        var size = socklen_t(MemoryLayout<sockaddr>.size)
        guard getpeername(0, &address, &size) == 0, address.sa_family == AF_UNIX,
              fcntl(0, F_SETFL, O_NONBLOCK) == 0 else { exit(64) }
        signal(SIGPIPE, SIG_IGN)
        model = args[2]
        generated = args[1] == "--generated"
    }

    private func emit(_ event: String, _ text: String = "") {
        guard var data = try? JSONSerialization.data(withJSONObject: [event, turn, text]) else { exit(2) }
        data.append(10)
        let sent = data.withUnsafeBytes { send(0, $0.baseAddress, $0.count, 0) }
        guard sent == data.count else { exit(2) }
    }

    mutating func stop() {
        if !stopped { emit("stop") }
        stopped = true
    }

    mutating func frame(loud: Bool, count: Int, at ms: Int) {
        if let lastFrame, ms - lastFrame >= 250 { exit(2) }
        if onset != nil && ms - lastSound >= 5000 { exit(2) }
        lastFrame = ms
        if loud {
            readyAt = nil
            if onset == nil || ms - lastSound >= 400 {
                if onset == nil { firstOnset = Double(samples) / 16000 }
                onset = Double(samples) / 16000
                print("onset \(ms) ms")
                status = "Sound detected"
            }
            lastSound = ms
            soundEnd = Double(samples + count) / 16000
            if phase != .listening {
                if phase == .replying || phase == .speaking { reply = "" }
                phase = .listening
                emit("cancel")
                print("interrupted \(ms) ms")
                status = "Interrupted · listening"
            }
        } else if onset != nil && ms - lastSound >= 400 && status != "Recognising" {
            print("last sound \(lastSound) ms, quiet \(ms) ms")
            status = "Recognising"
            submitIfQuiet(at: ms)
        }
        samples += count
    }

    mutating func final(_ text: String, start: Double, end: Double, at ms: Int) {
        if text.lowercased().trimmingCharacters(in: .punctuationCharacters) == "stop" {
            print("recognised Stop \(ms) ms")
            stop()
            return
        }
        guard let onset, let lastFrame, ms - lastFrame < 250, ms - lastSound < 5000,
              start + 0.001 >= lastEnd, end > firstOnset, end > start, end <= Double(samples) / 16000 + 0.05,
              !text.isEmpty else {
            print("ignored unmatched final \(ms) ms")
            return
        }
        lastEnd = end
        // A final segment can arrive while the speaker is already continuing.
        fragments += (fragments.isEmpty ? "" : " ") + text
        guard fragments.utf8.count <= 2048 else { exit(2) }
        guard end > onset, end >= soundEnd - 0.35 else {
            print("waiting for current speech \(ms) ms")
            return
        }
        readyAt = ms
        submitIfQuiet(at: ms)
    }

    // A final can precede the quiet threshold. New sound revokes it until a fresh final.
    private mutating func submitIfQuiet(at ms: Int) {
        guard let readyAt, ms - lastSound >= 400 else { return }
        self.readyAt = nil
        onset = nil
        turn += 1
        phase = .thinking
        status = "Thinking…"
        print("final \(turn) at \(readyAt) ms, submitted \(ms) ms")
        emit("ask", fragments)
        fragments = ""
    }

    mutating func poll(at ms: Int) -> Bool {
        var bytes = [UInt8](repeating: 0, count: 16384)
        let n = recv(0, &bytes, bytes.count, 0)
        guard n > 0 || (n == -1 && errno == EAGAIN) else { exit(2) }
        if n > 0 { input.append(contentsOf: bytes.prefix(n)) }
        let now = clock_gettime_nsec_np(CLOCK_MONOTONIC)
        var candidate: String?
        while let newline = input.firstIndex(of: 10) {
            guard let pair = try? JSONSerialization.jsonObject(with: input.prefix(upTo: newline)) as? [Any],
                  pair.count == 2, let id = pair[0] as? Int, let value = pair[1] as? String else { exit(2) }
            input.removeSubrange(...newline)
            if id == 0 {
                guard let stamp = UInt64(value), stamp > heartbeat, stamp <= now else { exit(2) }
                heartbeat = stamp
            } else if phase == .thinking && id == turn {
                guard !value.isEmpty, value.utf8.count <= 2048 else { exit(2) }
                candidate = value
            } else { print("discarded late reply") }
        }
        guard input.count < 16384, heartbeat > 0, now - heartbeat < 1_000_000_000 else { exit(2) }
        if let lastFrame, ms - lastFrame >= 250 { exit(2) }
        if onset != nil && ms - lastSound >= 5000 { print("blocked: decoder timeout"); exit(2) }
        guard let candidate else { return false }
        phase = .replying
        reply = candidate
        status = "Preparing reply…"
        return true
    }

    @discardableResult
    mutating func speaking(at ms: Int) -> Bool {
        guard phase == .replying else { return false }
        phase = .speaking
        status = "Speaking…"
        print("speech started \(turn) at \(ms) ms")
        return true
    }

    mutating func shown(at ms: Int) {
        guard !stopped, phase == .replying || phase == .speaking else { return }
        phase = .listening
        status = "Replied · listening"
        print("\(generated ? "accepted" : "presented") \(turn) at \(ms) ms")
        emit("shown")
    }
}
