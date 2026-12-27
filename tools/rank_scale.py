"""Makes assets/rank_scale.json: how hard 200,000 modelled plays are, as a short table per kind of hero.

The model: AT_LEAST says how often a play has that many kills, the last kill lands anywhere in the time a play may take,
and each kill is a headshot with the hero's usual chance. Those numbers are estimates, not measurements of real players.

    python tools/rank_scale.py
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clipper import rank as R  # noqa: E402

BEATS = [*range(0, 95, 5), 95, 96, 97, 98, 99, 99.5, 99.9, 100]
LADDER = [[0, 1000], [10, 1500], [30, 2000], [55, 2500], [77, 3000], [91, 3500], [97.5, 4000], [99.6, 4500], [100, 5000]]


def plays(share: float, n: int, rnd: random.Random):
    for _ in range(n):
        u = rnd.random()
        kills = 1 + sum(u < p for p in R.AT_LEAST)
        seconds = R.GAP * (kills - 1) * rnd.random() ** (1 / (kills - 1))
        yield kills, seconds, sum(rnd.random() < share for _ in range(kills))


def main(n: int = 200_000) -> None:
    rnd, bits = random.Random(1), {}
    for share in R.SHARES:
        row = sorted(R.difficulty(*p, share) for p in plays(share, n, rnd))
        bits[str(share)] = [round(row[min(n - 1, int(b / 100 * n))], 3) for b in BEATS]
    R.SCALE.write_text(json.dumps({"source": "modelled", "beats": BEATS, "bits": bits, "ladder": LADDER}) + "\n",
                       encoding="utf-8")


if __name__ == "__main__":
    main()
