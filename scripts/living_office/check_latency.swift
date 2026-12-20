// Synthetic WAV only. Compare natural endpointing with requested finalisation on the same input.
import Foundation

@main struct CheckLatency {
    static func main() async {
        do { try await compare() }
        catch {
            fputs("blocked: could not deliver or analyse continuous fixture audio\n", stderr)
            exit(2)
        }
    }

    static func compare() async throws {
        guard #available(macOS 26, *), CommandLine.arguments.count == 3,
              let threshold = Int(CommandLine.arguments[2]), [0, 600].contains(threshold) else { exit(64) }
        let file = URL(fileURLWithPath: CommandLine.arguments[1])
        let start = DispatchTime.now().uptimeNanoseconds
        @Sendable func ms() -> Int { Int((DispatchTime.now().uptimeNanoseconds - start) / 1_000_000) }
        let speech = try await SpeechInput { text, _, _ in print("\(ms()) final \(text)") }
        var quiet = 20
        var last = 0
        var requests: [Task<Void, Error>] = []
        try await replay(file) { pcm in
            let now = ms()
            if try loudFrame(pcm) {
                if quiet >= 20 { print("\(now) onset") }
                last = now
                quiet = 0
            } else {
                quiet += 1
                if quiet == 20 { print("\(last) last sound") }
                if threshold > 0 && quiet == threshold / 20 && last > 0 {
                    // Never block audio delivery on the decoder.
                    requests.append(Task { try await speech.analyzer.finalize(through: nil) })
                }
            }
            try speech.submit(pcm)
        }
        for request in requests { try await request.value }
        try await speech.finish()
    }
}
