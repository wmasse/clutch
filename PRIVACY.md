# Privacy

CLUTCH works on your own PC. It has no account, no ads and no usage statistics, and nobody is told what you do with it.
It goes online for two things only: looking for a newer version, and uploading a clip to YouTube when you ask it to.

This page describes version 0.8.0. The code is open, so all of it can be checked.

## What it looks at

- **Your screen, while Overwatch is in front.** About 15 times a second it looks at a few small parts: the middle, the
  kill feed, the ability bar, and the title at the top left that says a replay is on. These pictures are looked at in memory and thrown away, apart from the few listed
  below. When another program is in front it doesn't look, unless you turn off *Only watch while Overwatch is in front*
  in Settings > Advanced.
- **Which program is in front, and whether Overwatch and OBS are running**, to know when you're playing.
- **Its shortcuts** (such as `Alt+C`). To notice them while you're in the game it uses a library that sees every key
  press. CLUTCH only reacts to its shortcuts, and never keeps or sends what you type.
- **OBS**, on this PC, unless you fill in another address. While you play it asks OBS every 15 seconds for a tiny
  picture of what's being recorded, to check that it isn't black or frozen. That isn't kept.
- **OBS's own settings, when you press Set up OBS:** it switches on OBS's connection for other programs, and reads the
  password for it from OBS's settings on this PC, so you don't have to copy it. It stays on your PC.
- **Your microphone, only if you turn it on:** saying "Clutch, clip that" can then save a clip. This is off
  unless you switch it on. The microphone is open as long as Overwatch is, also when you're in another window, and closed
  while CLUTCH is paused. Windows' own
  speech recognition does the listening, on your PC and without the internet, for this command only. Nothing you say is
  saved or sent; the log only notes that a clip was asked for. (What OBS records is separate: see below.)

It never reads the game's memory or files.

## What it keeps, on your PC

**Videos.** OBS makes them; CLUTCH moves and cuts them. They show what was on screen, other players' names included.
They have the sounds OBS records: the game, and if OBS has them, your microphone, Discord and Spotify. **So the voices of
people you talk to can be in your clips.** Tell them, and check the rules where you live before you share a clip with
their voices. You can export or upload a clip without those sounds if it has separate sound tracks.

**Next to each video**, a small `.json` file with the same name: the time, your hero, your kills, and any title, tags,
note or YouTube link.

**In the `data` folder next to CLUTCH.exe:**

| What | Where |
|---|---|
| Your settings, with your OBS password as plain, readable text | `settings.json` |
| Your YouTube sign-in, if you use it, also readable | `youtube_token.json`, `youtube_client_secret.json` |
| Pictures of your own player name, once you've confirmed them | `player_name.png`, `names` |
| Hero and headshot pictures you taught it | `heroes`, `templates`, `calibration.json` |
| Your stats and clip rank | `stats.json`, `plays.json` |
| The coach's reviews | `coach` |
| Your kills and deaths in a full recording, until it's finished | `recordings` |
| Up to 40 pictures each of kill feed lines with an environmental kill or an eaten ultimate, or close to one. **The other player's name can be in them.** | `env_kill_samples`, `ult_eat_samples` |
| Small pictures of your clips | `thumbs`, `tmp`, `ui` |
| A log of what CLUTCH did, up to about 4 MB. It has names of clips, heroes and folders | `clutch.log`, `clutch.log.1` |
| A backup a day, for 14 days: details of clips, stats, settings, and the hero and name pictures. No videos, passwords or sign-ins | `backups` |

## What it sends

- **To GitHub, to look for a new version:** when CLUTCH.exe starts and then once a day, never during a game. The request
  says "CLUTCH" and nothing about you or your clips, but like any website, GitHub sees your IP address. Turn it off with
  *Tell me when there's a new version* in Settings > App. An update is only downloaded when you press **Update**.
- **To YouTube, when you upload a clip:** the video with the sounds you ticked, its title, description and tags, and who
  may see it (Private, unless you choose otherwise). It goes straight to Google, through the Google project you made
  yourself. CLUTCH asks Google for permission to upload, and to see your channel, which it uses to show the channel's
  name. If you're signed in, it asks for that name when you open the upload window.
  [Google's privacy policy](https://policies.google.com/privacy) applies to what you send there.

Nothing else is sent. If CLUTCH crashes, the details go in its log on your PC and nowhere else.

**Copy for Discord** only puts the video on your clipboard. Nothing leaves your PC until you paste it somewhere.

## Getting rid of it

- **One clip:** delete it in CLUTCH. It waits in Recently deleted for 7 days, unless you changed that, and then goes to
  the Windows Recycle Bin.
- **The YouTube sign-in:** delete `data\youtube_token.json`, and take the access away at
  [myaccount.google.com/permissions](https://myaccount.google.com/permissions).
- **All of CLUTCH:** turn off *Start with Windows* in Settings > App, quit CLUTCH, and delete its folder and shortcuts.
  The installer puts it in `%LOCALAPPDATA%\Programs\CLUTCH`. Your videos are in the folders shown in Settings > Folders,
  so delete those too if you want them gone.
