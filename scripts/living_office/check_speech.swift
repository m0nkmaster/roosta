// Link with SpokenTrial.swift instead of SpeechStream.swift. No AX, microphone or model.
import Foundation

private let requests = ["Change month to March.", "Actually, call it April.", "Change it back to March."]

func transcribe(_ file: URL, frame: @escaping @Sendable (Bool, UInt64) throws -> Void,
                finalText: @escaping @Sendable (String) -> Void) async throws {
    func tick(_ onset: Bool) throws { try frame(onset, clock_gettime_nsec_np(CLOCK_MONOTONIC)) }
    let scenario = file.lastPathComponent
    try tick(true)
    switch scenario {
    case "ambiguous": return finalText("Change month to March or April.")
    case "out-of-order": return finalText(requests[1])
    case "stale":
        try await Task.sleep(for: .milliseconds(350))
        return finalText(requests[0])
    default: break
    }
    for (index, phrase) in requests.enumerated() {
        if index > 0 { try tick(true) }
        finalText(phrase)
        try await Task.sleep(for: .milliseconds(100))
    }
    // Keep delivering fresh frames while withholding the final transcript past dispatch.
    for i in 0..<24 {
        try tick(scenario == "interrupt" && i == 5)
        try await Task.sleep(for: .milliseconds(100))
    }
    if scenario == "interrupt" { finalText("Stop.") }
}

@main struct CheckSpeech {
    static func main() {
        guard CommandLine.arguments.count == 2 else { exit(64) }
        let scenario = CommandLine.arguments[1]
        let expected = ["ambiguous": [], "out-of-order": [], "stale": [],
                        "quiet": ["March", "April", "March"], "interrupt": ["March", "April"]]
        var writes: [String] = []
        let trial = SpokenTrial(change: { before, after, allowed in
            guard allowed(), (writes.last ?? "January") == before else { return false }
            writes.append(after)
            return true
        }, verify: { (writes.last ?? "January") == $0 }, finish: { ok in
            guard ok == (scenario == "interrupt"), writes == expected[scenario] else { exit(1) }
            print("passed: \(scenario)")
            exit(0)
        })
        trial.run(URL(fileURLWithPath: scenario))
        dispatchMain()
    }
}
