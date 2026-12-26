# CLUTCH: Overwatch auto-clipper

Watches your screen while you play. When you chain kills (default: 3 kills within 8 s), it saves
the last ~30 s from OBS's replay buffer, tags it with your hero and drops it in a **Review** queue.
There you watch it and hit **Keep** (moves to `Saved\<Hero>\`), **Delete** (Recycle Bin) or
**Keep + Upload** (YouTube, with a suggested title/description).

It only reads pixels on screen, like OBS does. It never touches the game's memory or files.

## Setup (once)

1. **OBS Studio**: https://obsproject.com
   - Settings > Output > **Replay Buffer**: enable it and set ~30 s. Lower bitrate and a shorter buffer use less RAM.
   - Tools > **WebSocket Server Settings**: enable it and note the port/password.
2. **Overwatch**: use **Borderless Windowed** (screen capture can't see exclusive fullscreen).
3. Open **CLUTCH** from the Start Menu or Desktop. The installed app lives in `%USERPROFILE%\Apps\CLUTCH`;
   rebuild it from source with `tools\build.ps1`.
4. The **Setup** window opens on first launch (later: Settings > Setup & test). Every step can be skipped:
   1. **Kills**: nothing to set up. Kill a few bots in the Practice Range and watch the counter go up.
      CLUTCH spots the red kill banners under your crosshair by colour.
   2. **Headshots** (optional): get a headshot kill, then drag a box around the headshot icon in the kill-feed snapshot.
   3. **Heroes**: pick your hero, press Teach, and switch to the game. Do this once per hero (later: from the Library).
   4. **OBS**: paste the WebSocket password and press Test.

## Using it

Global keybinds: Alt + the first letter of the action. Change them in Settings > App.

| | |
|---|---|
| `Alt+C` | **C**lip the last ~30 s right now |
| `Alt+R` | start/stop a full OBS **R**ecording |
| `Alt+K` | **K**eep the newest clip without leaving the game |
| `Alt+X` | bin the newest clip |
| `Alt+P` | **P**ause / resume auto-clipping |
| `K` / `Enter` | keep clip (in Review) |
| `X` / `Del` | delete clip |
| `U` | keep + upload to YouTube |
| `Space`, `←` `→`, `↑` `↓` | play/pause, seek, next/previous clip |
| `I` / `O` / `Esc` | trim: start here / end here / clear (Keep then saves only the trimmed part) |
| `,` `.` | jump to the previous / next kill marker (◆ on the timeline, red = lethal headshot) |
| `E` | export: Discord-size (under 10 MB), Shorts/TikTok vertical, or a trimmed copy |

**Library:** click a hero to see their clips, or **All clips** for everything. Double-click a clip to watch it right
there in the window, with the same trimming, kill markers and keys as Review. `S` saves the trim (the full clip goes
to the Recycle Bin), `F2` renames, `F` is full screen, `Esc` goes back. Right-click a clip for more: favorite,
export, change hero, or copy the file (then Ctrl+V into Discord). Ctrl/Shift-click several clips and press
**Montage** to join them. Exports go to `Videos\OW Clipper\Exports`.

**Heroes:** open a hero and press **Teach** (once per hero, with your abilities ready), or **Lock** to tag every new
clip as that hero. A clip only gets a hero that was seen while it was being played; otherwise it says Unknown.

**Separate sounds:** new clips keep the game, Discord, your mic and Spotify on their own sound tracks, next to the
full mix. Pick what you hear next to the volume slider; pick what to keep when you export or upload. CLUTCH sets this
up in OBS by itself (it adds three sound sources and changes "Same as stream" recording quality to "High Quality").
Turn it off in Settings > Recording.

**Stats:** final blows and lethal headshots CLUTCH saw, clips captured, your keep rate, best combo, top heroes and a
14-day chart.

**Settings > App:** *Start with Windows* (starts hidden in the tray) and *Bin unreviewed clips after N
days* (to the Recycle Bin; off by default).

**Tuning:** Settings > Combo rules sets how many kills, the time window, required lethal headshots, or a score
threshold. Settings > Detection shows the live match scores while you play: if kills are missed, lower
the threshold a little; if it clips things that aren't kills, raise it.
`python tune.py match.mp4` replays a recorded match through the detector, so you can tune without playing.

**Clip quality:** CLUTCH raises OBS to 1080p at 60 fps when it starts (OBS's default is 720p30). It never lowers a
higher setting. If the game feels less smooth, untick *Record in 1080p60* in Settings > Recording and pick a lower
resolution in OBS (Settings > Video).

**Extra events** (team wipe banner, POTG...): `python calibrate.py --add-event "Team Wipe" --points 3 --force-clip`

## YouTube (optional)

1. https://console.cloud.google.com: create a project and enable **YouTube Data API v3**.
2. Set up the OAuth consent screen (External) and add yourself as a test user.
3. Credentials > Create OAuth client ID > **Desktop app** > download the JSON and save it as `data\youtube_client_secret.json`.
4. The first upload opens your browser to sign in. Uploads from an unaudited Google project are
   **forced to Private** by YouTube: flip them to Public in YouTube Studio, or request an audit.

## Notes
- Memory while playing: the app grabs only three small screen strips, about 15 times a second, and keeps nothing.
  While Overwatch is focused, the window stops video playback and thumbnail loading.
- No OBS? Set Recorder to `hotkey` to make it press ShadowPlay (`alt+f10`) or Game Bar's
  save key instead. Set "its clip folder" too, so those clips still show up in Review.
- Detection depends on your HUD. If you change resolution, HUD scale or colorblind mode, calibrate again.
