# Security

## Which versions get fixes

Only the [newest release](https://github.com/wmasse/clutch/releases/latest). CLUTCH offers to update itself when there
is one.

## Telling me about a problem

Please don't put the details in a public issue.

1. Open the [Security tab](https://github.com/wmasse/clutch/security) and press **Report a vulnerability**. Only the
   people who maintain CLUTCH can read what you write there.
2. If that button isn't there, open an [issue](https://github.com/wmasse/clutch/issues/new) that says only that you
   found a security problem, and you'll be told how to send the rest.

Say which version it is, what someone could do with it, and how to see it happen. CLUTCH is made by one person in
their free time, so there's no promised answer time and no reward.

## Good to know

- **The programs aren't signed**, so Windows can't tell who made them. Download CLUTCH only from
  [Releases](https://github.com/wmasse/clutch/releases). GitHub shows a SHA-256 for each file there.
- **Updates** come only from this repository's releases, over HTTPS, and are checked against the SHA-256 that GitHub
  gives for the file. That catches a damaged download. It wouldn't catch a release published from a stolen account.
- **Passwords:** the OBS WebSocket password is kept as plain text in `data\settings.json`, and the YouTube sign-in in
  `data\youtube_token.json`. Anyone who can read your files can read those, so don't share your `data` folder. Backups
  leave both out. More in [PRIVACY.md](PRIVACY.md).
