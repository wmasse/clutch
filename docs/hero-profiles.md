# Hero profiles and flick detection

Status: tested on their own, not wired into the app. Code: `clipper/hero_profiles.py`, `clipper/flick.py`.

## Profiles

Profiles only add clips. The global rule (3 kills in 8 s) still runs unchanged for every hero.

| Profile | Heroes | Also clips | Suggested trim |
|---|---|---|---|
| Sniper | Ashe, Hanzo, Widowmaker | a flick headshot (score 0.5+), or 2 kills in 8 s with 1 headshot | 5 s before, 3 s after |
| Precision | Cassidy, Freja, Illari, Kiriko, Sojourn, Zenyatta | a flick headshot (0.6+), or 2 headshots in 6 s | 5 / 3 |
| Burst / dive | Anran, Echo, Genji, Hudson, Shion, Sombra, Tracer, Vendetta, Venture | 2 kills in 2.5 s | 6 / 3 |
| Teamfight | all tanks; Bastion, Emre, Junkrat, Mei, Pharah, Reaper, Sierra, Soldier: 76, Symmetra, Torbjörn | 3 kills in 12 s | 8 / 4 |
| Support | Ana, Baptiste, Brigitte, Doctrine, Jetpack Cat, Juno, Lifeweaver, Lúcio, Mercy, Mizuki, Moira, Wuyang | 2 kills in 5 s | 8 / 4 |
| Standard | Unknown and new heroes | nothing extra | 6 / 4 |

The groups and numbers are judgement, not published figures.

Not possible yet, because CLUTCH only sees kills and headshots: hooks, pins, boops, sleeps, saves, mass rez,
ultimates. Each needs its own on-screen sign to be found and tested first.

Settings (all optional):

    "profiles": {"enabled": true,
                 "heroes": {"Hanzo": "standard"},
                 "tweaks": {"sniper": {"flick_min": 0.6, "before": 5, "after": 3}}}

## Flick score

After a headshot on a flick hero, the saved clip is read back. The camera's turn is measured from the second before
the kill, ignoring the HUD and weapon. The score is high for a fast turn that stops sharply just before the shot lands.
It is low for slow aim, spins, turns after the kill, scene cuts and pictures that can't be followed.
It can't tell whether the turn ended on the target; a headshot straight after a sharp stop is the stand-in.

### Tuning it with real Widowmaker clips

1. Collect about 30 headshot kills, including ordinary ones, at 60 fps. Watch each and note flick or not.
2. Run `flick.score_clip(clip, t_from_end, KillBarCounter())` on each marker.
3. Set `flick_min` where few ordinary shots pass. Missing a flick costs less than a flooded review folder: Alt+C still works.
4. Check scoped shots first. Zoom makes the same hand movement cross more of the screen, and the scope overlay
   isn't in the HUD mask. If scoped scores look wrong, change `HUD` before changing thresholds.
