"""What to say about a game, the way a good coach ends a review: one habit to fix, at most two more after it, and a
note on every death that goes back to the decision before it. The situations come from reads.py; here is what to say.

A habit needs the same thing more than once. If nothing repeated, the costliest single moment is shown as just that.
What can't be seen (where people stood, what your team said) is never claimed. Advice taken from someone names them:
all of it was read in December 2026 from public reviews, in our own words. Numbers about other players:
  COUNTERWATCH  ranked matches of its users, 5v5. counterwatch.gg, "Teams that get picked first more often still win
                55%" (22 Dec 2026, 66,206 matches) and "Is it really a tank diff" (14 Oct 2026, 258,440 matches)
These are averages of others, seen together, not proof that one causes the other.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field

from . import reads
from .match import ULT_WINDOW

COUNTERWATCH = "Counterwatch, ranked 5v5 matches"
MOST = 3                       # things to work on in one game
ENOUGH = 150.0                 # seconds alive before a game can be judged


@dataclass
class Say:
    """What a coach says about one kind of read. The title is for a habit, `once` for a single time."""
    title: str
    once: str
    why: str
    do: str
    drill: str
    lead: str                   # the end of the sentence at the top of the review
    source: str = ""
    position: bool = False      # it's about where you stood


SAY = {
    "won": Say(
        "You keep pushing fights you've already won", "Died in a won fight",
        "Two up, the other team can only get back in through you. A death here gives them that, and they come back "
        "against a team that's no longer complete.",
        "Use the lead for a better angle while they're down, then be back at your own distance before they return: "
        "about 20 seconds after the first of them fell. If you're hurt, heal first. The fight doesn't need you at "
        "40 health.",
        "Two up and hurt: heal first, then hunt.",
        "Most of the damage was done after the fights were won.", "WizardHyeong, reviewing his own games, 2024", True),
    "unused": Say(
        "You decide to leave too late", "The way out was still there",
        "It's rarely the last shot that kills you. It's the seconds before it, when you still hoped to win the duel. "
        "Scoped in, you also give up most of your movement.",
        "Treat the first hit from someone close as the signal: unscope, leave with your way out, and look for a new "
        "angle from there. One more shot is only right if it kills.",
        "First hit from someone close: leave now, shoot from the next spot.",
        "You had time to leave more often than you used it.", "nVesko, Widowmaker review, 2026", True),
    "spent": Say(
        "Your way out is gone before you need it", "The way out was already used",
        "Used to get somewhere, it isn't there for the seconds in which they come for you.",
        "Walk to your angle and keep it for leaving. If you had to use it to get there, play the first ten seconds "
        "as if you had no escape: next to cover, one shot, back.",
        "Walk in, grapple out.",
        "Your way out was gone when you needed it.", "Spilo, Widowmaker coaching, 2022", True),
    "line": Say(
        "You stay on the same line too long", "Same line for too long",
        "After a shot or two they know where you are, and the next one to look down that line shoots first.",
        "One or two shots, then show up somewhere else, even if it's only the other side of the same wall. Stay only "
        "while they avoid the line and nobody hits you: then you're holding space without shooting.",
        "Two shots from a spot, then a new one.",
        "You kept looking down lines they already knew.", "ioStux and WizardHyeong, sniper reviews, 2020 and 2024", True),
    "side": Say(
        "You get hit from where you aren't looking", "Hit from the side",
        "The first shots come for free when you don't see who fires them. It usually means your spot is open to more "
        "than the one line you're watching.",
        "Pick spots where one line is open and the others are closed by a wall. Between two shots, unscope and look "
        "at the way someone would come for you.",
        "Every time you unscope, look at the way in behind you.",
        "Too many first hits came from where you weren't looking.", "", True),
    "cross": Say(
        "You stand where several of them can see you", "Hit from several sides",
        "With hits from three sides no cover works, and no healer keeps you up.",
        "You want to see one or two of them, not all five. Take the angle from further back or further to the side, "
        "where a wall cuts off the rest of their team.",
        "If you can see their whole team, step back behind a corner.",
        "You were open to too many of them at once.", "", True),
    "low": Say(
        "You fight on when you're nearly dead", "Fought on under half health",
        "Under half health any hit can end you, so you're the one who can't take a duel.",
        "Heal up behind cover first and come back at full health. You lose a few seconds instead of the whole walk "
        "back.",
        "Under half: next shot only after a heal.",
        "Several deaths started long before the last hit."),
    "lost": Say(
        "You stay in fights that are gone", "Stayed in a lost fight",
        "Two down, the next kill is yours only about one time in five. A late death is the real cost: your team "
        "waits for you, or starts the next fight without you.",
        "At the second death add distance at once. You can go on shooting from far away, but only where nobody can "
        "reach you, and then meet your team. If you can't get away, take someone with you instead of running across "
        "the open.",
        "Second death on our side: distance first, then shoot.",
        "The late deaths cost more than the fights did.", COUNTERWATCH),
    "alone": Say(
        "You show up before your team does", "First to fall, alone",
        "With both teams complete, everyone on their side is free to look at you, and nobody on yours is close enough "
        "to trade you.",
        "Be at your spot early, but show yourself when your tank or someone else takes their attention. The same "
        "peek is then twice as safe.",
        "First peek only after someone else has their attention.",
        "You were open before your team was in the fight.", "ioStux, Widowmaker review, 2020", True),
    "trickle": Say(
        "You come back into fights that are over", "Back in too early",
        "One at a time you're always outnumbered, and each of these deaths moves your team's next real fight further "
        "away. Teams that got their players back together faster won 71% of matches.",
        "Look at the counter when you respawn. Two or more down means that fight is over: take your time, and set up "
        "the angle for the next one.",
        "Before the last corner: count your team.",
        "You came back into fights that were already over.", COUNTERWATCH),
    "idle": Say(
        "You don't use the pick you just got", "No shot after your pick",
        "A first pick is worth most for about 20 seconds. In that time the team that's up gets about two of three "
        "next kills, and by half a minute it's even again.",
        "Move the moment it drops: to a wider angle that would have been too dangerous a second ago. You can afford "
        "the risk now, even a trade keeps you level.",
        "Pick, then move, then the next shot within five seconds.",
        "Your picks weren't turned into won fights.", "ioStux, Widowmaker review, 2020, and Counterwatch, 5v5", True),
    "quiet": Say(
        "Long gaps without a shot", "A long gap without a shot",
        "A coach counts tries, not accuracy: a second to aim and shoot, two to move, so one try every three or four "
        "seconds. A long gap is several shots you never took.",
        "If nothing shows up on your line within about four seconds, change the line. Take the body shot when there's "
        "no head.",
        "Four seconds without a target: move.",
        "You had fewer tries than the fights allowed.", "Spilo Coaching, Grandmaster Widowmaker, 2026", True),
    "over": Say(
        "Your ultimates go into fights you've already won", "Ultimate in a won fight",
        "Two up you win most of these anyway, so it buys a few seconds and costs you the next fight.",
        "Keep it, clean up with your normal shots, which charge it further, and open the next fight with it.",
        "Two up: keep it.",
        "Your ultimates went into fights you'd already won.", "Spilo, Winston review, 2025"),
    "late": Say(
        "Your ultimates come too late", "Ultimate from behind",
        "An ultimate changes an even fight most. Two or more down, there's nobody left to use the room it makes.",
        "Go back to the last moment the fight was even: that was the time. Once you're two down, keeping it is right.",
        "Even fight and it's ready: decide now, not later.",
        "Your ultimates came after the fight was decided.", "ioStux, ultimate economy, 2023"),
    "kept": Say(
        "Lost fights with your ultimate ready", "A lost fight with it ready",
        "Holding it isn't wrong in itself. But this was a fight your team lost from an even start, and by its end the "
        "ultimate could already have been charging again.",
        "When it's ready, choose the fight for it before that fight starts, and use it early in it, while both teams "
        "are still complete.",
        "Ready: name the fight you'll open with it.",
        "Your ultimate missed the fights that needed it.", "ioStux, ultimate economy, 2023"),
    "sight": Say(
        "Infra-Sight runs before you're set up", "Infra-Sight without shots",
        "It lasts 15 seconds. Every second you spend getting to your angle is one in which they're visible and safe.",
        "Get to the angle first, use it as they commit, and open wider than usual: you know where everyone is.",
        "Angle first, then Infra-Sight.",
        "Infra-Sight ran without enough shots.", "ioStux and starisfilth, Widowmaker reviews, 2020 and 2021", True),
}


@dataclass
class Finding:
    key: str
    title: str
    seen: str                   # what happened, with numbers
    why: str = ""               # why it matters
    do: str = ""                # what to do instead
    drill: str = ""             # one rule for the next games
    source: str = ""
    weight: float = 0.0
    good: bool = False
    moments: list = field(default_factory=list)  # [(seconds, words[, seconds of the decision before it])]
    killer: int = -1            # whose picture goes with it

    def to_dict(self) -> dict:
        return asdict(self)


def times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def many(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def findings(m: dict, hero_at=lambda t: "") -> list[Finding]:
    """m: match.Match as a dict."""
    out = _habits(m, hero_at)
    once = [r for r in reads.of_play(m, hero_at) if r.key not in {f.key for f in out}]
    if once and out:  # one play worth a look, after the habits
        f = _single(max(once, key=lambda r: r.cost))
        f.weight = min(f.weight, .9 * min(x.weight for x in out))
        out.append(f)
    out += [f for rule in (_again, _good_opening, _good_trades, _good_fights, _good_ults, _good_life) if (f := rule(m, hero_at))]
    return sorted(out, key=lambda f: -f.weight)


def _habits(m: dict, hero_at) -> list[Finding]:
    by = {}
    for r in reads.all_of(m, hero_at):
        by.setdefault(r.key, []).append(r)
    return [_habit(k, rs, len(m["deaths"])) for k, rs in by.items() if len(rs) >= 2] or \
        [_single(max((r for rs in by.values() for r in rs), key=lambda r: r.cost))] if by else []


ABOUT_DEATHS = ("won", "unused", "spent", "line", "side", "cross", "low", "lost", "alone", "trickle")


def _habit(k: str, rs: list, deaths: int) -> Finding:
    s, worst = SAY[k], max(rs, key=lambda r: r.cost)
    count = f"{len(rs)} of {many(deaths, 'death')}." if k in ABOUT_DEATHS else f"{times(len(rs)).capitalize()} in this game."
    return Finding(k, s.title, f"{count} The clearest one: {worst.seen[0].lower() + worst.seen[1:] if worst.seen.startswith(('You', 'This', 'The ', 'At ')) else worst.seen}",
                   s.why, s.do, s.drill, s.source, weight=sum(r.cost for r in rs) + .1 * len(rs),
                   moments=[(r.t, r.words, round(r.fix_at, 1)) for r in sorted(rs, key=lambda r: r.t)])


def _single(r) -> Finding:
    s = SAY[r.key]
    return Finding(r.key, s.once, r.seen + " It happened once, so it isn't a habit yet.", s.why, s.do, s.drill, s.source,
                   weight=r.cost, moments=[(r.t, r.words, round(r.fix_at, 1))])


def pick(found: list[Finding]) -> tuple[list[Finding], list[Finding]]:
    """(to work on, went well). The same deaths aren't used for a second point."""
    work, said = [], set()
    for f in (f for f in found if not f.good):
        about = {round(x[0]) for x in f.moments}
        if work and about and len(about & said) > .6 * len(about):
            continue
        work.append(f)
        said |= about
        if len(work) == MOST:
            break
    return work, [f for f in found if f.good][:3]


def calls(m: dict, hero_at=lambda t: "") -> list[dict]:
    """The coach's note on every death, in order."""
    out, told = [], set()
    for d in m["deaths"]:
        rs = reads.of_death(d, hero_at(d["t"]))
        note = {"t": d["t"], "fix_at": round(max(0.0, d["t"] - 5), 1), "key": "", "score": reads.score_of(d), "do": "",
                "good": False, "killer": d.get("killer", -1)}
        if rs:
            r = rs[0]
            # a second read is only worth a sentence when it isn't about the same thing
            more = next((x.seen for x in rs[1:] if not {x.key, r.key} <= {"unused", "side"}), "")
            note.update(key=r.key, title=SAY[r.key].once, seen=f"{r.seen} {more}".strip(), fix_at=round(r.fix_at, 1),
                        do=SAY[r.key].drill if r.key in told else SAY[r.key].do)  # the second time, the rule is enough
            told.add(r.key)
        elif reads.good_trade(d):
            note.update(key="trade", good=True, title="A fair trade",
                        seen="You went one for one here. " + ("An enemy fell right after you." if d.get("traded") else
                             f"You got a kill {d['since_kill']:.0f} seconds before you fell."),
                        do="Nothing to fix. For a hero who kills in one shot this is a good deal, most of all when your "
                           "team is behind.")
        elif d.get("overtime"):
            note.update(key="overtime", good=True, title="Overtime, all in", seen="This was overtime, so leaving would "
                        "have given the point away. Staying was right.",
                        do="In the last fight, spend everything you have before you fall.")
        else:
            fast = d.get("burst")
            note.update(title="Gone in an instant" if fast else "No clear mistake", seen=(
                "You went from healthy to dead in about a second, and nothing before it gave it away on your display." if fast
                else "The display shows no clear mistake here.") + " Watch where they stood before the first hit: could "
                "you have known?")
        out.append(note)
    return out


# ---- to work on, besides the reads ----------------------------------------
def _again(m, _h):
    who = Counter(d["killer"] for d in m["deaths"] if d["killer"] >= 0)
    if not who:
        return None
    k, n = who.most_common(1)[0]
    if n < 3 or n < .4 * len(m["deaths"]):
        return None
    bad = [d for d in m["deaths"] if d["killer"] == k]
    return Finding(
        "again", "The same enemy hero keeps killing you",
        f"{n} of your {len(m['deaths'])} deaths were to the same hero, shown here.",
        "Someone who has found a way to reach you will use it until something changes. Heroes who dive do it in "
        "turns: right after a try they have nothing left, and that's your time.",
        "Play far from your last spot while their jump is ready, and take your risks right after they've used it. "
        "Before each fight, find out where they are first.",
        "Know where they are before the first shot.", "Spilo Coaching, 2025, and Spilo, 2023",
        weight=1.5 * n, moments=[(d["t"], "Killed by them") for d in bad], killer=k)


# ---- went well ------------------------------------------------------------
def _good_opening(m, _h):
    good = [f for f in m["fights"] if f["you_first"]]
    if len(good) < 2:
        return None
    won = sum(f["result"] == "won" for f in good)
    return Finding("g_first", "You open fights",
                   f"You got the first kill in {many(len(good), 'fight')}, and your team won {won} of them.",
                   good=True, weight=2.0 * len(good), moments=[(f["start"], "Your opening kill") for f in good])


def _good_trades(m, _h):
    good = [d for d in m["deaths"] if reads.good_trade(d)]
    if len(good) < 2:
        return None
    return Finding("g_trade", "You didn't die for free",
                   f"{len(good)} of {many(len(m['deaths']), 'death')} came with a kill for your side. That's a fair deal.",
                   good=True, weight=1.0 * len(good), moments=[(d["t"], "Traded") for d in good])


def _good_fights(m, _h):
    real = [f for f in m["fights"] if f["lost"] + f["won_"] >= 2]
    turned = [f for f in real if f["first"] == "us" and f["result"] == "won" and f["kills"]]
    if not turned:
        return None
    return Finding("g_turned", "You turned fights around",
                   f"{times(len(turned)).capitalize()} your team lost the first player and still won, with "
                   f"{many(sum(f['kills'] for f in turned), 'final blow')} from you.",
                   good=True, weight=1.8 * len(turned), moments=[(f["start"], "Turned around") for f in turned])


def _good_ults(m, _h):
    good = [u for u in m["ults"] if u["used"] is not None and u["kills"] >= 2]
    if not good:
        return None
    return Finding("g_ult", "Your ultimates got kills",
                   f"{times(len(good)).capitalize()} you had two or more final blows within {ULT_WINDOW:.0f} seconds "
                   "of using it.",
                   good=True, weight=1.5 * len(good), moments=[(u["used"], many(u["kills"], "final blow")) for u in good])


def _good_life(m, _h):
    if m["alive"] < 300 or per_ten(len(m["deaths"]), m["alive"]) > 4.5:
        return None
    return Finding("g_alive", "You stayed alive",
                   f"{many(len(m['deaths']), 'death')} in {m['alive'] / 60:.0f} minutes alive. In ranked games the team "
                   "with fewer deaths wins 89% of matches.", source=COUNTERWATCH, good=True, weight=1.4)


# ---- a clip ---------------------------------------------------------------
def clip_notes(m: dict, aim: list[dict], hero_at=lambda t: "") -> list[Finding]:
    """A clip is one play, so here one time is enough, and it's said as what happened, not as a habit."""
    out = []
    for d in m["deaths"]:
        rs = reads.of_death(d, hero_at(d["t"]))
        for n, r in enumerate(rs[:2]):
            say = SAY[r.key]
            out.append(Finding("c_" + r.key, say.once, r.seen, say.why, say.do, say.drill, say.source, weight=5 - n,
                               moments=[(r.t, r.words, round(r.fix_at, 1))]))
        if reads.good_trade(d):
            out.append(Finding("c_trade", "A fair trade", "Your death came with a kill for your side.", good=True,
                               weight=1, moments=[(d["t"], "Your death")]))
    over = [s for s in aim if s["kind"] == "over"]
    if over:
        far = max(over, key=lambda s: s["off"])
        out.append(Finding("c_over", "Flicks that went too far",
                           f"{times(len(over)).capitalize()} your aim went past where you fired and came back, "
                           f"{far['off']:.1f}° at most.", "",
                           "Slow down just before the target. Whether it's a habit shows under Aim, over many clips.",
                           weight=2, moments=[(s["t"], f"{s['off']:.1f}° too far") for s in over]))
    kills = m["kills"]
    if len(kills) >= 2:
        out.append(Finding("c_kills", f"{many(len(kills), 'final blow')} in {kills[-1] - kills[0]:.0f} seconds",
                           f"The longest wait between two of them was {max(b - a for a, b in zip(kills, kills[1:])):.1f} "
                           "seconds.", good=True, weight=3, moments=[(t, "Final blow") for t in kills]))
    clean = [s for s in aim if s["kind"] == "clean" and s["kill"] and s["size"] >= 5]
    if clean:
        best = max(clean, key=lambda s: s["size"])
        out.append(Finding("c_flick", "Your best flick", f"{best['size']:.0f}° in one movement, and it killed.",
                           good=True, weight=2, moments=[(best["t"], "Your best flick")]))
    return sorted(out, key=lambda f: -f.weight)


# ---- figures --------------------------------------------------------------
def per_ten(n: float, alive: float) -> float:
    return round(n * 600 / alive, 1) if alive else 0.0


def figures(m: dict) -> dict:
    real = [f for f in m["fights"] if f["lost"] + f["won_"] >= 2]
    used = [u for u in m["ults"] if u["used"] is not None]
    known = m["read"].get("alive", 0) >= .5
    return {"kills": len(m["kills"]), "deaths": len(m["deaths"]), "alive": m["alive"],
            "kills10": per_ten(len(m["kills"]), m["alive"]), "deaths10": per_ten(len(m["deaths"]), m["alive"]),
            "fights": len(real) if known else None, "won": sum(f["result"] == "won" for f in real) if known else None,
            "lost": sum(f["result"] == "lost" for f in real) if known else None,
            "first_kills": sum(f["you_first"] for f in m["fights"]) if known else None,
            "first_deaths": sum(d["first"] for d in m["deaths"]) if known else None,
            "traded": sum(d["traded"] for d in m["deaths"]) if known else None,
            "ults": len(used), "ult_kills": sum(u["kills"] for u in used)}


def verdict(m: dict, work: list[Finding], good: list[Finding]) -> str:
    """One line for the top of the review."""
    if m["alive"] < ENOUGH:
        return "Too short to judge as a game. Here's what could be seen."
    if m["read"].get("health", 0) < .15:
        return "Your display could only be read for a small part of this recording, so take this with care."
    if not work:
        return "Nothing stands out as a repeated mistake in this one. Look at your aim, and at a harder game."
    n = len(m["deaths"])
    lead = "One enemy hero had your number." if work[0].key == "again" else SAY[work[0].key].lead
    if not n:
        return lead
    fair = sum(reads.good_trade(d) for d in m["deaths"])
    return f"{many(n, 'death')} in {m['alive'] / 60:.0f} minutes alive" + ((f", {fair} of them fair trades" if fair > 1 else ", one of them a fair trade" if fair else "")) + f". {lead}"


def clip_verdict(m: dict, aim: list[dict]) -> str:
    flicks = [s for s in aim if s["kind"] in ("clean", "over", "under")]
    bits = [many(len(m["kills"]), "final blow")] if m["kills"] else []
    if m["deaths"]:
        bits.append(many(len(m["deaths"]), "death"))
    if flicks:
        bits.append(f"{sum(s['kind'] == 'clean' for s in flicks)} of {many(len(flicks), 'flick')} in one clean movement")
    return (", ".join(bits) + ".").capitalize() if bits else "No kills, deaths or flicks could be read in this one."
