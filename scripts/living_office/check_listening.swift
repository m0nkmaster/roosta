// Exercise the live conversation rules without audio hardware or model permissions.
@main struct CheckListening {
    static func main() {
        var trial = ListeningTrial { _ in }
        var ms = 0
        func frames(_ count: Int, loud: Bool = false) {
            for _ in 0..<count {
                ms += 20
                trial.frame(loud: loud, at: ms)
            }
        }
        func say(_ text: String) {
            frames(5, loud: true)
            frames(25)
            trial.final(text, at: ms)
        }
        say("Actually, call it May.")
        precondition(trial.feedback == "Set a month first")
        say("Set month to June or July.")
        precondition(trial.month == nil)
        say("Set month to October.")
        say("Actually, call it February.")
        precondition(trial.month == "February")
        say("Change it back to May.")
        precondition(trial.pending == nil && trial.feedback == "Not the previous month")
        say("Change it back to October.")
        precondition(trial.pending == "October")
        precondition(trial.secondsLeft == 6 && trial.feedback == nil)
        frames(239) // First live run: sound arrived 4.779 seconds after pending.
        precondition(trial.secondsLeft == 2 && trial.month == "February")
        var live = trial
        live.frame(loud: true, at: ms + 20)
        live.final("Stop.", at: ms + 30)
        precondition(live.interrupted && live.recognisedStop && live.month == "February")
        frames(60)
        precondition(trial.secondsLeft == 1)
        frames(1, loud: true) // Onset wins even on the dispatch frame.
        frames(310)
        precondition(trial.secondsLeft == nil && trial.pending == nil && trial.interrupted && !trial.stopped && trial.month == "February")
        trial.final("Do not stop.", at: ms)
        precondition(!trial.stopped && !trial.recognisedStop)
        say("Change it back to October.")
        frames(300)
        precondition(trial.month == "October" && !trial.interrupted)
        say("Change it back to February.")
        precondition(trial.pending == "February")
        trial.frame(loud: false, at: ms + 250)
        precondition(trial.stopped && trial.pending == nil && !trial.recognisedStop)
        say("Set month to March.")
        precondition(trial.month == "October")
        print("passed: context, ambiguity, onset, noise, quiet, missing frames, no restart")
    }
}
