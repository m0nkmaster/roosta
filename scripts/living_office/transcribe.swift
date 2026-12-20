import Foundation

@main
struct Transcribe {
    static func main() async {
        let preview = CommandLine.arguments.last == "--preview"
        guard CommandLine.arguments.count == (preview ? 4 : 3), let fd = Int32(CommandLine.arguments[2]), fd > 2 else { exit(64) }
        guard #available(macOS 26, *) else { exit(2) }
        let stopLine = FileHandle(fileDescriptor: fd)
        do {
            try await transcribe(URL(fileURLWithPath: CommandLine.arguments[1]), frame: { onset, stamp in
                var frame = Data([onset ? 1 : 0])
                withUnsafeBytes(of: stamp.bigEndian) { frame.append(contentsOf: $0) }
                try stopLine.write(contentsOf: frame)
                if onset { print("onset"); fflush(stdout) }
            }, partial: { text in
                if preview { print("partial " + text); fflush(stdout) }
            }, quiet: {
                if preview { print("quiet"); fflush(stdout) }
            }, finalText: { text in
                print("final " + text)
                fflush(stdout)
            })
        } catch {
            fputs("blocked: local speech analysis failed or en_GB unavailable\n", stderr)
            exit(2)
        }
    }
}
