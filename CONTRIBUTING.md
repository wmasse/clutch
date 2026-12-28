# Helping with CLUTCH

Bug reports are the biggest help, above all a kill that was missed or a clip that shouldn't be there: use the
[issue forms](https://github.com/wmasse/clutch/issues/new/choose). For a bigger change, open an issue first, so nobody
does work that can't be used.

## What CLUTCH won't do

- Read the game's memory or files, or send anything to the game. It only looks at the screen.
- Show anything about the match while you play. The coach works from your videos, after the game.
- Send your clips or stats anywhere by itself.

## Run it from source

You need Windows 10 or 11 and Python 3.12. OBS Studio is only needed to save clips.

```
git clone https://github.com/wmasse/clutch
cd clutch
py -3.12 -m venv %USERPROFILE%\.venvs\clutch
%USERPROFILE%\.venvs\clutch\Scripts\activate
pip install -r requirements-dev.txt -c constraints.txt
python app.py
```

That's for the Command Prompt; in PowerShell write `$env:USERPROFILE` for `%USERPROFILE%`. The environment can be anywhere,
but `run.bat` and the build look for it there. `constraints.txt` has the exact versions the release was made with.

From source, CLUTCH keeps its settings in a `data` folder next to `app.py`, apart from an installed CLUTCH. Git ignores
that folder. It holds your OBS password, so never add it. Only one CLUTCH can run at a time.

`python tune.py match.mp4` replays a recorded match through the detector and prints what it would have clipped.

## Tests

In PowerShell:

```
$env:QT_QPA_PLATFORM = 'offscreen'     # no windows pop up
python -m pytest
```

There are about a thousand and they take a while: they cut real videos and play whole evenings against a pretend game
and OBS. While you work, run only the file you need, like `python -m pytest tests/test_combo.py`.

Two tests measure real Windows fonts and widgets, and fail with `offscreen`. Run those with
`$env:QT_QPA_PLATFORM = 'windows'`:

```
tests/test_cards.py::test_captions_drop_whole_words_and_keep_what_matters
tests/test_player.py::test_player_shows_picture_then_video_or_says_it_is_broken
```

A few tests skip themselves when something isn't there, such as a graphics card that can encode video. `-ra` shows which
and why. GitHub runs all of them for every pull request ([tests.yml](.github/workflows/tests.yml)).

`pyproject.toml` has settings for [Ruff](https://docs.astral.sh/ruff/), if you use it. It isn't part of the checks.

## Changing things

- **Line endings:** files keep the ones they have. Some are CRLF, most LF. If a small change shows up as the whole file
  in `git diff`, your editor converted it.
- **Style:** match the file you're in. Lines are up to about 120 characters. What people read in the app is short and
  plain.
- **A change in behaviour gets a test.** For the detector, draw the picture in the test or use a small cut-out.
- **This is public:** no real player names, recordings, personal folders or passwords in code, tests or pictures.
- **If CLUTCH reads, keeps or sends something new,** say so in [PRIVACY.md](PRIVACY.md).

By sending a change you agree that it's shared under CLUTCH's license, [GPL-3.0](LICENSE).

## Build the program

```
tools\build.ps1 -NoInstall
tools\package.ps1
```

The first makes `CLUTCH.exe` and tries it out: it opens every page, cuts a clip and plays it. The second makes
`CLUTCH-windows.zip` and `CLUTCH-setup.exe` in `%USERPROFILE%\.venvs\clutch-build`. The setup program is compiled with
the C# compiler that comes with Windows. Without `-NoInstall`, the first one also replaces the CLUTCH in
`%USERPROFILE%\Apps\CLUTCH`.

The montage maker's two AI tools are optional: see [the README](README.md#building-the-download).

## A new version (for the maintainer)

1. Raise the version in `clipper/__init__.py` and add it at the top of `assets/whatsnew.json`: CLUTCH shows that list.
2. Put the same changes in [CHANGELOG.md](CHANGELOG.md), and check that `constraints.txt` still matches the environment
   you build with.
3. Run all the tests, build, and package.
4. Tag it (`v1.2.3`) and make a release with both files. The Update button needs `CLUTCH-windows.zip` under exactly
   that name.
