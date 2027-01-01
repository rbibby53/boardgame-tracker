# Changelog

## 1.5.0 — 2027-01-01

- **Help us pick (optional).** With `ANTHROPIC_API_KEY` set, **What should we play?** has a box for what you're
  in the mood for ("quick and silly, two of us are new"). Claude picks up to three games from the list the page
  already shows for your players and time, says why each fits and, when it knows the game, what kind of game it
  is. A game that isn't on your list is never shown.
- **How do you play? (optional).** Each game page has a button for a short reminder: what the game is, set-up,
  a turn, how it ends, and rules that are easy to forget. It comes from Claude's general knowledge of published
  games, says so, and answers "I don't know this one" instead of guessing. Kept for a month per game.
- Sent to Anthropic: game names, player counts, lengths, how often and when last played, and the text you type.
  No player names, scores or photos. Without a key neither feature is shown.
- Messages when Claude can't answer now fit the feature that asked (they were all about photos).
  `CLAUDE_DAILY_LIMIT` counts all three features together.

## 1.4.0 — 2027-01-01

- **Read scores from a photo (optional).** With `ANTHROPIC_API_KEY` set, the play form has a button for points
  games: take a picture of the paper score pad and the names and numbers are filled in, by round when the pad
  has one row per round. Names are matched to players in the browser; anything not matched is listed for you
  to enter. Nothing is saved until you tap Save.
- Sent to Anthropic: the photo only, scaled down and stripped of its metadata. It isn't stored. Without a key
  the button isn't shown and nothing is sent.
- `ANTHROPIC_BASE_URL` can point at a gateway that holds the real key and a budget. `CLAUDE_MODEL`
  (default `claude-haiku-5-5`), `CLAUDE_TIMEOUT`, `CLAUDE_DAILY_LIMIT`.
- New dependency: the `anthropic` SDK. It brings `httpx2`, which the sign-in library then uses; the sign-in
  tests now mock one layer lower so they cover either.

## 1.3.1 — 2026-12-29

- **Negative scores can be typed on an iPhone.** Score boxes brought up a keypad with no minus key. They now use
  the keyboard that has one, for rounds, score sheets and final scores.

## 1.3.0 — 2026-12-27

- **People are found by nickname or full name.** Someone shown by their nickname keeps their full name from
  sign-in and the Authentik sync too. "Find a player" when logging a play, and a new search on the Players
  page, find them by nickname, full name, username or a mix of these.
- Typing the full name of someone shown by their nickname as a guest uses that person instead of making a
  second player, when logging a play and at a live night. Imports match full names as well.
- Admins see the full name beside a nickname on Players, Permissions and Merge. Other pages show the nickname
  only; on your own page you see both.
- The Authentik sync ignores a `nickname` attribute that is only the username, as sign-in already did.
- README: how to set and send nicknames from Authentik.

Full names are filled in by the next Authentik sync, or at each person's next sign-in.

## 1.2.0 — 2026-12-27

Sign-in

- **The sign-in provider can sign people out here** (OpenID Connect back-channel logout). Set the
  provider's Logout URI to `BASE_URL/auth/backchannel-logout`, method Back-channel (Authentik 2025.8
  or later). Signing out of Authentik, or being deactivated there, then ends that person's sessions
  here at once. See the README.
- **Sign-in is re-checked once a day** (`REAUTH_HOURS`, 24 by default; `0` for never). The next page
  someone opens goes through the provider and straight back, without asking anything while they are
  still signed in there, so a change to their groups or their removal takes effect within a day.
  Saving a play, a score or a vote is never interrupted.
- **Signing out stays signed out.** The signed-out page waits for "Sign in again" instead of
  forwarding straight back through the provider.
- Sign-in problems say what happened in plain words and offer "Try again".
- `OIDC_GROUPS_CLAIM` names the claim that lists someone's groups (`groups` by default).

Pages

- The BoardGameGeek lookup on the add and edit game form works again.
- A wrong or mistyped address shows the app's own error page in plain words instead of raw JSON, and
  only offers "Sign in" to someone who isn't signed in.
- A refused live-night vote shows the real reason instead of "Couldn't vote".
- Phones: buttons, chips and boxes are at least 40px tall, the dashboard leaderboard fits without
  sideways scrolling, wider tables show a soft edge where there is more, and the permissions table
  shows all three editable roles at once.
- Keyboard and screen readers: "Skip to content" comes first, the current tab and flash messages are
  announced, and every filter, dropdown and file picker has a name.
- Placeholder text meets AA contrast in dark mode, and animations are off under "reduce motion".

Upgrading: everyone is sent through the sign-in provider once, the next time they open a page. They
are not asked anything if they are still signed in there.

## 1.1.0 — 2026-12-27

- Sign-in and the Authentik sync: a person's preferred name (the OIDC `nickname` claim, the Authentik
  user attribute `nickname`) is used as their player name when one is set. A `nickname` that is only
  the username (Authentik's default) is ignored.

## 1.0.0 — 2026-12-20

First versioned release of Game Night. Until now the only image tag was `latest`; this release adds
pinned tags:

```
ghcr.io/rbibby53/boardgame-tracker:1.0.0
ghcr.io/rbibby53/boardgame-tracker:1.0
```

It includes the recent hardening and dependency updates (#9, #10). See the README for features
and setup.
