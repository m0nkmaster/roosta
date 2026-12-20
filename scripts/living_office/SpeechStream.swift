// One on-device recognition session. No utterance boundaries or reference text.
import AVFoundation
import Speech

enum AudioFailure: Int32, Error {
    case invalidBuffer = 20, copyFailed, wrongFormat, decoderFull, decoderEnded

    var reason: String {
        switch self {
        case .invalidBuffer: return "Invalid microphone buffer"
        case .copyFailed: return "Could not copy microphone audio"
        case .wrongFormat: return "Expected 16 kHz mono 16-bit microphone audio"
        case .decoderFull: return "Speech recogniser fell behind the microphone"
        case .decoderEnded: return "Speech recogniser stopped accepting audio"
        }
    }
}

@available(macOS 26, *)
struct SpeechInput {
    let analyzer: SpeechAnalyzer
    let stream: AsyncStream<AnalyzerInput>.Continuation
    let results: Task<Void, Error>

    init(microphone: Bool = false, partial: (@Sendable (String) -> Void)? = nil,
         finalText: @escaping @Sendable (String, Double, Double) -> Void) async throws {
        guard let locale = await SpeechTranscriber.installedLocales.first(where: { $0.identifier == "en_GB" })
        else { throw CocoaError(.featureUnsupported) }
        let module = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
        analyzer = SpeechAnalyzer(modules: [module])
        let (input, writer) = AsyncStream<AnalyzerInput>.makeStream(bufferingPolicy: .bufferingOldest(32))
        stream = writer
        // Load the decoder before the first live frames start filling the bounded stream.
        if microphone {
            guard let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000,
                                             channels: 1, interleaved: true) else { throw AudioFailure.wrongFormat }
            try await analyzer.prepareToAnalyze(in: format)
        }
        try await analyzer.start(inputSequence: input)
        results = Task {
            for try await result in module.results where result.isFinal || partial != nil {
                let text = String(result.text.characters).split(whereSeparator: \.isWhitespace).joined(separator: " ")
                if result.isFinal {
                    finalText(text, result.range.start.seconds, result.range.end.seconds)
                } else { partial?(text) }
            }
        }
    }

    func submit(_ buffer: AVAudioPCMBuffer) throws {
        switch stream.yield(AnalyzerInput(buffer: buffer)) {
        case .enqueued: return
        case .dropped: throw AudioFailure.decoderFull
        case .terminated: throw AudioFailure.decoderEnded
        @unknown default: throw AudioFailure.decoderEnded
        }
    }

    func finish() async throws {
        stream.finish()
        try await analyzer.finalizeAndFinishThroughEndOfInput()
        try await results.value
    }
}

func loudFrame(_ buffer: AVAudioPCMBuffer) throws -> Bool {
    guard buffer.format.sampleRate == 16000, buffer.format.channelCount == 1,
          buffer.frameLength > 0, let samples = buffer.int16ChannelData?[0]
    else { throw AudioFailure.wrongFormat }
    // Fixture threshold, not microphone calibration or speaker authentication.
    return UnsafeBufferPointer(start: samples, count: Int(buffer.frameLength)).contains { $0.magnitude >= 512 }
}

func replay(_ file: URL, consume: (AVAudioPCMBuffer) async throws -> Void) async throws {
    let audio = try AVAudioFile(forReading: file, commonFormat: .pcmFormatInt16, interleaved: false)
    guard audio.processingFormat.sampleRate == 16000, audio.processingFormat.channelCount == 1
    else { throw CocoaError(.fileReadCorruptFile) }
    let clock = ContinuousClock()
    let start = clock.now
    while audio.framePosition < audio.length {
        guard let buffer = AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 320)
        else { throw CocoaError(.fileReadUnknown) }
        try audio.read(into: buffer)
        guard buffer.frameLength > 0 else { throw CocoaError(.fileReadCorruptFile) }
        try await clock.sleep(until: start + .seconds(Double(audio.framePosition) / 16000))
        try await consume(buffer)
    }
}

@available(macOS 26, *)
func transcribe(_ file: URL, frame: @escaping @Sendable (Bool, UInt64) throws -> Void,
                partial: (@Sendable (String) -> Void)? = nil, quiet: (@Sendable () -> Void)? = nil,
                finalText: @escaping @Sendable (String) -> Void) async throws {
    let speech = try await SpeechInput(partial: partial) { text, _, _ in finalText(text) }
    var quietFrames = 20
    try await replay(file) { buffer in
        let loud = try loudFrame(buffer)
        let onset = loud && quietFrames >= 20
        quietFrames = loud ? 0 : quietFrames + 1
        try frame(onset, clock_gettime_nsec_np(CLOCK_MONOTONIC))
        if quietFrames == 30 { quiet?() }
        try speech.submit(buffer)
    }
    try await speech.finish()
}
