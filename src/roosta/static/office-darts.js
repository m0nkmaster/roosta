// Office page. The dartboard, full size: clicking the games-room board opens a proper game of darts.
// 301 or 501 (double out) against an off-shift colleague, who walks over to the oche, plus solo Around the Clock
// and Count-Up. Aim with the pointer; the hand sways, and holding the button steadies it until the arm tires.
// World-only: nothing here touches the runner, and a colleague called away to a real run abandons the game.
// The rules (dartAt, dartAim, x01Dart, checkoutRoute, aiTarget, clockDart, visitCall, dgSwayAmp) are lifted into tests.

// ================================================================ rules
// Where a dart lands on a regulation board, in mm from the bull (y grows downwards, so the 20 is at -y).
function dartAt(x, y) {
    const SEGS = [20, 1, 18, 4, 13, 6, 10, 15, 2, 17, 3, 19, 7, 16, 8, 11, 14, 9, 12, 5],
        d = Math.hypot(x, y);
    if (d <= 6.35) return { n: 25, m: 2, score: 50, label: "BULL" };
    if (d <= 15.9) return { n: 25, m: 1, score: 25, label: "25" };
    if (d > 170) return { n: 0, m: 0, score: 0, label: "MISS" };
    const a = ((Math.atan2(x, -y) * 180) / Math.PI + 369) % 360,
        n = SEGS[Math.floor(a / 18) % 20],
        m = d >= 162 ? 2 : d >= 99 && d <= 107 ? 3 : 1;
    return { n, m, score: n * m, label: (m === 3 ? "T" : m === 2 ? "D" : "") + n };
}
// The middle of a bed, from a label ("T20", "D16", "BULL", "25", "7").
function dartAim(label) {
    const SEGS = [20, 1, 18, 4, 13, 6, 10, 15, 2, 17, 3, 19, 7, 16, 8, 11, 14, 9, 12, 5];
    if (label === "BULL") return { x: 0, y: 0 };
    if (label === "25") return { x: 0, y: -11 };
    const m = label[0] === "T" ? 3 : label[0] === "D" ? 2 : 1,
        n = Number(m > 1 ? label.slice(1) : label),
        r = m === 3 ? 103 : m === 2 ? 166 : 134,
        a = (SEGS.indexOf(n) * 18 * Math.PI) / 180;
    return { x: Math.sin(a) * r, y: -Math.cos(a) * r };
}
// One dart in an x01 game, double out: what's left, or a bust back to the score at the start of the visit.
function x01Dart(left, visitStart, hit) {
    const r = left - hit.score;
    if (r < 0 || r === 1 || (r === 0 && hit.m !== 2)) return { left: visitStart, bust: true, won: false };
    return { left: r, bust: false, won: r === 0 };
}
// The way a pub player would check out `left` with `darts` darts in hand: fewest darts, a favourite double last,
// singles before trebles to set it up. null when there's no out.
function checkoutRoute(left, darts) {
    if (left > 170 || left < 2 || darts < 1) return null;
    const outs = [20, 16, 18, 12, 10, 8, 14, 6, 4, 2, 19, 17, 15, 13, 11, 9, 7, 5, 3, 1]
        .map((n) => ["D" + n, 2 * n])
        .concat([["BULL", 50]]);
    const ones = [];
    for (let n = 20; n >= 1; n--) ones.push([String(n), n, 0]);
    for (let n = 20; n >= 1; n--) ones.push(["T" + n, 3 * n, 1]);
    ones.push(["25", 25, 3], ["BULL", 50, 3]);
    for (let n = 20; n >= 1; n--) ones.push(["D" + n, 2 * n, 4]);
    for (let k = 1; k <= Math.min(3, darts); k++) {
        let best = null,
            cost = Infinity;
        outs.forEach(([o, ov], oi) => {
            const need = left - ov;
            if (k === 1) {
                if (need === 0 && oi * 10 < cost) [best, cost] = [[o], oi * 10];
                return;
            }
            for (const [a, av, ac] of ones) {
                if (k === 2) {
                    if (av === need && oi * 10 + ac < cost) [best, cost] = [[a, o], oi * 10 + ac];
                    continue;
                }
                for (const [b, bv, bc] of ones) {
                    const c = oi * 10 + ac + bc + (bv > av ? 0.5 : 0); // the bigger dart first
                    if (av + bv === need && c < cost) [best, cost] = [[a, b, o], c];
                }
            }
        });
        if (best) return best;
    }
    return null;
}
// Where a colleague aims: the checkout if there is one, otherwise the treble 20, or a single that leaves a double.
function aiTarget(left, darts) {
    const route = checkoutRoute(left, darts);
    if (route) return route[0];
    if (left >= 62) return "T20";
    for (const keep of [32, 40, 16, 24, 36, 20, 8, 12, 28, 4, 2])
        if (left - keep >= 1 && left - keep <= 20) return String(left - keep);
    return "T20";
}
// Around the Clock: 1 to 20 in order, then the bull (either bull). Any bed of the number counts. 0 = finished.
function clockDart(next, hit) {
    return hit.n === next ? (next === 20 ? 25 : next === 25 ? 0 : next + 1) : next;
}
// What the caller says about a visit.
function visitCall(total, bust) {
    if (bust) return "NO SCORE";
    if (total === 180) return "ONE HUNDRED AND EIGHTY!";
    if (total >= 100) return total === 100 ? "TON!" : total >= 140 ? total + "!" : "TON " + (total - 100);
    return String(total);
}
// How far the hand wanders (mm) after holding the button this long: steadies over 0.9s, holds, then tires.
function dgSwayAmp(holdMs) {
    if (holdMs <= 0) return 16;
    if (holdMs < 900) return 16 - (13 * holdMs) / 900;
    if (holdMs < 1400) return 3;
    return Math.min(34, 3 + ((holdMs - 1400) / 1000) * 20);
}

// ================================================================ game state
const DG_KEY = "office-darts-v1";
const dg = {
    open: false,
    phase: "menu", // menu | play | over
    mode: "301", // 301 | 501 | clock | count
    players: [],
    turn: 0,
    visit: [], // darts on the board this visit: { x, y, hit, by, t }
    visitDone: false,
    call: "",
    callAt: 0,
    msg: "",
    oppId: null,
    challenge: null, // { by, target } when a colleague's challenge rides on the first visit
    busyUntil: 0, // the board is being cleared or a colleague is throwing
    aim: { x: 0, y: -103, on: false },
    holding: false,
    holdFrom: 0,
    raf: 0,
    stats: { best: {} },
};
try {
    dg.stats = Object.assign({ best: {} }, JSON.parse(localStorage.getItem(DG_KEY) || "{}"));
} catch {
    /* storage blocked: records last until reload */
}
function dgSave() {
    if (DEMO) return;
    try {
        localStorage.setItem(DG_KEY, JSON.stringify(dg.stats));
    } catch {
        /* ignore */
    }
}
const dgOpp = () => dg.oppId && workers.get(dg.oppId);
// Why an opponent is no longer at the oche, or null while they are (lifted into tests/test_office.py). Only a real
// status change counts as being called away to a run.
function dgGone(w) {
    if (!w) return "has left the office";
    if (w.state === "working" || w.state === "queued") return "got called away to a run";
    if (w.state !== "resting") return "had to go";
    if (!(w.poi && w.poi.tag === "darts")) return "wandered off";
    return null;
}
const dgSkill = (id) => 14 + hash(id + "darts") * 18; // a colleague's grouping in mm: lower is better
const gauss = () => Math.sqrt(-2 * Math.log(1 - Math.random())) * Math.cos(2 * Math.PI * Math.random());

// Who you play: the colleague whose challenge is live, else someone already at the board, else the nearest free
// colleague, who walks over. Nobody about means a solo game.
function dartsOpponent(now) {
    const ws = [...workers.values()],
        ch = dartsChallenge.by && workers.get(dartsChallenge.by);
    if (ch && ch.act === "darts" && now < dartsChallenge.until) return ch;
    const at = ws.find((w) => w.act === "darts" && w.state === "resting");
    if (at) return at;
    const spot = POIS.find((p) => p.tag === "darts"),
        free = ws.filter(freeColleague);
    if (!spot || spot.taken || !free.length) return null;
    const far = (w) => Math.hypot(w.x - spot.x, w.y - spot.y),
        w = free.reduce((a, b) => (far(b) < far(a) ? b : a));
    inviteWorker(w, spot, "star", now);
    say(w, pick(["go on then, {user}", "you're on!", "loser makes the tea", "I'll chalk"], Math.random()), now);
    return w;
}
function openDarts(now) {
    if (ceefax.open) openCeefax(false);
    dg.open = true;
    dgEl.hidden = false;
    if (dg.phase !== "play") {
        const w = dartsOpponent(now);
        dg.oppId = w ? w.id : null;
        dg.phase = "menu";
        dg.challenge = w && dartsChallenge.by === w.id ? { by: w.id, target: dartsChallenge.target } : null;
    }
    dgRender();
    cancelAnimationFrame(dg.raf);
    dg.raf = requestAnimationFrame(dgFrame);
}
function closeDarts() {
    dg.open = false;
    dgEl.hidden = true;
    dg.holding = false;
    cancelAnimationFrame(dg.raf);
}
function startDarts(mode) {
    const opp = dgOpp(),
        vs = (mode === "301" || mode === "501") && opp;
    dg.mode = mode;
    dg.phase = "play";
    dg.turn = 0;
    dg.visit = [];
    dg.visitDone = false;
    dg.busyUntil = 0;
    dg.msg = "";
    const start = mode === "501" ? 501 : mode === "301" ? 301 : mode === "clock" ? 1 : 0;
    const seat = (name, id) => ({ name, id, left: start, visitStart: start, visits: [], darts: 0, scored: 0 });
    dg.players = [seat(USER_NAME, null)];
    if (vs) dg.players.push(seat(whoOf(opp), opp.id));
    if (!vs) dg.challenge = null; // a challenge only rides on a game against the challenger
    dgCall(mode === "clock" ? "AROUND THE CLOCK" : mode === "count" ? "8 VISITS" : "GAME ON!");
    dgRender();
}
function dgCall(text) {
    dg.call = text;
    dg.callAt = performance.now();
}

// ================================================================ throwing
// The hand sways in a slow figure of eight. Reduced motion keeps it still and widens the grouping instead.
function dgSway(t, amp) {
    if (REDUCED) return { x: 0, y: 0 };
    const s = t / 1000;
    return {
        x: amp * (Math.sin(s * 2.1) * 0.7 + Math.sin(s * 5.3 + 1) * 0.3),
        y: amp * (Math.sin(s * 4.2 + 0.4) * 0.5 + Math.sin(s * 1.3) * 0.5),
    };
}
function dgPlayerThrow(holdMs, t) {
    const sw = dgSway(t, dgSwayAmp(holdMs)),
        spread = REDUCED ? 11 : 5;
    dgLand(dg.aim.x + sw.x + gauss() * spread, dg.aim.y + sw.y + gauss() * spread, 0, tnow());
}
function dgLand(x, y, by, now) {
    const hit = dartAt(x, y),
        p = dg.players[by];
    dg.visit.push({ x, y, hit, by, t: performance.now() });
    dartThunk(hit.score ? 1 : 0.4);
    p.darts++;
    let over = false,
        bust = false;
    if (dg.mode === "clock") {
        const was = p.left;
        p.left = clockDart(p.left, hit);
        dg.visit[dg.visit.length - 1].on = p.left !== was;
        over = !p.left;
    } else if (dg.mode === "count") p.left += hit.score;
    else {
        const r = x01Dart(p.left, p.visitStart, hit);
        p.left = r.left;
        bust = r.bust;
        over = r.won;
    }
    if (bust || over || dg.visit.length === 3) dgEndVisit(by, over, bust, now);
    else dgRender();
}
function dgEndVisit(by, over, bust, now) {
    const p = dg.players[by],
        total = bust ? 0 : dg.visit.reduce((s, d) => s + d.hit.score, 0),
        scoring = dg.mode !== "clock";
    p.visits.push(scoring ? total : dg.visit.filter((d) => d.on).length); // Around the Clock: numbers hit
    if (scoring) p.scored += total;
    if (bust) dgCall("BUST!");
    else if (scoring && !over) dgCall(visitCall(total, false));
    if (total === 180 && scoring) bell(1046, true, 0.08);
    if (by === 0) {
        dgMirrorWorld(now);
        if (scoring) chalkBest(total); // chalked on the office scoreboard
        if (dg.challenge && p.visits.length === 1) {
            const ch = workers.get(dg.challenge.by);
            dartsChallenge.by = null; // settled here, not by a world throw
            if (ch) settleChallenge(ch, total, now);
            dg.msg =
                challengeVerdict(total, dg.challenge.target) === "beat"
                    ? "Challenge beaten! Now finish the game."
                    : "Challenge lost. Win the game to save face.";
            dg.challenge = null;
        }
    }
    p.visitStart = p.left;
    if (over) return dgGameOver(by, now);
    if (dg.mode === "count" && dg.players.every((q) => q.visits.length >= 8)) return dgGameOver(0, now);
    dg.visitDone = true;
    dg.busyUntil = performance.now() + 1100; // admire it, then pull the darts
    dgRender();
}
function dgGameOver(winner, now) {
    const me = dg.players[0],
        opp = dgOpp(),
        vs = dg.players.length > 1;
    dg.phase = "over";
    dg.busyUntil = 0;
    let line = "";
    if (dg.mode === "clock" || dg.mode === "count") {
        const k = dg.mode,
            prev = dg.stats.best[k],
            v = k === "clock" ? me.darts : me.left,
            better = !prev || (k === "clock" ? v < prev : v > prev);
        line = k === "clock" ? `Round the clock in ${v} darts` : `${v} in eight visits`;
        if (better) dg.stats.best[k] = v;
        if (better && prev) line += " - a new best!";
        dgCall(k === "clock" ? "BULL! DONE!" : "THAT'S YOUR LOT");
    } else {
        const p = dg.players[winner],
            out = dg.visit[dg.visit.length - 1],
            key = "out" + dg.mode,
            best = dg.stats.best[key];
        dgCall("GAME SHOT!");
        line = `${winner ? p.name : "You"} checked out on ${out ? out.hit.label : "a double"}`;
        if (!winner && (!best || me.darts < best)) {
            dg.stats.best[key] = me.darts;
            line += `, ${me.darts} dart${me.darts === 1 ? "" : "s"}${best ? " - a new best!" : ""}`;
        }
        if (vs) {
            dg.stats.won = (dg.stats.won || 0) + (winner ? 0 : 1);
            dg.stats.lost = (dg.stats.lost || 0) + (winner ? 1 : 0);
        }
        if (opp) {
            opp.emote = winner ? "star" : "bang";
            opp.emoteUntil = now + 3000;
            opp.dwellUntil = now + rnd(4000, 8000);
            say(
                opp,
                pick(
                    winner
                        ? ["game shot! tea's on you, {user}", "and that's how it's done", "same time tomorrow?"]
                        : ["well thrown, {user}", "beaten fair and square", "rematch. now."],
                    Math.random(),
                ),
                now,
            );
        }
        if (!winner) starBurst(DARTS.x, DARTS.y);
        floatText(DARTS.x, DARTS.y - 30, (winner ? p.name : USER_NAME) + " wins", "#ffd166");
        bell(winner ? 523 : 784, true, 0.07);
    }
    dg.msg = line;
    dgSave();
    dgRender();
}
// The user's last visit stays in the little board on the office wall.
function dgMirrorWorld(now) {
    const k = 9 / 170;
    playerDarts.n = 0;
    playerDarts.total = 0;
    for (const d of dg.visit.filter((v) => v.by === 0)) {
        const w = playerDarts.d[playerDarts.n++];
        w.x = Math.round(DARTS.x + clamp(d.x * k, -13, 13));
        w.y = Math.round(DARTS.y + clamp(d.y * k, -13, 13));
        w.t = 0;
        playerDarts.total += d.hit.score;
    }
    playerDarts.at = now;
}
// Between visits: pull the darts and pass the oche; a colleague throws on their own clock.
function dgStep(t) {
    if (dg.phase !== "play") return;
    const now = tnow();
    if (dg.players.length > 1) {
        const opp = dgOpp(),
            why = dgGone(opp);
        if (why) {
            dg.phase = "over";
            dg.busyUntil = 0;
            dg.msg = `${dg.players[1].name} ${why}. Game abandoned.`;
            dgCall("GAME ABANDONED");
            dgRender();
            return;
        }
        opp.dwellUntil = Math.max(opp.dwellUntil || 0, now + 5000); // stays at the board for the game
        if (dg.turn && opp.path.length) {
            dg.busyUntil = Math.max(dg.busyUntil, t + 300); // still walking to the oche
            return;
        }
    }
    if (!dg.busyUntil || t < dg.busyUntil) return;
    if (dg.visitDone) {
        dg.visit = [];
        dg.visitDone = false;
        dg.turn = (dg.turn + 1) % dg.players.length;
        dg.busyUntil = dg.turn ? t + 700 : 0;
        dgRender();
        return;
    }
    if (dg.turn) {
        const p = dg.players[1],
            aim = dartAim(aiTarget(p.left, 3 - dg.visit.length)),
            s = dgSkill(p.id);
        dg.busyUntil = t + 750;
        dgLand(aim.x + gauss() * s, aim.y + gauss() * s, 1, now);
    }
}

// ================================================================ sound (only when the Sound button is on)
function dartThunk(vol) {
    const a = audio();
    if (!a) return;
    const o = a.createOscillator(),
        g = a.createGain(),
        t0 = a.currentTime;
    o.type = "triangle";
    o.frequency.setValueAtTime(190, t0);
    o.frequency.exponentialRampToValueAtTime(70, t0 + 0.08);
    g.gain.setValueAtTime(0.0001, t0);
    g.gain.exponentialRampToValueAtTime(0.18 * vol, t0 + 0.004);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.12);
    o.connect(g).connect(a.destination);
    o.start(t0);
    o.stop(t0 + 0.15);
}

// ================================================================ drawing
// Pixel art like the rest of the office: the board is drawn once, per pixel, at 288px and upscaled nearest-neighbour.
const DG_PX = 288,
    DG_K = 108 / 170; // px per mm
const dgEl = document.getElementById("darts"),
    dgCanvas = document.getElementById("darts-board"),
    dgSide = document.getElementById("darts-side"),
    dgCtx = dgCanvas.getContext("2d");
dgCanvas.width = dgCanvas.height = DG_PX;
let dgBoard = null;
function dgBuildBoard() {
    const c = document.createElement("canvas");
    c.width = c.height = DG_PX;
    const g = c.getContext("2d"),
        img = g.createImageData(DG_PX, DG_PX),
        h = DG_PX / 2,
        hex = (s) => [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16)),
        SEGS = [20, 1, 18, 4, 13, 6, 10, 15, 2, 17, 3, 19, 7, 16, 8, 11, 14, 9, 12, 5];
    const C = {
        wall: hex("#22301f"),
        wall2: hex("#1d2a1b"),
        rim: hex("#141210"),
        ring: hex("#2a2622"),
        black: hex("#1c1a1a"),
        cream: hex("#efdcb4"),
        red: hex("#c8322b"),
        green: hex("#238a4e"),
        wire: hex("#9aa0a8"),
    };
    for (let py = 0; py < DG_PX; py++)
        for (let px = 0; px < DG_PX; px++) {
            const x = (px + 0.5 - h) / DG_K,
                y = (py + 0.5 - h) / DG_K,
                d = Math.hypot(x, y);
            let col;
            if (d > 228) col = ((px >> 3) + (py >> 4)) % 2 ? C.wall : C.wall2; // a panelled pub wall
            else if (d > 222) col = C.rim;
            else if (d > 170) col = C.ring;
            else {
                const hit = dartAt(x, y),
                    i = SEGS.indexOf(hit.n),
                    a = ((Math.atan2(x, -y) * 180) / Math.PI + 369) % 360,
                    edge = Math.min(a % 18, 18 - (a % 18)) * (Math.PI / 180) * d * DG_K < 0.5,
                    ring = [15.9, 99, 107, 162].some((r) => Math.abs(d - r) * DG_K < 0.5);
                if (hit.n === 25) col = hit.m === 2 ? C.red : C.green;
                else if (hit.m > 1) col = i % 2 ? C.green : C.red;
                else col = i % 2 ? C.cream : C.black;
                if ((edge && d > 15.9) || ring) col = C.wire;
            }
            const o = (py * DG_PX + px) * 4;
            img.data[o] = col[0];
            img.data[o + 1] = col[1];
            img.data[o + 2] = col[2];
            img.data[o + 3] = 255;
        }
    g.putImageData(img, 0, 0);
    g.font = '8px "Press Start 2P"';
    g.textAlign = "center";
    g.textBaseline = "middle";
    g.fillStyle = "#f4f6f8";
    SEGS.forEach((n, i) => {
        const a = (i * 18 * Math.PI) / 180,
            r = 196 * DG_K;
        g.fillText(String(n), Math.round(h + Math.sin(a) * r), Math.round(h - Math.cos(a) * r) + 1);
    });
    dgBoard = c;
}
const dgPx = (mm) => Math.round(DG_PX / 2 + mm * DG_K);
function dgDraw(t) {
    if (!dgBoard) dgBuildBoard();
    const g = dgCtx;
    g.imageSmoothingEnabled = false;
    g.drawImage(dgBoard, 0, 0);
    // darts in the board: a steel point, a shaft angled at the viewer and a flight in the thrower's colour
    for (const d of dg.visit) {
        const u = REDUCED ? 1 : clamp((t - d.t) / 160, 0, 1),
            x = dgPx(d.x),
            y = dgPx(d.y),
            col = d.by ? "#ff6b9a" : "#7ee0b5";
        if (u < 1) {
            g.fillStyle = col;
            g.fillRect(Math.round(lerp(DG_PX / 2 + (d.by ? 90 : -40), x, u)) - 2, Math.round(lerp(DG_PX + 20, y, u)) - 2, 5, 5);
            continue;
        }
        g.fillStyle = "#0d0b16";
        g.fillRect(x, y, 1, 1);
        g.fillStyle = "#b8bcc8";
        g.fillRect(x + 1, y - 2, 1, 2);
        g.fillStyle = "#3a3f4a";
        g.fillRect(x + 2, y - 4, 1, 2);
        g.fillRect(x + 3, y - 5, 1, 1);
        g.fillStyle = col;
        g.fillRect(x + 3, y - 8, 3, 3);
        g.fillRect(x + 4, y - 9, 1, 5);
        g.fillRect(x + 2, y - 7, 5, 1);
    }
    // the hand: a crosshair where the dart would go now, ringed by how far it could wander while held
    if (dg.phase === "play" && !dg.turn && !dg.busyUntil && dg.aim.on) {
        const amp = dgSwayAmp(dg.holding ? t - dg.holdFrom : 0),
            sw = dgSway(t, amp),
            x = dgPx(dg.aim.x + sw.x),
            y = dgPx(dg.aim.y + sw.y);
        g.fillStyle = "#0d0b16";
        g.fillRect(x - 5, y - 1, 11, 3);
        g.fillRect(x - 1, y - 5, 3, 11);
        g.fillStyle = dg.holding && amp < 6 ? "#7ee0b5" : dg.holding && amp > 16 ? "#ff8a7a" : "#fffaf0";
        g.fillRect(x - 4, y, 3, 1);
        g.fillRect(x + 2, y, 3, 1);
        g.fillRect(x, y - 4, 1, 3);
        g.fillRect(x, y + 2, 1, 3);
        if (dg.holding) {
            const r = Math.max(2, Math.round((amp + 5) * DG_K)),
                ax = dgPx(dg.aim.x),
                ay = dgPx(dg.aim.y);
            for (let i = 0; i < 24; i++) {
                const a = (i / 24) * Math.PI * 2;
                g.fillRect(Math.round(ax + Math.cos(a) * r), Math.round(ay + Math.sin(a) * r), 1, 1);
            }
        }
    }
    // the caller's shout
    const age = t - dg.callAt;
    if (dg.call && age < 1800) {
        const big = /180|GAME SHOT|BUST|TON/.test(dg.call) && dg.call.length < 18;
        g.font = (big ? 16 : 8) + 'px "Press Start 2P"';
        g.textAlign = "center";
        g.textBaseline = "middle";
        const y = Math.round(DG_PX / 2 - 4 - (REDUCED ? 0 : Math.min(6, age / 60)));
        g.globalAlpha = age > 1300 ? (1800 - age) / 500 : 1;
        g.fillStyle = "#0d0b16";
        for (const [ox, oy] of [[-1, 0], [1, 0], [0, -1], [0, 1], [1, 1]]) g.fillText(dg.call, DG_PX / 2 + ox, y + oy);
        g.fillStyle = dg.call === "BUST!" || dg.call === "NO SCORE" ? "#ff8a7a" : big ? "#ffd166" : "#fffaf0";
        g.fillText(dg.call, DG_PX / 2, y);
        g.globalAlpha = 1;
    }
}
function dgFrame(t) {
    if (!dg.open) return;
    dgStep(t);
    dgDraw(t);
    dg.raf = requestAnimationFrame(dgFrame);
}

// ================================================================ chalk scoreboard (HTML beside the board)
function dgRender() {
    if (!dg.open) return;
    const opp = dgOpp(),
        s = dg.stats,
        rec = (s.won || 0) + (s.lost || 0) ? `Against colleagues: won ${s.won || 0}, lost ${s.lost || 0}` : "";
    if (dg.phase === "menu") {
        const who = opp ? esc(whoOf(opp)) : null,
            lvl = opp ? ["sharp", "handy", "average", "a bit wild"][Math.min(3, Math.floor((dgSkill(opp.id) - 14) / 4.5))] : "";
        dgSide.innerHTML = `<h3>Darts</h3>
            ${
                dg.challenge
                    ? `<p class="dg-hi">${who} has thrown down a challenge: beat ${dg.challenge.target} with your first three.</p>`
                    : who
                      ? `<p>${who} is at the oche and up for a game (${lvl}).</p>`
                      : `<p>Nobody's free for a game right now. Have a practice.</p>`
            }
            <div class="dg-modes">
                <button data-dg="301">301${who ? " vs " + who : " solo"}</button>
                <button data-dg="501">501${who ? " vs " + who : " solo"}</button>
                <button data-dg="clock">Around the Clock${s.best.clock ? ` <i>best ${s.best.clock} darts</i>` : ""}</button>
                <button data-dg="count">Count-Up${s.best.count ? ` <i>best ${s.best.count}</i>` : ""}</button>
            </div>
            <p class="dg-help">Point to aim. Your hand sways: <b>hold</b> to steady it, <b>let go</b> to throw. Hold too long and your arm tires. 301 and 501 are double out.</p>
            ${rec ? `<p class="dg-rec">${esc(rec)}</p>` : ""}`;
        return;
    }
    const cols = dg.players
        .map((p, i) => {
            const on = dg.phase === "play" && dg.turn === i,
                mine = dg.turn === i ? dg.visit : [],
                big = dg.mode === "clock" ? (p.left === 25 ? "BULL" : p.left || "✓") : p.left,
                route = (dg.mode === "301" || dg.mode === "501") && on && checkoutRoute(p.left, 3 - mine.length),
                avg = p.darts ? ((p.scored / p.darts) * 3).toFixed(1) : "-",
                foot =
                    dg.mode === "clock"
                        ? `${p.darts} darts`
                        : dg.mode === "count"
                          ? `visit ${Math.min(8, p.visits.length + (on ? 1 : 0))}/8`
                          : `avg ${avg}`;
            return `<div class="dg-col${on ? " on" : ""}">
                <div class="dg-name">${esc(p.name)}</div>
                <div class="dg-big">${big}</div>
                <div class="dg-slots">${[0, 1, 2].map((k) => `<span>${mine[k] ? esc(mine[k].hit.label) : on ? "·" : ""}</span>`).join("")}</div>
                <div class="dg-out">${route ? "OUT: " + route.join(" ") : ""}</div>
                <ol class="dg-hist">${p.visits.slice(-6).map((v) => `<li>${v}</li>`).join("")}</ol>
                <div class="dg-avg">${foot}</div>
            </div>`;
        })
        .join("");
    const title = { 301: "301", 501: "501", clock: "Around the Clock", count: "Count-Up" }[dg.mode];
    dgSide.innerHTML = `<h3>${title}${dg.challenge ? ` <i>beat ${dg.challenge.target}</i>` : ""}</h3>
        <div class="dg-cols">${cols}</div>
        <p class="dg-msg">${esc(dg.msg)}</p>
        ${
            dg.phase === "over"
                ? `<div class="dg-modes"><button data-dg="${dg.mode}">Play again</button><button data-dg="menu">Change game</button></div>`
                : `<p class="dg-help">Hold to steady, let go to throw.</p>`
        }`;
}

// ================================================================ input
function dgAimAt(e) {
    const r = dgCanvas.getBoundingClientRect();
    dg.aim.x = (((e.clientX - r.left) / r.width) * DG_PX - DG_PX / 2) / DG_K;
    dg.aim.y = (((e.clientY - r.top) / r.height) * DG_PX - DG_PX / 2) / DG_K;
    dg.aim.on = true;
}
const dgMyTurn = () => dg.phase === "play" && !dg.turn && !dg.busyUntil;
dgCanvas.addEventListener("pointermove", dgAimAt);
dgCanvas.addEventListener("pointerleave", () => {
    dg.aim.on = false;
    dg.holding = false;
});
dgCanvas.addEventListener("pointerdown", (e) => {
    dgAimAt(e);
    if (!dgMyTurn()) return;
    dgCanvas.setPointerCapture(e.pointerId);
    dg.holding = true;
    dg.holdFrom = performance.now();
});
dgCanvas.addEventListener("pointerup", () => {
    if (!dg.holding) return;
    dg.holding = false;
    const t = performance.now();
    if (dgMyTurn()) dgPlayerThrow(t - dg.holdFrom, t);
});
dgEl.addEventListener("click", (e) => {
    const b = e.target.closest("[data-dg]");
    if (b) {
        if (b.dataset.dg === "menu") {
            dg.phase = "menu";
            dgRender();
        } else startDarts(b.dataset.dg);
    } else if (e.target.closest(".dg-close")) closeDarts();
});
