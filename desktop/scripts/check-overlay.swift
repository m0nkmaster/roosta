// Ask AppKit which window would receive a click. Never post an event or capture pixels.
import AppKit

let app = NSApplication.shared
guard app.activationPolicy() == .prohibited, let primary = NSScreen.screens.first,
      let foreground = NSWorkspace.shared.frontmostApplication?.processIdentifier else { exit(2) }
let pointer = NSEvent.mouseLocation
print("ready")
fflush(stdout)
while let line = readLine() {
    let fields = line.split(separator: " ")
    guard fields.count == 5, let expected = Int(fields[0]), expected > 0,
          let x = Double(fields[1]), let y = Double(fields[2]),
          let width = Double(fields[3]), let height = Double(fields[4]) else { exit(2) }
    RunLoop.current.run(until: Date().addingTimeInterval(0.05))
    guard NSWorkspace.shared.frontmostApplication?.processIdentifier == foreground,
          NSEvent.mouseLocation == pointer else {
        print("foreground app or pointer changed")
        exit(2)
    }
    // Electron uses top-left DIPs, AppKit bottom-left points relative to the primary screen.
    for fraction in [0.1, 0.5, 0.9] {
        let point = NSPoint(x: x + width * fraction, y: primary.frame.maxY - y - height * fraction)
        guard NSWindow.windowNumber(at: point, belowWindowWithWindowNumber: 0) == expected else {
            print("unexpected hit target")
            exit(2)
        }
    }
    print("ok")
    fflush(stdout)
}
