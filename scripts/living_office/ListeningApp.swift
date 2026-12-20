// Standalone listening tests. Only the LIVE build has a private text channel.
import AppKit
@preconcurrency import AVFoundation
import Speech

@available(macOS 26, *)
@MainActor
final class ListeningApp: NSObject, NSWindowDelegate, @preconcurrency AVCaptureAudioDataOutputSampleBufferDelegate {
    private var window: NSWindow?
    private var status: NSTextField?
    private var result: NSTextField?
    private var button: NSButton?
    #if LIVE
    private var trial = LiveSession()
    #if TALK
    private let voice = ReplyVoice()
    #endif

    func watchController() {
        Timer.scheduledTimer(withTimeInterval: 0.02, repeats: true) { _ in
            MainActor.assumeIsolated {
                if self.trial.poll(at: self.ms) {
                    if !self.trial.generated {
                        guard NSApp.isActive, self.window?.isKeyWindow == true else { self.stop() }
                    }
                    #if TALK
                    self.voice.speak(self.trial.reply, muted: self.trial.generated, at: self.ms)
                    if !self.trial.generated { self.render() }
                    #else
                    self.presentReply()
                    #endif
                }
                #if TALK
                if self.voice.completed(at: self.ms) {
                    self.presentReply()
                } else if self.voice.active && self.voice.started && self.trial.speaking(at: self.ms) {
                    if !self.trial.generated { self.render() }
                }
                #endif
            }
        }
    }

    private func presentReply() {
        if !trial.generated {
            guard NSApp.isActive, window?.isKeyWindow == true else { stop() }
            result?.stringValue = trial.reply
        }
        trial.shown(at: ms)
        if !trial.generated { render() }
    }
    #else
    private var trial = ListeningTrial(log: { print($0) })
    #endif
    private var speech: SpeechInput?
    private var capture: AVCaptureSession?
    private var inputBuffers = 0
    private var starting = false
    private var requestingPermission = false
    private var started = DispatchTime.now().uptimeNanoseconds
    private var ms: Int { Int((DispatchTime.now().uptimeNanoseconds - started) / 1_000_000) }

    func show() {
        let panel = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 490, height: 310),
                             styleMask: [.titled, .closable], backing: .buffered, defer: false)
        panel.title = "Roosta · Local listening test"
        panel.delegate = self
        panel.isRestorable = false
        window = panel
        func label(_ text: String, y: CGFloat, size: CGFloat) -> NSTextField {
            let field = NSTextField(wrappingLabelWithString: text)
            field.font = .systemFont(ofSize: size)
            field.frame = NSRect(x: 22, y: y, width: 446, height: 38)
            panel.contentView!.addSubview(field)
            return field
        }
        status = label("Microphone off", y: 245, size: 20)
        _ = label("Apple SpeechTranscriber · en_GB · on this Mac\nNo saved recording, transcript or device actions.", y: 209, size: 13)
        #if LIVE
        #if TALK
        panel.title = "Roosta · Local talk test"
        _ = label("Final speech text → local Ollama · \(trial.model)\nSpoken replies · use headphones · say Stop to end", y: 165, size: 13)
        #else
        _ = label("Final speech text → local Ollama · \(trial.model)\nSilent replies only · no tools · say Stop to end", y: 165, size: 13)
        #endif
        result = label("", y: 96, size: 15)
        result?.frame.size.height = 68
        #else
        result = label("Month: —", y: 154, size: 24)
        _ = label("Try “Set month to May”, then “Actually, call it June”.\nSay “Change it back to May”, then “Stop” while pending.", y: 104, size: 14)
        #endif
        #if TALK
        _ = label("Talk over a reply to interrupt. Stop, Esc or leaving ends the test.", y: 61, size: 12)
        #else
        _ = label("Wait for each result. Stop, Esc or leaving the window ends the test.", y: 61, size: 12)
        #endif
        let control = NSButton(title: "Start listening", target: self, action: #selector(toggle))
        control.frame = NSRect(x: 18, y: 18, width: 210, height: 36)
        panel.contentView!.addSubview(control)
        button = control
        for name in [NSWorkspace.sessionDidResignActiveNotification, NSWorkspace.screensDidSleepNotification,
                     NSWorkspace.willSleepNotification] {
            NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(stop), name: name, object: nil)
        }
        DistributedNotificationCenter.default().addObserver(self, selector: #selector(stop),
            name: Notification.Name("com.apple.screenIsLocked"), object: nil)
        NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            if event.keyCode == 53 { self.stop() }
            return event
        }
        panel.center()
        panel.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) { stop() }
    func windowDidResignKey(_ notification: Notification) {
        if starting && !requestingPermission { stop() }
    }

    @objc private func stop() -> Never {
        #if TALK
        voice.interrupt(at: ms)
        #endif
        trial.stop()
        print("listening ended")
        // Single-session process: exit also releases a device stuck in startup.
        exit(0)
    }

    @objc private func toggle() {
        if starting { stop() }
        guard window?.isKeyWindow == true, NSApp.isActive else { return }
        starting = true
        button?.title = "Stop and close"
        status?.stringValue = "Checking local speech model…"
        Task {
            do {
                if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                    status?.stringValue = "Waiting for microphone permission…"
                    requestingPermission = true
                    guard await AVCaptureDevice.requestAccess(for: .audio) else { blocked("microphone denied") }
                    requestingPermission = false
                    // Returning from the system dialog must not start capture in the background.
                    status?.stringValue = "Microphone off · ready"
                    button?.title = "Start listening"
                    starting = false
                    return
                }
                guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else { blocked("microphone denied") }
                try await prepare(microphone: true)
                guard window?.isKeyWindow == true, NSApp.isActive else { stop() }
                try startCapture()
            } catch { blocked("local speech model or microphone unavailable") }
        }
    }

    private func blocked(_ reason: String) -> Never {
        print("blocked: \(reason)")
        exit(2)
    }

    private func prepare(microphone: Bool = false) async throws {
        #if LIVE
        speech = try await SpeechInput(microphone: microphone) { [weak self] text, start, end in
            DispatchQueue.main.async {
                guard let self, !self.trial.stopped else { return }
                self.trial.final(text, start: start, end: end, at: self.ms)
                if self.trial.stopped {
                    #if TALK
                    self.voice.interrupt(at: self.ms)
                    if self.trial.generated && !self.voice.verifiedInterruption { exit(2) }
                    #endif
                    exit(0)
                }
                if !self.trial.generated { self.render() }
            }
        }
        #else
        speech = try await SpeechInput(microphone: microphone) { [weak self] text, _, _ in
            DispatchQueue.main.async { self?.receive(text) }
        }
        #endif
    }

    private func startCapture() throws {
        guard let device = AVCaptureDevice.default(for: .audio), let speech else { blocked("no input device") }
        let session = AVCaptureSession()
        let input = try AVCaptureDeviceInput(device: device)
        let output = AVCaptureAudioDataOutput()
        output.audioSettings = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 16000,
                                AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16,
                                AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false]
        guard session.canAddInput(input) else { blocked("input unavailable") }
        session.addInput(input)
        guard session.canAddOutput(output) else { blocked("output unavailable") }
        session.addOutput(output)
        output.setSampleBufferDelegate(self, queue: .main)
        for name in [AVCaptureSession.runtimeErrorNotification, AVCaptureSession.didStopRunningNotification,
                     AVCaptureSession.wasInterruptedNotification] {
            NotificationCenter.default.addObserver(forName: name, object: session, queue: .main) { _ in
                MainActor.assumeIsolated { () -> Void in self.blocked("microphone interrupted") }
            }
        }
        NotificationCenter.default.addObserver(forName: AVCaptureDevice.wasDisconnectedNotification,
                                               object: device, queue: .main) { _ in
            MainActor.assumeIsolated { () -> Void in self.blocked("microphone disconnected") }
        }
        capture = session
        started = DispatchTime.now().uptimeNanoseconds
        status?.stringValue = "● Starting microphone…"
        print("microphone starting")
        DispatchQueue.global().async { session.startRunning() }
        Task {
            _ = await speech.results.result
            blocked("recognition ended")
        }
        Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { _ in
            MainActor.assumeIsolated { () -> Void in
                if !NSApp.isActive || self.window?.isKeyWindow != true || self.ms >= 90000 { self.stop() }
                if let last = self.trial.lastFrame {
                    if self.ms - last >= 250 { self.blocked("lost audio frames") }
                } else if self.ms >= 5000 { self.blocked("no audio frames") }
            }
        }
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sample: CMSampleBuffer, from connection: AVCaptureConnection) {
        inputBuffers += 1
        guard sample.isValid, sample.dataReadiness == .ready, let description = sample.formatDescription,
              (1...4000).contains(sample.numSamples),
              let pcm = AVAudioPCMBuffer(pcmFormat: AVAudioFormat(cmAudioFormatDescription: description),
                                         frameCapacity: AVAudioFrameCount(sample.numSamples))
        else { audioFailure(.invalidBuffer) }
        if inputBuffers == 1 {
            print("input: \(pcm.format.sampleRate) Hz, \(pcm.format.channelCount) channel(s), \(sample.numSamples) frames")
        }
        pcm.frameLength = pcm.frameCapacity
        do {
            try sample.copyPCMData(fromRange: 0..<sample.numSamples, into: pcm.mutableAudioBufferList)
            try consume(pcm)
        } catch let error as AudioFailure { audioFailure(error) }
        catch { audioFailure(.copyFailed) }
    }

    private func audioFailure(_ failure: AudioFailure) -> Never {
        print("blocked: \(failure.reason) at \(ms) ms, buffer \(inputBuffers)")
        trial.stop()
        exit(failure.rawValue)
    }

    private func consume(_ pcm: AVAudioPCMBuffer) throws {
        guard let speech else { blocked("speech unavailable") }
        if trial.stopped { return }
        let first = trial.lastFrame == nil
        #if LIVE
        let previous = trial.status
        let loud = try loudFrame(pcm)
        let now = ms
        #if TALK
        if loud { voice.interrupt(at: now) }
        #endif
        trial.frame(loud: loud, count: Int(pcm.frameLength), at: now)
        if !trial.generated && (first || previous != trial.status) { render() }
        #else
        let countdown = trial.secondsLeft
        let speaking = trial.speaking
        trial.frame(loud: try loudFrame(pcm), at: ms)
        if trial.stopped { blocked("stale audio") }
        if first || countdown != trial.secondsLeft || speaking != trial.speaking { render() }
        #endif
        try speech.submit(pcm)
    }

    #if LIVE
    private func render() {
        #if TALK
        result?.stringValue = voice.active ? "" : trial.reply
        #else
        result?.stringValue = trial.reply
        #endif
        status?.stringValue = "● Mic on · " + trial.status
    }
    #else
    private func receive(_ text: String) {
        trial.final(text, at: ms)
        if trial.stopped && capture != nil {
            if trial.recognisedStop { stop() }
            blocked("stale audio during recognition")
        }
        render()
    }

    private func render() {
        result?.stringValue = "Month: " + (trial.month ?? "—")
        if let value = trial.pending, let seconds = trial.secondsLeft {
            status?.stringValue = "● Listening · \(value) in \(seconds)s — say Stop now"
        } else if let reason = trial.feedback {
            status?.stringValue = "● Listening · \(reason)"
        } else if trial.interrupted { status?.stringValue = "● Listening · interrupted" }
        else { status?.stringValue = trial.speaking ? "● Listening · sound detected" : "● Listening" }
    }

    #endif

    func check() async {
        guard let file = Bundle.main.url(forResource: "conversation", withExtension: "wav") else { exit(2) }
        do {
            try await prepare()
            started = DispatchTime.now().uptimeNanoseconds
            try await replay(file) { pcm in
                try self.consume(pcm)
            }
            try await speech?.finish()
            #if LIVE
            blocked("missing spoken Stop")
            #else
            guard capture == nil, trial.month == "April", trial.interrupted, trial.recognisedStop else { exit(2) }
            print("verified: listen-check")
            exit(0)
            #endif
        } catch { blocked("injected audio failed") }
    }
}

@main struct ListeningMain {
    @MainActor static func main() {
        guard #available(macOS 26, *) else { exit(2) }
        #if LIVE
        // Report only after the capture process and model have been torn down.
        let args = CommandLine.arguments
        if args.count == 3, args[1] == "--audio-error", let code = Int32(args[2]),
           let failure = AudioFailure(rawValue: code) {
            let app = NSApplication.shared
            app.setActivationPolicy(.regular)
            app.activate(ignoringOtherApps: true)
            let alert = NSAlert()
            alert.messageText = "Listening stopped · microphone off"
            alert.informativeText = failure.reason + ". Check the input in System Settings → Sound before trying again."
            alert.runModal()
            exit(0)
        }
        #endif
        let controller = ListeningApp()
        #if LIVE
        setbuf(stdout, nil)
        controller.watchController()
        if CommandLine.arguments[1] == "--generated" {
            Task { await controller.check() }
            RunLoop.main.run()
            exit(2)
        }
        #else
        if CommandLine.arguments.dropFirst() == ["--listen-check"] {
            Task { await controller.check() }
            dispatchMain()
        }
        guard CommandLine.arguments.count == 1 else { exit(64) }
        #endif
        let app = NSApplication.shared
        #if LIVE
        app.setActivationPolicy(.regular)
        app.activate(ignoringOtherApps: true)
        #endif
        controller.show()
        withExtendedLifetime(controller) { app.run() }
    }
}
