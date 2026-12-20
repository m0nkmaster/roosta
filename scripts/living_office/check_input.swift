// Exercise the live decoder startup with synthetic silence. Never open a capture device.
import AVFoundation

@main struct CheckInput {
    static func main() async {
        guard #available(macOS 26, *) else { exit(2) }
        do { try await check(warm: CommandLine.arguments.dropFirst() != ["--cold"]) }
        catch { print("blocked: local speech unavailable or interrupted"); exit(2) }
    }

    @available(macOS 26, *)
    static func check(warm: Bool) async throws {
        let input = try await SpeechInput(microphone: warm) { _, _, _ in }
        let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000,
                                   channels: 1, interleaved: true)!
        let clock = ContinuousClock()
        let start = clock.now
        for i in 0..<200 {
            let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 160)!
            buffer.frameLength = buffer.frameCapacity
            memset(buffer.int16ChannelData![0], 0, 320)
            // Fill the real queue once, then submit one 10 ms callback at a time.
            if i >= 32 { try await clock.sleep(until: start + .milliseconds((i - 31) * 10)) }
            do { try input.submit(buffer) }
            catch let failure as AudioFailure {
                print("blocked: \(failure.reason), buffer \(i + 1)")
                exit(2)
            }
        }
        try await input.finish()
        print("passed: 200 synthetic microphone buffers, prepared: \(warm)")
    }
}
