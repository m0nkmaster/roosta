// Office page. Pontoon at the kitchen dining table: click the table to sit down for a hand of cards against a
// free colleague, who pulls up a chair and banks. Stakes are chocolate coins at Christmas and matchsticks otherwise.
// World-only: nothing here touches the runner, and a banker called away to a real run abandons the hand.
// The rules (ptValue, ptRank, ptSettle, ptBankerDraws, ptCanStick, ptCanBuy, ptGone) are lifted into tests.

// ================================================================ rules
// A card is { r: 1-13, s: 0-3 }: ace low, picture cards worth ten. Suits: spades, hearts, diamonds, clubs.
// The best total a hand makes: an ace counts eleven when that doesn't bust it.
function ptValue(cards) {
    let t = 0,
        ace = false;
    for (const c of cards) {
        t += Math.min(10, c.r);
        if (c.r === 1) ace = true;
    }
    return ace && t + 10 <= 21 ? t + 10 : t;
}
// How a hand ranks: bust 0, a plain total 4-21, a five-card trick 90, pontoon (an ace and a ten-card in two) 100.
function ptRank(cards) {
    const v = ptValue(cards);
    if (v > 21) return 0;
    if (cards.length === 2 && v === 21) return 100;
    if (cards.length >= 5) return 90;
    return v;
}
// What the player wins (or loses, negative) on a stake. The banker wins ties; pontoon and a five-card trick pay
// double, and a banker's pontoon takes double from anyone without one.
function ptSettle(player, banker, stake) {
    const p = ptRank(player),
        b = ptRank(banker);
    if (!p) return -stake;
    if (p > b) return p >= 90 ? 2 * stake : stake;
    return b === 100 && p !== 100 ? -2 * stake : -stake;
}
// The banker draws to seventeen, and stops at five cards.
function ptBankerDraws(cards) {
    return ptValue(cards) < 17 && cards.length < 5;
}
// You may stick on fifteen or more.
function ptCanStick(cards) {
    return ptValue(cards) >= 15 && ptValue(cards) <= 21;
}
// Buying (a card for another stake) is allowed until you've twisted, while the hand is live and under five cards.
function ptCanBuy(hand, coins) {
    return !hand.twisted && hand.cards.length < 5 && ptValue(hand.cards) < 21 && coins >= hand.stake + hand.ante;
}
// Why a banker is no longer at the table, or null while they are. Only a real status change counts as a run.
function ptGone(w) {
    if (!w) return "has left the office";
    if (w.state === "working" || w.state === "queued") return "got called away to a run";
    if (w.state !== "resting") return "had to go";
    if (!(w.poi && w.poi.dine)) return "wandered off";
    return null;
}
const PT_SUITS = ["♠", "♥", "♦", "♣"],
    PT_RANKS = ["", "A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"];
function ptDeck() {
    const d = [];
    for (let s = 0; s < 4; s++) for (let r = 1; r <= 13; r++) d.push({ r, s });
    for (let i = d.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [d[i], d[j]] = [d[j], d[i]];
    }
    return d;
}

// ================================================================ game state
const PT_KEY = "office-pontoon-v1",
    PT_PURSE = 20;
const pt = {
    open: false,
    phase: "menu", // menu | play | banker | over
    deck: [],
    me: { cards: [], stake: 2, ante: 2, twisted: false },
    bank: [],
    shown: false, // the banker's cards turned over
    msg: "",
    result: 0,
    oppId: null,
    timer: 0,
    raf: 0,
    stats: { coins: PT_PURSE, hands: 0, won: 0, pontoons: 0, tricks: 0, best: PT_PURSE },
};
try {
    Object.assign(pt.stats, JSON.parse(localStorage.getItem(PT_KEY) || "{}"));
} catch {
    /* storage blocked: the purse lasts until reload */
}
function ptSave() {
    if (DEMO) return;
    try {
        localStorage.setItem(PT_KEY, JSON.stringify(pt.stats));
    } catch {
        /* ignore */
    }
}
const ptMoney = (n) => (XMAS ? `${n} chocolate coin${n === 1 ? "" : "s"}` : `${n} matchstick${n === 1 ? "" : "s"}`);
const ptOpp = () => pt.oppId && workers.get(pt.oppId);
const ptBanker = () => {
    const o = ptOpp();
    return o ? whoOf(o) : "The house";
};

// Who banks: a colleague already sat at the dining table, else the nearest free colleague, who pulls up a chair on
// the far side (facing the room). Nobody free means the house deals.
function pontoonBanker(now) {
    const ws = [...workers.values()],
        sat = ws.find((w) => w.state === "resting" && w.poi && w.poi.dine && !w.path.length && !w.errand);
    if (sat) return sat;
    const seats = POIS.filter((p) => p.dine && !p.taken).sort((a, b) => (a.face === "down" ? -1 : 0) - (b.face === "down" ? -1 : 0)),
        free = ws.filter(freeColleague);
    if (!seats.length || !free.length) return null;
    const spot = seats[0],
        far = (w) => Math.hypot(w.x - spot.x, w.y - spot.y),
        w = free.reduce((a, b) => (far(b) < far(a) ? b : a));
    inviteWorker(w, spot, "star", now);
    say(w, pick(["I'll bank, {user}", "deal me in!", "pontoon? go on then", "get the cards out"], Math.random()), now);
    return w;
}
function openPontoon(now) {
    if (typeof dg !== "undefined" && dg.open) closeDarts();
    if (ceefax.open) openCeefax(false);
    pt.open = true;
    ptEl.hidden = false;
    if (pt.phase === "menu" || pt.phase === "over") {
        const w = pontoonBanker(now);
        pt.oppId = w ? w.id : null;
        pt.phase = "menu";
    }
    ptRender();
    cancelAnimationFrame(pt.raf);
    pt.raf = requestAnimationFrame(ptFrame);
}
function closePontoon() {
    pt.open = false;
    ptEl.hidden = true;
    cancelAnimationFrame(pt.raf);
    clearTimeout(pt.timer);
    if (pt.phase === "play" || pt.phase === "banker") {
        pt.phase = "menu"; // walking away forfeits nothing: the hand is folded and the stake comes back
        pt.msg = "";
    }
}
function ptDeal(stake) {
    if (pt.phase === "play" || pt.phase === "banker") return;
    if (pt.stats.coins <= 0) {
        pt.stats.coins = PT_PURSE;
        pt.msg = `${ptBanker()} tops your purse back up to ${ptMoney(PT_PURSE)}.`;
    } else pt.msg = "";
    const ante = clamp(Math.round(stake) || 1, 1, Math.min(5, pt.stats.coins));
    pt.deck = ptDeck();
    pt.me = { cards: [pt.deck.pop(), pt.deck.pop()], stake: ante, ante, twisted: false };
    pt.bank = [pt.deck.pop(), pt.deck.pop()];
    pt.shown = false;
    pt.result = 0;
    pt.phase = "play";
    ptSnap();
    if (ptRank(pt.me.cards) === 100) {
        pt.msg = "PONTOON! The banker turns over…";
        return ptStick();
    }
    ptRender();
}
function ptTwist() {
    if (pt.phase !== "play" || pt.me.cards.length >= 5 || ptValue(pt.me.cards) >= 21) return;
    pt.me.twisted = true;
    ptDraw();
}
function ptBuy() {
    if (pt.phase !== "play" || !ptCanBuy(pt.me, pt.stats.coins)) return;
    pt.me.stake += pt.me.ante;
    ptDraw();
}
function ptDraw() {
    pt.me.cards.push(pt.deck.pop());
    ptSnap();
    const v = ptValue(pt.me.cards);
    if (v > 21) return ptFinish(`Bust on ${v}.`);
    if (pt.me.cards.length === 5) {
        pt.msg = "FIVE-CARD TRICK! The banker turns over…";
        return ptStick();
    }
    pt.msg = v === 21 ? "Twenty-one. Stick!" : "";
    ptRender();
}
function ptStick() {
    if (pt.phase !== "play") return;
    if (ptRank(pt.me.cards) < 90 && !ptCanStick(pt.me.cards)) return;
    pt.phase = "banker";
    pt.shown = true;
    ptRender();
    pt.timer = setTimeout(ptBankerTurn, REDUCED ? 300 : 900);
}
// The banker turns over and draws a card at a time, where the player can watch it land.
function ptBankerTurn() {
    if (pt.phase !== "banker") return;
    if (ptBankerDraws(pt.bank) && ptRank(pt.me.cards) > ptRank(pt.bank)) {
        pt.bank.push(pt.deck.pop());
        ptSnap();
        ptRender();
        pt.timer = setTimeout(ptBankerTurn, REDUCED ? 300 : 800);
        return;
    }
    const p = ptRank(pt.me.cards),
        b = ptRank(pt.bank);
    ptFinish(
        !b
            ? `${ptBanker()} bust on ${ptValue(pt.bank)}.`
            : b === 100
              ? `${ptBanker()} has pontoon.`
              : b === 90
                ? `${ptBanker()} made a five-card trick.`
                : p > b
                  ? `${ptBanker()} sticks on ${ptValue(pt.bank)}.`
                  : `${ptBanker()} ${ptValue(pt.bank) === ptValue(pt.me.cards) ? "ties on" : "has"} ${ptValue(pt.bank)}. ${ptValue(pt.bank) === ptValue(pt.me.cards) ? "Banker wins ties." : ""}`,
    );
}
function ptFinish(line) {
    const s = pt.stats,
        r = ptSettle(pt.me.cards, pt.bank, pt.me.stake),
        p = ptRank(pt.me.cards),
        now = tnow(),
        opp = ptOpp();
    clearTimeout(pt.timer);
    pt.shown = true;
    pt.phase = "over";
    pt.result = Math.max(-s.coins, r);
    s.coins += pt.result;
    s.hands++;
    if (r > 0) s.won++;
    if (r > 0 && p === 100) s.pontoons++;
    if (r > 0 && p === 90) s.tricks++;
    const record = s.coins > s.best;
    s.best = Math.max(s.best, s.coins);
    pt.msg = `${line} ${r > 0 ? "You win" : "You lose"} ${ptMoney(Math.abs(pt.result))}.${record ? " Your biggest purse yet!" : ""}`.trim();
    ptSave();
    const tx = DINING.x + 48,
        ty = DINING.y - 6;
    floatText(tx, ty, (r > 0 ? "+" : "") + pt.result, r > 0 ? "#ffd166" : "#ff8a7a");
    if (r > 0 && p >= 90) starBurst(tx, DINING.y + 20);
    if (opp) {
        opp.emote = r > 0 ? "bang" : "star";
        opp.emoteUntil = now + 2600;
        opp.dwellUntil = now + rnd(6000, 10000);
        const lines =
            r > 0
                ? p === 100
                    ? ["pontoon?! jammy, {user}", "not again!", "who shuffled this?"]
                    : ["fair play, {user}", "the cards hate me", "pay the lady… er, you"]
                : ptRank(pt.me.cards) === 0
                  ? ["bust! cheers, {user}", "greedy, greedy", "I'll take that"]
                  : ["banker wins!", "read you like a book", "another hand?"];
        say(opp, pick(lines, Math.random()), now);
    }
    bell(r > 0 ? 784 : 392, true, 0.05);
    ptRender();
}
function ptFrame() {
    if (!pt.open) return;
    const opp = ptOpp();
    if (pt.oppId) {
        const why = ptGone(opp);
        if (why && !(opp && opp.path.length && opp.state === "resting")) {
            if (pt.phase === "play" || pt.phase === "banker") {
                clearTimeout(pt.timer);
                pt.phase = "over";
                pt.result = 0;
                pt.shown = true;
                pt.msg = `${opp ? whoOf(opp) : "Your banker"} ${why}. Hand abandoned, stakes back.`;
            }
            pt.oppId = null;
            ptRender();
        } else if (opp) opp.dwellUntil = Math.max(opp.dwellUntil || 0, tnow() + 6000); // stays at the table while you play
    }
    pt.raf = requestAnimationFrame(ptFrame);
}

// ================================================================ sound (only when the Sound button is on)
function ptSnap() {
    const a = audio();
    if (!a) return;
    const n = Math.floor(a.sampleRate * 0.05),
        buf = a.createBuffer(1, n, a.sampleRate),
        d = buf.getChannelData(0);
    for (let i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 3);
    const s = a.createBufferSource(),
        g = a.createGain(),
        f = a.createBiquadFilter();
    f.type = "highpass";
    f.frequency.value = 1800;
    g.gain.value = 0.12;
    s.buffer = buf;
    s.connect(f).connect(g).connect(a.destination);
    s.start();
}

// ================================================================ the table in the scene
// While a hand is on, the deck and both hands sit on the dining table as little pixel cards.
function drawPontoonTable() {
    if (!pt.open || pt.phase === "menu") return;
    const x0 = DINING.x,
        y0 = DINING.y;
    const card = (x, y, c, up) => {
        ctx.fillStyle = "#0d0b16";
        ctx.fillRect(x - 1, y - 1, 6, 8);
        ctx.fillStyle = up ? "#f4f1e8" : "#b8323c";
        ctx.fillRect(x, y, 4, 6);
        if (up) {
            ctx.fillStyle = c.s === 1 || c.s === 2 ? "#d12c3a" : "#1b1830";
            ctx.fillRect(x + 1, y + 2, 2, 2);
        } else {
            ctx.fillStyle = "#e8c27a";
            ctx.fillRect(x + 1, y + 1, 2, 4);
        }
    };
    for (let i = 0; i < 3; i++) card(x0 + 14, y0 + 13 - i, null, false); // the deck
    pt.bank.forEach((c, i) => card(x0 + 40 + i * 5, y0 + 10, c, pt.shown));
    pt.me.cards.forEach((c, i) => card(x0 + 40 + i * 5, y0 + 24, c, true));
}
const hitDining = (p) => p.x >= DINING.x + 2 && p.x <= DINING.x + 94 && p.y >= DINING.y + 4 && p.y <= DINING.y + 40;

// ================================================================ the card table (HTML)
const ptEl = document.getElementById("pontoon"),
    ptSide = document.getElementById("pontoon-side"),
    ptFelt = document.getElementById("pontoon-felt");
const ptCardHtml = (c, up, k) =>
    up
        ? `<span class="pt-card${c.s === 1 || c.s === 2 ? " red" : ""}" style="--k:${k}" aria-label="${PT_RANKS[c.r]} of ${["spades", "hearts", "diamonds", "clubs"][c.s]}"><b>${PT_RANKS[c.r]}</b><i>${PT_SUITS[c.s]}</i><b class="pt-rot">${PT_RANKS[c.r]}</b></span>`
        : `<span class="pt-card back" style="--k:${k}" aria-label="face down"></span>`;
function ptRender() {
    if (!pt.open) return;
    const s = pt.stats,
        opp = ptOpp(),
        who = esc(ptBanker()),
        seated = !opp || !opp.path.length,
        mv = ptValue(pt.me.cards),
        bv = ptValue(pt.bank),
        label = (cards, v) => (ptRank(cards) === 100 ? "PONTOON" : !ptRank(cards) ? `BUST ${v}` : cards.length >= 5 ? "5-CARD TRICK" : String(v));
    const hand = (cards, up) => cards.map((c, k) => ptCardHtml(c, up, k)).join("");
    ptFelt.innerHTML =
        pt.phase === "menu"
            ? `<div class="pt-hand pt-bank"><span class="pt-card back"></span><span class="pt-card back"></span><span class="pt-card back"></span></div><div class="pt-mid">${seated ? "" : `${who} is pulling up a chair…`}</div>`
            : `<div class="pt-who">${who}${pt.shown ? ` · ${label(pt.bank, bv)}` : ""}</div>
               <div class="pt-hand pt-bank">${hand(pt.bank, pt.shown)}</div>
               <div class="pt-mid">${pt.phase === "over" ? (pt.result > 0 ? `<span class="pt-win">+${pt.result}</span>` : pt.result < 0 ? `<span class="pt-lose">${pt.result}</span>` : "") : `stake ${pt.me.stake}`}</div>
               <div class="pt-hand pt-me">${hand(pt.me.cards, true)}</div>
               <div class="pt-who">${esc(USER_NAME)} · ${label(pt.me.cards, mv)}</div>`;
    const purse = `<p class="pt-purse">Purse: <b>${ptMoney(s.coins)}</b></p>`,
        rec = s.hands ? `<p class="pt-rec">Hands ${s.hands} · won ${s.won} · pontoons ${s.pontoons} · tricks ${s.tricks} · biggest purse ${s.best}</p>` : "",
        stakes = [1, 2, 3, 5]
            .filter((n) => n <= Math.max(1, s.coins) || s.coins <= 0)
            .map((n) => `<button data-pt="deal" data-k="${n}"${seated ? "" : " disabled"}>Deal · stake ${n}</button>`)
            .join("");
    if (pt.phase === "menu" || pt.phase === "over") {
        ptSide.innerHTML = `<h3>Pontoon</h3>
            ${pt.phase === "menu" ? `<p class="pt-hi">${opp ? `${who} is banking${seated ? "." : ", once they've sat down."}` : "Nobody's free to bank, so the house deals."}</p>` : `<p class="pt-hi">${esc(pt.msg)}</p>`}
            ${purse}
            <div class="pt-acts">${stakes}</div>
            <p class="pt-help">Get closer to 21 than the banker without going over. Stick on 15 or more. <b>Twist</b> for a free card, or <b>buy</b> one for another stake (not after twisting). Pontoon (ace and a ten-card) and a five-card trick pay double. The banker wins ties.</p>
            ${rec}`;
        return;
    }
    const can = pt.phase === "play",
        twist = can && pt.me.cards.length < 5 && mv < 21,
        buy = can && ptCanBuy(pt.me, s.coins),
        stick = can && ptCanStick(pt.me.cards);
    ptSide.innerHTML = `<h3>Pontoon <i>stake ${pt.me.stake}</i></h3>
        <p class="pt-hi">${esc(pt.msg || (pt.phase === "banker" ? `${ptBanker()} is playing…` : mv < 15 ? `You have ${mv}. You need 15 to stick.` : `You have ${mv}.`))}</p>
        ${purse}
        <div class="pt-acts">
            <button data-pt="twist"${twist ? "" : " disabled"}><kbd>T</kbd> Twist</button>
            <button data-pt="buy"${buy ? "" : " disabled"}><kbd>B</kbd> Buy for ${pt.me.ante}</button>
            <button data-pt="stick"${stick ? "" : " disabled"}><kbd>S</kbd> Stick</button>
        </div>
        <p class="pt-help">Stick on 15 or more. Buying adds ${pt.me.ante} to your stake; once you twist you can only twist. Pontoon and a five-card trick pay double, and the banker wins ties.</p>
        ${rec}`;
}
ptEl.addEventListener("click", (e) => {
    const b = e.target.closest("[data-pt]");
    if (b && !b.disabled) {
        const a = b.dataset.pt;
        if (a === "deal") ptDeal(Number(b.dataset.k));
        else if (a === "twist") ptTwist();
        else if (a === "buy") ptBuy();
        else if (a === "stick") ptStick();
    } else if (e.target.closest(".pt-close")) closePontoon();
});
// keys while the table is open: T twist, B buy, S stick, D or Enter deals again at the last stake
function pontoonKey(e) {
    if (!pt.open) return false;
    const k = e.key.toLowerCase();
    if (k === "t") ptTwist();
    else if (k === "b") ptBuy();
    else if (k === "s") ptStick();
    else if ((k === "d" || k === "enter") && pt.phase !== "play" && pt.phase !== "banker") {
        if (!ptOpp() || !ptOpp().path.length) ptDeal(pt.me.ante);
    } else return false;
    e.preventDefault();
    return true;
}
