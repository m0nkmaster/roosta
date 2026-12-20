// Drive the real session with synthetic frame times and a private, in-process peer.
import Foundation

@main struct CheckLive {
    static func main() {
        var pair = [Int32](repeating: -1, count: 2)
        precondition(socketpair(AF_UNIX, SOCK_STREAM, 0, &pair) == 0)
        precondition(dup2(pair[0], 0) == 0)
        let peer = FileHandle(fileDescriptor: pair[1])
        var session = LiveSession()
        func deliver(_ line: String) { peer.write(Data((line + "\n").utf8)) }
        func expect(_ event: String, _ turn: Int, _ content: String = "") {
            let data = peer.availableData
            let array = try! JSONSerialization.jsonObject(with: data) as! NSArray
            precondition(array.isEqual(to: [event, turn, content]))
        }
        func phrase(_ start: Int) {
            for frame in 0..<50 {
                session.frame(loud: frame < 25, count: 320, at: start + frame * 20)
            }
        }
        deliver("[0,\"\(clock_gettime_nsec_np(CLOCK_MONOTONIC))\"]")
        for frame in 0..<44 {
            session.frame(loud: frame < 25, count: 320, at: frame * 20)
        }
        session.final("First", start: 0, end: 0.5, at: 870)
        precondition(session.status != "Thinking…")
        session.frame(loud: false, count: 320, at: 880)
        expect("ask", 1, "First")
        for frame in 45..<50 { session.frame(loud: false, count: 320, at: frame * 20) }
        deliver("[1,\"Discard\"]")
        phrase(1000)
        expect("cancel", 1)
        precondition(!session.poll(at: 1981) && session.reply.isEmpty)
        session.final("Stale", start: 0.5, end: 0.9, at: 1982)
        session.final("Instead", start: 1, end: 1.5, at: 1983)
        expect("ask", 2, "Instead")
        deliver("[1,\"Late\"]")
        precondition(!session.poll(at: 1984))
        deliver("[2,\"Current\"]")
        precondition(session.poll(at: 1985) && session.reply == "Current")
        session.shown(at: 1985)
        expect("shown", 2)
        phrase(2000)
        phrase(3000)
        session.final("Plan", start: 2, end: 2.5, at: 3981)
        session.final("Correction", start: 3, end: 3.5, at: 3982)
        expect("ask", 3, "Plan Correction")
        deliver("[3,\"Interrupted\"]")
        precondition(session.poll(at: 3983))
        session.speaking(at: 3984)
        phrase(4000)
        expect("cancel", 3)
        session.shown(at: 4981) // A late speech completion cannot commit.
        precondition(session.reply.isEmpty)
        for frame in 0..<40 {
            session.frame(loud: frame < 25, count: 320, at: 5000 + frame * 20)
        }
        session.final("Wait", start: 5, end: 5.5, at: 5790)
        phrase(5800) // New sound before quiet invalidates the early final.
        precondition(session.status != "Thinking…")
        session.final("Stop!", start: 5.8, end: 6.3, at: 6782)
        expect("stop", 3)
        print("passed: early final held until quiet, stale decoder, split final, queued and late replies, interrupted speech, spoken Stop")
    }
}
