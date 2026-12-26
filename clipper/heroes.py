"""Hero roster (Season 5, Nov 2026). Add new heroes in Settings > Heroes; they're stored in settings.json."""

ROSTER = {
    "Tank": ["D.Mon", "D.Va", "Domina", "Doomfist", "Hazard", "Junker Queen", "Mauga", "Orisa",
             "Ramattra", "Reinhardt", "Roadhog", "Sigma", "Winston", "Wrecking Ball", "Zarya"],
    "Damage": ["Anran", "Ashe", "Bastion", "Cassidy", "Echo", "Emre", "Freja", "Genji", "Hanzo",
               "Hudson", "Junkrat", "Mei", "Pharah", "Reaper", "Shion", "Sierra", "Sojourn", "Soldier: 76",
               "Symmetra", "Torbjörn", "Tracer", "Vendetta", "Venture", "Widowmaker"],
    "Support": ["Ana", "Baptiste", "Brigitte", "Doctrine", "Illari", "Jetpack Cat", "Juno", "Kiriko",
                "Lifeweaver", "Lúcio", "Mercy", "Mizuki", "Moira", "Sombra", "Wuyang", "Zenyatta"],
}

ROLE_COLORS = {"Tank": "#4FA3FF", "Damage": "#FF4D5E", "Support": "#3DDC97", "Other": "#C9CED6"}


def all_heroes(extra: dict | None = None) -> dict[str, list[str]]:
    out = {r: list(h) for r, h in ROSTER.items()}
    for role, names in (extra or {}).items():
        out.setdefault(role, [])
        out[role] += [n for n in names if n not in out[role]]
    return out


def role_of(hero: str, extra: dict | None = None) -> str:
    for role, names in all_heroes(extra).items():
        if hero in names:
            return role
    return "Other"
