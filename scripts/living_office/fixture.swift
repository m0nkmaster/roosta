// Development probe only. No arbitrary PID, text, coordinates or event posting.
import AppKit
import ApplicationServices

func available() -> Bool {
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any] else { return false }
    // This key is normally absent when unlocked; a malformed marker is not an all-clear.
    if let locked = session["CGSSessionScreenIsLocked"], locked as? Bool != false { return false }
    return session[kCGSessionOnConsoleKey] as? Bool == true && session[kCGSessionLoginDoneKey] as? Bool == true
}

final class Fixture: NSObject, NSWindowDelegate {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 280, height: 120),
                          styleMask: [.titled], backing: .buffered, defer: false)
    let month = NSTextField(string: "January")
    private var button: NSButton?
    private var resets = 0
    private var previousButton: NSButton?
    private var tookFocus = false
    private var months = ["January"]
    private let witness: Bool
    var started = false
    var stopped = false

    init(_ title: String, witness: Bool = false, hidden: Bool = false) {
        self.witness = witness
        super.init()
        window.delegate = self
        window.title = title
        // AppKit exposes the cells, not the enclosing controls, in this window's AX tree.
        month.cell?.setAccessibilityIdentifier("Month")
        month.frame = NSRect(x: 20, y: 70, width: 240, height: 24)
        window.contentView!.addSubview(month)
        installButton()
        if !hidden {
            window.center()
            window.setFrameOrigin(NSPoint(x: window.frame.minX + (witness ? 160 : -160), y: window.frame.minY))
            window.orderFrontRegardless()
        }
    }

    func windowDidBecomeKey(_ notification: Notification) { tookFocus = true }
    func windowDidResignKey(_ notification: Notification) {
        if started { stopped = true }
    }

    @objc private func startOrStop() {
        if started { stopped = true; return }
        started = true
        button?.title = "Stop"
    }

    @objc private func reset() {
        if month.stringValue != "April" { stopped = true }
        resets += 1
        month.stringValue = "January"
    }

    func installButton() {
        if let button {
            button.removeFromSuperview()
            previousButton = button  // Keep the stale object alive until the identity check.
        }
        let button = NSButton(title: witness ? "Start" : "Reset", target: self,
                              action: witness ? #selector(startOrStop) : #selector(reset))
        button.cell?.setAccessibilityIdentifier(witness ? "Start" : "Reset")
        button.frame = NSRect(x: 20, y: 15, width: 100, height: 32)
        window.contentView!.addSubview(button)
        self.button = button
    }

    func sampleMonth() {
        guard !stopped, month.stringValue != months.last else { return }
        if months == ["January"] && month.stringValue == "March" { months.append("March") }
        else if months == ["January", "March"] && month.stringValue == "April" { months.append("April") }
        else { stopped = true }
    }

    // Independent evidence from the target process. Never report arbitrary field contents.
    func evidence() -> String {
        let cells = (window.accessibilityChildren() ?? []).compactMap { $0 as? NSCell }
        func matches(_ cell: NSCell?, _ id: String, _ role: NSAccessibility.Role) -> Bool {
            let found = cells.filter { $0.accessibilityIdentifier() == id }
            return found.count == 1 && found[0] === cell && found[0].accessibilityRole() == role &&
                found[0].isAccessibilityEnabled()
        }
        guard !tookFocus, !stopped, !witness, matches(month.cell, "Month", .textField),
              matches(button?.cell, "Reset", .button),
              month.cell?.accessibilityValue() as? String == month.stringValue else { return "invalid" }
        switch (month.stringValue, resets, previousButton != nil) {
        case ("January", 0, false): return "ready"
        case ("January", 0, true): return "checked"
        case ("January", 1, false): return "reset"
        case ("April", 0, false): return months == ["January", "March", "April"] ? "corrected" : "retained"
        case ("April", 0, true): return "replaced"
        default: return "invalid"
        }
    }
}

func read(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, key as CFString, &value) == .success else { return nil }
    return value
}

struct Target {
    let window, month, reset: AXUIElement
    init?(_ app: AXUIElement, _ title: String) {
        guard let windows = read(app, kAXWindowsAttribute) as? [AXUIElement], windows.count == 1,
              read(windows[0], kAXTitleAttribute) as? String == title,
              let children = read(windows[0], kAXChildrenAttribute) as? [AXUIElement] else { return nil }
        func control(_ id: String, _ role: String) -> AXUIElement? {
            let found = children.filter { read($0, kAXIdentifierAttribute) as? String == id &&
                read($0, kAXRoleAttribute) as? String == role && read($0, kAXEnabledAttribute) as? Bool == true }
            return found.count == 1 ? found[0] : nil
        }
        guard let field = control("Month", kAXTextFieldRole), let button = control("Reset", kAXButtonRole) else { return nil }
        window = windows[0]; month = field; reset = button
    }
}

// Read only the disposable child, never the foreground application's controls.
func inspect(_ child: Process, _ title: String) {
    let targetApp = AXUIElementCreateApplication(child.processIdentifier)
    stage = "setting AX timeout"
    guard AXUIElementSetMessagingTimeout(targetApp, 0.5) == .success else { finish(false) }
    let deadline = Date().addingTimeInterval(5)
    let pointer = NSEvent.mouseLocation
    let front = NSWorkspace.shared.frontmostApplication?.processIdentifier
    stage = "finding fixture window and controls"
    Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { timer in
        guard child.isRunning, Date() < deadline, AXIsProcessTrusted(), available() else { finish(false) }
        guard let target = Target(targetApp, title) else { return }
        timer.invalidate()
        stage = "reading Month"
        guard read(target.month, kAXValueAttribute) as? String == "January" else { finish(false) }
        stage = "checking Month and Reset capabilities"
        var writable = DarwinBoolean(false)
        var actions: CFArray?
        guard AXUIElementIsAttributeSettable(target.month, kAXValueAttribute as CFString, &writable) == .success,
              writable.boolValue, AXUIElementCopyActionNames(target.reset, &actions) == .success,
              (actions as? [String])?.contains(kAXPressAction) == true else { finish(false) }
        stage = "checking foreground and pointer"
        guard front != nil, front != child.processIdentifier,
              NSWorkspace.shared.frontmostApplication?.processIdentifier == front,
              NSEvent.mouseLocation == pointer else { finish(false) }
        print("AX read verified: Month = January, value settable, Reset offers AXPress")
        finish(true)
    }
}

func probe(_ child: Process, _ title: String, _ witness: Fixture, mode: String, finish: @escaping (Bool) -> Void) {
    stage = "finding fixture window and controls"
    let app = AXUIElementCreateApplication(child.processIdentifier)
    guard AXUIElementSetMessagingTimeout(app, 0.5) == .success,
          let original = Target(app, title) else { return finish(false) }
    let pointer = NSEvent.mouseLocation
    func observe(_ expected: String) -> Target? {
        guard child.isRunning, let current = Target(app, title),
              CFEqual(current.window, original.window), CFEqual(current.month, original.month),
              read(current.month, kAXValueAttribute) as? String == expected,
              AXIsProcessTrusted(), available(), child.isRunning, NSApp.isActive,
              NSWorkspace.shared.frontmostApplication?.processIdentifier == getpid(),
              witness.window.isKeyWindow, witness.month.stringValue == "January", NSEvent.mouseLocation == pointer
        else { return nil }
        return current
    }
    #if VOICE
    if mode == "voice" {
        stage = "verifying local speech, target and interruption"
        func valid(_ expected: String) -> Bool {
            guard let current = observe(expected) else { return false }
            return !witness.stopped && CFEqual(current.reset, original.reset)
        }
        guard valid("January") else { return finish(false) }
        witness.window.title = "Local test audio · no mic"
        let monitor = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { timer in
            if witness.stopped || !available() || !child.isRunning || !AXIsProcessTrusted() ||
                !NSApp.isActive || !witness.window.isKeyWindow || NSEvent.mouseLocation != pointer {
                timer.invalidate()
                finish(false)
            }
        }
        let trial = SpokenTrial(change: { before, after, allowed in
            guard valid(before), allowed() else { return false }
            return AXUIElementSetAttributeValue(original.month, kAXValueAttribute as CFString,
                                              after as CFString) == .success
        }, verify: valid, finish: { ok in
            monitor.invalidate()  // The target exits during evidence collection.
            finish(ok)
        })
        trial.run(recording())
        return
    }
    #endif
    stage = "validating initial target, focus and pointer"
    guard let initial = observe("January"), CFEqual(initial.reset, original.reset), !witness.stopped
    else { return finish(false) }
    stage = "setting Month via AXValue"
    guard AXUIElementSetAttributeValue(original.month, kAXValueAttribute as CFString, "April" as CFString) == .success
    else { return finish(false) }
    stage = "verifying April, focus and pointer"
    guard let after = observe("April"), CFEqual(after.reset, original.reset) else { return finish(false) }
    print("AXValue verified")
    var cancelled = false
    DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
        stage = "revalidating before Reset"
        guard let current = observe("April"), !witness.stopped else { return finish(false) }
        guard CFEqual(current.reset, original.reset) else { return finish(mode == "stale") }
        guard !cancelled else { return finish(mode == "cancel") }
        stage = "pressing Reset"
        guard mode == "probe", AXUIElementPerformAction(original.reset, kAXPressAction as CFString) == .success
        else { return finish(false) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            stage = "verifying Reset, focus and pointer"
            guard let result = observe("January") else { return finish(false) }
            finish(!witness.stopped && CFEqual(result.reset, original.reset))
        }
    }
    if mode == "cancel" {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { cancelled = true }
    } else if mode == "stale" {
        replaceReset()
    }
}

let args = Array(CommandLine.arguments.dropFirst())
if args.count == 2, ["--child", "--hidden-child", "--voice-child"].contains(args[0]), let token = UUID(uuidString: args[1]) {
    let app = NSApplication.shared
    guard app.activationPolicy() == .accessory || app.setActivationPolicy(.accessory) else { exit(2) }
    let target = Fixture(token.uuidString, hidden: args[0] == "--hidden-child")
    guard target.evidence() == "ready" else { exit(2) }
    if args[0] == "--voice-child" {
        Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { _ in target.sampleMonth() }
    }
    DispatchQueue.global().async {
        // This pipe can replace a test control or end the test, never edit or press it.
        if let command = readLine() {
            guard command == "replace" else { exit(2) }
            DispatchQueue.main.async { target.installButton() }
            guard readLine() == nil else { exit(2) }
        }
        DispatchQueue.main.async {
            print(target.evidence())
            exit(0)
        }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 90) { exit(1) }
    app.run()
    exit(1)
}

#if VOICE
func recording() -> URL {
    guard let file = Bundle.main.url(forResource: "conversation", withExtension: "wav") else { exit(2) }
    return file
}
if args == ["--voice-check"] {
    var simulated = "January"
    let trial = SpokenTrial(change: { before, after, allowed in
        guard simulated == before, allowed() else { return false }
        simulated = after
        return true
    }, verify: { simulated == $0 }, finish: { ok in
        print(ok ? "verified: voice-check" : "blocked: speech proof failed")
        exit(ok ? 0 : 2)
    })
    trial.run(recording())
    dispatchMain()
}
guard args.isEmpty || args == ["--voice"] else { exit(64) }
#else
guard args.isEmpty || (args.count == 1 && ["--check", "--inspect", "--probe", "--cancel", "--stale"].contains(args[0])) else { exit(64) }
#endif
let mode = args.isEmpty ? "preflight" : String(args[0].dropFirst(2))
let trusted = AXIsProcessTrusted()
print("helper=\(CommandLine.arguments[0]) AX=\(trusted) capture=\(CGPreflightScreenCaptureAccess()) sessionAvailable=\(available())")
for screen in NSScreen.screens { print("display \(screen.frame) scale \(screen.backingScaleFactor)") }
guard available() && (trusted || mode == "check") else { print("blocked: Accessibility or session unavailable"); exit(2) }
if args.isEmpty { print("verified: preflight"); exit(0) }

let app = NSApplication.shared
var stage = "starting fixture"
let title = UUID().uuidString
let child = Process()
let control = Pipe(), report = Pipe()
child.executableURL = Bundle.main.executableURL
let childMode = ["check": "--hidden-child", "voice": "--voice-child"]
child.arguments = [childMode[mode] ?? "--child", title]
child.standardInput = control
child.standardOutput = report
try child.run()

func replaceReset() {
    do { try control.fileHandleForWriting.write(contentsOf: Data("replace\n".utf8)) }
    catch { finish(false) }
}

func finish(_ verified: Bool) -> Never {
    control.fileHandleForWriting.closeFile()
    guard verified else {
        if child.isRunning { child.terminate() }
        print("blocked: \(stage)")
        exit(2)
    }
    child.waitUntilExit()
    let evidence = String(data: report.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)
    let expected = ["check": "checked", "inspect": "ready", "probe": "reset", "cancel": "retained", "stale": "replaced", "voice": "corrected"]
    guard child.terminationReason == .exit, child.terminationStatus == 0,
          let result = expected[mode], evidence == result + "\n" else {
        print("blocked: independent target evidence missing or inconsistent")
        exit(2)
    }
    print("target: \(result)")
    print("verified: \(mode)")
    exit(0)
}

if mode == "check" {
    replaceReset()
    finish(true)
}
if mode == "inspect" {
    inspect(child, title)
    app.run()
    finish(false)
}
guard trusted, app.activationPolicy() == .regular || app.setActivationPolicy(.regular) else { finish(false) }
let witness = Fixture(mode == "voice" ? "Start test audio · hold still" : "Start, then hold pointer still", witness: true)
for name in [NSWorkspace.sessionDidResignActiveNotification, NSWorkspace.screensDidSleepNotification,
             NSWorkspace.willSleepNotification] {
    NSWorkspace.shared.notificationCenter.addObserver(forName: name, object: nil, queue: .main) { _ in
        witness.stopped = true
    }
}
NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
    if event.keyCode == 53 { witness.stopped = true; return nil }
    return event
}
let deadline = Date().addingTimeInterval(60)
Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { timer in
    if witness.stopped { stage = "witness stopped"; finish(false) }
    if !child.isRunning { stage = "target exited before Start"; finish(false) }
    if Date() > deadline { stage = "timed out waiting for Start"; finish(false) }
    guard witness.started else { return }
    timer.invalidate()
    stage = "witness not in front after Start"
    guard app.isActive && witness.window.isKeyWindow else { finish(false) }
    probe(child, title, witness, mode: mode) { finish($0) }
}
app.run()
