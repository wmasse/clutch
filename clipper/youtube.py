"""YouTube: suggested title/description/tags for a clip, and upload to your connected channel.

One-time setup (your own Google project, so nothing goes through anyone else's servers):
  1. https://console.cloud.google.com/ -> new project -> enable "YouTube Data API v3".
  2. OAuth consent screen: External, add yourself as a test user.
  3. Credentials -> Create OAuth client ID -> "Desktop app" -> download JSON
     and save it as data/youtube_client_secret.json.
  4. First upload opens a browser to sign in; the token is saved to data/youtube_token.json.

Note: YouTube locks videos uploaded through an unaudited API project to Private. You can switch
them to Public/Unlisted yourself in YouTube Studio, or request an API audit from Google.
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Callable, Optional

from .heroes import role_of
from .settings import DATA_DIR

CLIENT_SECRET = DATA_DIR / "youtube_client_secret.json"
TOKEN = DATA_DIR / "youtube_token.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]
GAMING_CATEGORY = "20"

_HYPE = {
    "Double": ["Clean Double", "Quick Double", "Double Trouble"],
    "Triple": ["Triple Kill", "Three Down", "Triple Threat"],
    "Quad": ["QUAD KILL", "Four Piece", "Quad Feed Diff"],
    "Penta": ["PENTA KILL", "Five Down", "Unstoppable Penta"],
    "TeamWipe": ["TEAM WIPE", "Full Team Wipe", "Wiped the Lobby"],
}
_ROLE_FLAVOR = {
    "Tank": ["frontline diff", "unkillable", "space created"],
    "Damage": ["aim diff", "no mercy", "cracked"],
    "Support": ["support diff", "heal-bot? never", "battle support"],
}


def suggest(meta: dict, extra_heroes: dict | None = None, seed: Optional[int] = None) -> dict:
    """Return {"title", "description", "tags"} built from the clip's sidecar metadata."""
    rng = random.Random(seed)
    hero = meta.get("hero") or "Unknown"
    has_hero = hero != "Unknown"
    label = meta.get("label", "")
    kills, hs = int(meta.get("kills", 0)), int(meta.get("headshots", 0))
    role = role_of(hero, extra_heroes) if has_hero else "Other"

    hype = rng.choice(_HYPE.get(label, ["Overwatch Highlight"]))
    bits = [f"{hero} {hype}" if has_hero else hype]
    if hs and hs == kills and kills >= 2:
        bits.append("All Headshots")
    elif hs >= 2:
        bits.append(f"{hs} Headshots")
    elif role in _ROLE_FLAVOR and rng.random() < 0.5:
        bits.append(rng.choice(_ROLE_FLAVOR[role]).title())
    title = " | ".join(bits) + " - Overwatch"
    title = title[:100]  # YouTube limit

    lines = []
    if kills:
        lines.append(f"{kills} eliminations" + (f", {hs} of them headshots" if hs else "")
                     + (f" on {hero}" if has_hero else "") + f" in {meta.get('combo_seconds', 0):.0f} seconds.")
    else:
        lines.append(f"Overwatch highlight{f' on {hero}' if has_hero else ''}.")
    lines += ["", "Auto-clipped and uploaded with my Overwatch clipper.", ""]
    tags = ["Overwatch", "Overwatch highlights", "Overwatch clips"]
    if has_hero:
        tags += [hero, f"{hero} Overwatch", f"{hero} highlights"]
    if role != "Other":
        tags.append(f"Overwatch {role.lower()}")
    if label in _HYPE:
        tags.append(_HYPE[label][0].lower())
    hashtags = ["#Overwatch"] + ([f"#{''.join(ch for ch in hero if ch.isalnum())}"] if has_hero else []) + ["#gaming"]
    lines.append(" ".join(hashtags))
    return {"title": title, "description": "\n".join(lines), "tags": tags[:15]}


class YouTubeError(Exception):
    pass


def _credentials(interactive: bool = True):
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as e:
        raise YouTubeError("Install: pip install google-api-python-client google-auth-oauthlib") from e
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES) if TOKEN.exists() else None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            TOKEN.write_text(creds.to_json(), encoding="utf-8")
            return creds
        except Exception:  # noqa: BLE001 - refresh token revoked: fall through to sign-in
            pass
    if not interactive:
        return None
    if not CLIENT_SECRET.exists():
        raise YouTubeError(f"Missing {CLIENT_SECRET.name} in the data folder. See the setup steps in the README.")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return creds


def connected_channel(interactive: bool = False) -> Optional[str]:
    """Channel title if signed in, else None. interactive=True opens the browser sign-in."""
    creds = _credentials(interactive)
    if not creds:
        return None
    from googleapiclient.discovery import build
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    return items[0]["snippet"]["title"] if items else None


def disconnect() -> None:
    if TOKEN.exists():
        TOKEN.unlink()


def upload(video: Path, title: str, description: str, tags: list[str], privacy: str = "private",
           progress: Optional[Callable[[float], None]] = None) -> str:
    """Upload and return the video URL. privacy: private | unlisted | public."""
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    creds = _credentials(interactive=True)
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    body = {
        "snippet": {"title": title[:100], "description": description[:5000], "tags": tags,
                    "categoryId": GAMING_CATEGORY},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(str(video), chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    try:
        while resp is None:
            status, resp = req.next_chunk()
            if status and progress:
                progress(status.progress())
    except HttpError as e:
        raise YouTubeError(f"YouTube rejected the upload: {e}") from e
    if progress:
        progress(1.0)
    return f"https://youtu.be/{resp['id']}"
