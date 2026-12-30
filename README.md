# CLUTCH

**Saves your best Overwatch moments by itself, and cuts them into a montage.**

[![Newest version](https://img.shields.io/github/v/release/wmasse/clutch?label=version)](https://github.com/wmasse/clutch/releases/latest)
[![Tests](https://github.com/wmasse/clutch/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/wmasse/clutch/actions/workflows/tests.yml)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue)](LICENSE)

### [⬇ Download CLUTCH for Windows](https://github.com/wmasse/clutch/releases/latest)

Get **CLUTCH-setup.exe** there. Windows 10 or 11, free and open source. [How to install it](#download)

https://github.com/user-attachments/assets/3088154c-1360-4dcd-8e43-6ba3ac4f30fa

- **You never press a button.** Chain a few kills (3 within 8 seconds, unless you change it) and the last 30 seconds
  are saved, tagged with your hero.
- **It reads the screen, never the game's memory or files.** It shows you nothing about the match while you play.
- **Every hero has their own rules.** Two kills with a headshot on Widowmaker, one kill off the map on anyone.
- **One key to keep a clip.** Trim it, copy it for Discord, or export it without your voice chat.
- **A coach for afterwards.** Record a match and see what cost you most, with the moments to watch, and whether your
  flicks go too far. Made from your videos after the game, on your PC.
- **Montages on the beat.** Pick a song, press one button.
- **Light.** 0.92% of the processor while watching, measured on a Ryzen 7 3700X.
- **Yours.** No account, no ads, no watermark. Clips stay on your PC unless you upload them. [Privacy](PRIVACY.md)

For Windows 10 and 11, with [OBS Studio](https://obsproject.com).

**On this page:** [Download](#download) · [Setup](#setup-once) · [Using it](#using-it) · [The coach](#the-coach) ·
[YouTube](#youtube-optional) · [Notes](#notes) · [For developers](#for-developers) · [License](#license)

**Also here:** [What changed in each version](CHANGELOG.md) · [Privacy](PRIVACY.md) · [Security](SECURITY.md) ·
[Report a problem or an idea](https://github.com/wmasse/clutch/issues/new/choose)

## Download

1. Get **CLUTCH-setup.exe** from [Releases](https://github.com/wmasse/clutch/releases/latest) and open it.
2. Windows may say it protected your PC, because the app isn't signed. If you got it from the page above, press
   **More info**, then **Run anyway**.
3. Press **Install**. It needs no administrator rights and puts CLUTCH in the Start menu and on your desktop.

**Rather not install?** Get **CLUTCH-windows.zip** instead, choose **Extract All**, and open **CLUTCH.exe** in a folder you
can keep, like Documents (not Program Files: CLUTCH keeps its settings next to CLUTCH.exe).

**Updating:** when there's a new version CLUTCH says so at the top of its window. Press **Update**: it downloads it, checks
it, closes and opens again. Your clips, settings and stats stay. If anything goes wrong, the version you had is put back.

**From 0.2.0**, which has no Update button yet: open the new **CLUTCH-setup.exe** and press **Update**. It finds the CLUTCH
you already have and updates that one. From then on it's one button.

It's new to other PCs: so far it's been used every day by one player, the person who makes it. If something goes wrong,
[tell me here](https://github.com/wmasse/clutch/issues).

Montages are sharpest with a graphics card that supports Vulkan (most do). Without one they still work.

Fan-made. Not affiliated with, approved or endorsed by Blizzard Entertainment.

## Setup (once)

1. **OBS Studio**: https://obsproject.com
   Just install it. You don't have to set anything up in it.
2. **Overwatch**: use **Borderless Windowed** (screen capture can't see exclusive fullscreen).
3. Open **CLUTCH.exe**.
4. The **Setup** window opens on first launch (later: Settings > Setup and test). Two steps, and both can be skipped:
   1. **Your kills**: kill 2 or 3 bots in the Practice Range. The counter goes up, and CLUTCH shows the name it found
      in the kill feed. Press **Yes, that's me**.
   2. **OBS**: press **Set up OBS**, with OBS closed. CLUTCH opens it, makes a scene of its own called CLUTCH with
      Overwatch in it, and switches on the replay buffer (30 seconds) and the connection. Scenes you already have aren't
      changed. Want to do it yourself? Press **Do it myself** for the steps.

Heroes and the headshot icon need no teaching: CLUTCH comes with pictures of all 55 heroes. A picture you teach
yourself always comes first (Setup, or Library > Heroes). If you delete it from `data\heroes`, CLUTCH's own is used again.

**Until CLUTCH knows your name**, assists count as kills, and headshots, deaths, ultimate kills and environmental kills
aren't counted, and eaten ultimates aren't clipped. If you skip that step, CLUTCH looks for your name while you play
and asks you about it afterwards.
**More than one account?** Press **Add another name** in Setup and get a kill on that account. CLUTCH keeps every name
and sees by itself which one you're playing under. Do the same if you change your name.

**Heroes are only recognised on a 16:9 screen** (1280x720 up to 4K) with the game's normal HUD size. On other shapes,
such as 21:9 or 16:10, clips are saved as Unknown: lock your hero in the Library, or pick it in Review.

## Using it

In-game shortcuts. Change them in Settings > Shortcuts.

| In the game | |
|---|---|
| `Alt+C` | **C**lip the last ~30 s right now, or as much as you choose in Settings > Clips (5 seconds to 5 minutes) |
| `Alt+O` | start/stop a full **O**BS recording (it was `Alt+R` before 0.7.0, which also shows NVIDIA's statistics) |
| `Alt+K` | **K**eep the newest clip without leaving the game |
| `Alt+X` | delete the newest clip |
| `Alt+P` | **P**ause / resume auto-clipping |

| In CLUTCH (`?` shows the full list) | |
|---|---|
| `K` / `X` / `U` | in Review: keep / delete / keep and upload to YouTube |
| `Space`, `←` `→`, `Home` | play or pause, seek, back to the start |
| `I` / `O` / `A` | trim: start here / end here / trim to the action |
| `D` | copy for Discord, then Ctrl+V in a chat |
| `E` | export: trimmed, Discord size, or Shorts/TikTok |
| `F` / `M` / `F2` / `H` / `B` | full screen / mute / rename / hero / favorite |
| `Ctrl+Z` | bring back what you deleted last |
| `Ctrl+1` to `Ctrl+8`, `Ctrl+F` | change page, search |

**Hands full?** Turn on *Say "Clutch, clip that"* in Settings > Shortcuts, and saying it does the same as `Alt+C`. "Metal, clip
that" and "Hey Clutch, clip that" work too. It needs English speech recognition in Windows. Windows does the listening, on your PC and without the
internet, and CLUTCH only knows these words: nothing you say is saved, written down or sent. The microphone is open as
long as Overwatch is, also when you're in another window, unless CLUTCH is paused. Loud speakers can drown you out, so it works best with a headset.

**Review:** new clips wait here. ◆ marks your kills on the timeline (red = lethal headshot). Words beside the hero
show ultimate and environmental kills, and ultimates you ate.

**Eating an ultimate** with D.Va, Sigma or Orisa makes a clip too, even without a kill (Settings > Clips). CLUTCH reads
it from your line in the kill feed. This is new and hasn't seen one in a live game yet: `data\ult_eat_samples` keeps
pictures of what it found and what came close. Ordinary shots you eat aren't clipped, because the feed doesn't show them.

**Bots aren't clipped:** nothing is saved by itself in the Practice Range or against AI heroes. Their kills are still seen
and counted, so you can test there, and `Alt+C` still saves a clip. CLUTCH reads the victims' names in the kill feed, so it
needs to know yours, and the game has to be in English. To clip bots too, untick *Don't clip bots* in Settings > Clips.

**Replays aren't clipped:** nothing in a Play of the Game counts, and a clip ends when a kill cam starts. `Alt+C` still
saves whatever is on screen.

**FPS and GPU numbers in the corner of your game?** Those are NVIDIA's statistics, not CLUTCH's. `Alt+R` shows and hides
them.

**Sounds**, at the top of **Settings > App**, turns off every noise CLUTCH makes. The "clip saved" pop-up has its own
switch there.

**Does your game stutter when a clip is saved?** `data\clutch.log` has a line for each one, "saved in", with how long
OBS took to write it and to which drive. A replay folder on an SSD that isn't the game's drive is the quickest (OBS >
Settings > Output > Recording Path).

**Library:** every clip you kept, newest first. Search by name, hero, date or kind of kill, and filter by date,
favorites or clips you haven't used in a montage. Select several (Ctrl/Shift-click) to favorite, delete, join, or use
them in a montage. **Heroes** shows them per hero.

**Deleted clips** stay in Library > "…" > **Recently deleted** for 7 days, then move to the Windows Recycle Bin.
Change the days in Settings > App.

**Montage:** add a song, pick clips and press Make montage. CLUTCH cuts them to the beat, and tags the clips it used.
It picks the part of the song around the drop. To choose yourself, drag to a part and press **Start here**.
**My montages** shows the finished ones. Sort them, search them, and drag them into folders you make (or select some and
press **Move to**, which can also put them anywhere else on your PC). They are real folders in `Videos\Montages`.
`F2` renames a montage and `Del` moves it to the Recycle Bin.

**Teaching heroes:** only needed for a new hero, or one that is tagged wrong. In Library > Heroes, open the hero and
press **Teach** (with your abilities ready), or **Lock** to tag every new clip as that hero.
A clip only gets a hero that was seen while it was being played; otherwise it says Unknown.

**Separate sounds:** new clips keep the game, Discord, your mic and Spotify on their own sound tracks, next to the
full mix. Pick what you hear next to the volume slider; pick what to keep when you export or upload. CLUTCH sets this
up in OBS by itself (it adds three sound sources and changes "Same as stream" recording quality to "High Quality").
Turn it off in Settings > Recording.

**Stats:** final blows, lethal headshots, ultimate kills, deaths, best life, clips captured, keep rate, best combo, top
heroes and the last 14 days. Ultimate kills and deaths are counted from the version that added them.

**Rank:** Bronze to Champion for your clips, overall and per role, never your rank in the game. Kills count most, then being
outnumbered, headshots, opening the fight, speed, low health and big flicks. Ultimate kills and tidying up after a won fight
count less. Kills, headshots and speed are known at once; the rest once the coach has watched the clip. The Practice Range,
and a Play of the Match that repeats a clip, are left out. Each clip says why it got its rank. If you see it differently,
**Compare two clips** teaches CLUTCH your taste. "Best plays" in the Library and a montage's own choice use the same score.
Keep 5 clips with 2 or more kills to get placed. The plays you're compared with are modelled on an average player, not made
from other people's clips. Nothing is sent anywhere.

**Tuning:** Settings > Clips sets how many kills, the time window, and the extra rules per hero. If kills are missed or
things that aren't kills get clipped, see Settings > Advanced.
`python tune.py match.mp4` replays a recorded match through the detector, so you can tune without playing.

**Clip quality:** CLUTCH raises OBS to 1080p at 60 fps when it starts (OBS's default is 720p30). It never lowers a
higher setting. If the game feels less smooth, untick *Record in 1080p60* in Settings > Recording and pick a lower
resolution in OBS (Settings > Video).

**Extra events** (team wipe banner, POTG...): `python calibrate.py --add-event "Team Wipe" --points 3 --force-clip`

## The coach

`Alt+O` starts and stops a full recording. After the match, press **Coach** on it in Matches: a review takes about half
as long as the match did, and pauses while you play. You get one habit to fix first and at most two more, and a note on
every death that goes back to the decision before it. New clips are looked at by themselves (Settings > Coach).

**Patterns** counts the same things over all your matches: what keeps coming back, whether it's getting better, and
whether the common thread is where you stand. It takes three matches before it's sure of anything.

The advice is worked out from what your screen
showed: health, abilities, where hits came from, how long you watched one line. It can't see the map or your
teammates' plans, so a note about your position says what gave it away. Widowmaker is covered best.

**Aim** shows how your flicks end: in one movement, past the target, or short of it. It says nothing about your
sensitivity before 100 flicks from 3 videos, and it can't see where the enemy was, only where you fired.

The reviews read the picture at 1920x1080 with the normal interface. They're made on your PC, after the game, and shown
only in the CLUTCH window. Blizzard hasn't approved this or any tool like it.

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
- **Colorblind modes and other enemy colors** need no setting: CLUTCH notices when enemies aren't red. After you change
  the color, the first few banners may be missed. White can't work. With a full-strength filter some turrets may count as
  kills. This was tested on recolored recordings, not yet in a live game, so tell us if kills are missed.

## For developers

To run it from source, with Python 3.12 on Windows:

```
pip install -r requirements.txt
python app.py
```

[CONTRIBUTING.md](CONTRIBUTING.md) has the rest: the tests, the exact library versions, and what fits CLUTCH and what
doesn't.

| Where | What |
|---|---|
| `app.py` | starts CLUTCH, and its montage and coach programs |
| `clipper/engine.py` | the loop that watches the screen; `detect.py`, `killfeed.py` and others read the picture |
| `clipper/combo.py`, `hero_profiles.py` | the rules for what becomes a clip |
| `clipper/recorder.py` | talks to OBS |
| `clipper/gui.py`, `*_page.py` | the window and its pages |
| `clipper/coach/` | the coach's reviews |
| `clipper/maker/` | the montage maker |
| `assets/` | icons, the list for What's new, and the pictures CLUTCH recognises heroes with |
| `tests/` | the tests |
| `tools/` | build, install, update and the setup program |
| `tune.py`, `calibrate.py`, `make_montage.py` | tools for the command line |

### Building the download

`tools\build.ps1 -NoInstall` builds the app and tries it out; `tools\package.ps1` makes the zip and
CLUTCH-setup.exe. It expects a Python environment
in `%USERPROFILE%\.venvs\clutch`. The montage maker's two AI tools are optional and go in `vendor\rife`
([rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan), model rife-v4.6) and `vendor\realesrgan`
([Real-ESRGAN-ncnn-vulkan](https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan), model realesr-animevideov3).

## License

[GPL-3.0](LICENSE): use it, change it and share it, as long as what you share stays open under the same license.
What CLUTCH is made with, and the licenses: [licenses/NOTICES.txt](licenses/NOTICES.txt).
