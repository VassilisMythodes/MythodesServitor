# Mythodes Servitor

A Discord bot for **Mythodes Akmon** tabletop RPG tests: Tiered skill tests, opposed tests, difficulty
multipliers, flat modifiers, all **14 Supporting Skills**, manual d100 inputs, private guided Discord
setup, and interactive post-roll controls.

- **Runtime:** Python **3.12+** (CI tests 3.12 and 3.13), `discord.py >=2.6.4,<3.0` (`2.6.4` and locked `2.7.1` both tested).
- **No voice dependency:** `PyNaCl` is intentionally not required (no voice features).
- **Privacy-first state model:** no database, user profiles, command histories, or analytics persistence.
  Setup and result controls are in-memory session controls. See [Privacy Policy](privacy.txt) and
  [Terms of Use](terms_of_use.txt).

## 1. Feature overview and examples

### Commands

| Command | Description | Key options |
| --- | --- | --- |
| `/tiered` | Run a skill test immediately, or omit `skill_rating` for private guided setup | `skill_rating` (0–999), `difficulty`, `modifier`, `roll` (1–100 manual), `your_name`, `skill_name`, `comment` (last option) |
| `/opposed` | Compare opposed tests (or roll one side), or omit `your_skill_rating` for guided setup | `your_*` and `opponent_*` skill/difficulty/modifier/roll fields, `opponent_user` (bind opponent buttons to a Discord user), names, skill names, `comment` (last option) |
| `/ping` | Check bot connectivity and gateway latency | — |
| `/help` | Ephemeral guide to rolling, supporting skills, and result buttons | — |
| `/rules` | Ephemeral reference: difficulty multipliers, thresholds, victory magnitudes, and support summaries | — |
| `/about` | Ephemeral bot version, commit hash, uptime, latency, support links | — |

All commands work in both servers and direct messages (`DM_PERMISSION = True`). Public roll commands have
per-user cooldowns (`tiered`/`opposed`: 1 per 3s, `ping`: 3 per 5s). Difficulty pickers use friendly names
(`Very Easy`, `Hard`) backed by stable string values (`very_easy`, `hard`) — no floats in the schema.

### `/tiered` quick roll

`/tiered skill_rating:50 modifier:10 roll:40 your_name:Alice` produces (inside a titled embed):

> Alice rolled: **40** (manual roll) with a target of **60** [50 +10 = 60] → Standard Success  
> **Standard Success**!

Notes:
- Bot-rolled d100 results have no `(manual roll)` tag; manual inputs are explicitly tagged.
- Targets show a compact formula whenever difficulty is non-Standard or a modifier is non-zero.
- Manual rolls are validated to `1..100` both in Discord's UI (`min_value`/`max_value`) and in the domain.

### Guided setup and Supporting Skills

Omit `skill_rating` on `/tiered` (or `your_skill_rating` on `/opposed`) to open a **private, ephemeral**
setup panel — only you can see or edit it:

```text
[ Tiered test / Opposed test ]  (ephemeral embed)
  Your details: name, skill, skill name, rating/modifier, difficulty/target, manual roll or random d100, support
  Opponent details: (when /opposed)

  Row 0: [Your details] [Opponent details] [Advanced options]
  Row 1: [Your support] [Opponent support]
  Row 2: [Roll]         [Cancel]
```

- **Your/Opponent details** modal: character name, skill rating (`0..999`), skill name, difficulty select,
  modifier. Validation errors **keep your entries as drafts** and prefill the form when you reopen it.
- **Advanced options** modal: comment, your manual roll (1–100), and opponent manual roll if opposed.
- **Your support / Opponent support** modal: choose from all 14 Supporting Skills (`SupportKind`), enter
  supporting rating(s) (comma-separated for Rally, up to 3), and optional skill name(s). Invalid rating
  relations (e.g. Honing needing a higher skill), Gambit on Standard-or-easier difficulty, or Supporting
  Skills on `Automatic`/`Impossible` are explained **before** rolling, and enforced again by the domain.
- Supporting Skills are intentionally entered via guided setup (keeping slash option lists compact);
  `/help` explains this clearly.
- Saved drafts disable **Roll** until corrected. Roll validates everything, posts the public result to the
  channel, and closes the private panel (`Result posted to the channel.`). Cancel/timeout/rolling-in-progress
  states each give specific messages (e.g. *"Posting your roll…"* on double-click).

Example guided output with a manual input and a Redeem support:

> Alice rolled: **80** (manual roll) with a target of **60** [50 +10 = 60] → Partial Failure  
> *Redeem* with Empathy: rolled **30** with a target of **40** → Standard Success  
> **Standard Success** on Stealth!

### `/opposed` with or without an opponent rating

- Provide both `your_skill_rating` and `opponent_skill_rating` for an immediate opposed comparison:
  > Alice rolled: **52** with a target of **60** → Standard Success  
  > **Standard Success** on Sword!  
  >  
  > Bob rolled: **64** with a target of **50** → Partial Failure  
  > **Partial Failure** on Dodge!  
  >  
  > Alice (Sword) wins with **1 Level of Success**!  
  > Magnitude of victory: **Clear**.
- Omit `opponent_skill_rating` while giving `your_skill_rating` to roll only your side (you can add an
  opponent later with the **Add opponent** button). Omit `your_skill_rating` to use guided setup for both
  sides (leaving opponent skill blank in setup also rolls only your side).

### Result buttons and who may use them

See [RULES.md §7](RULES.md#7-result-buttons-authorization-reroll-semantics-and-lifetimes) for the exact contract.

- **One shared one-time action per side:** `Reroll`, `Flip` (swap digits), or `Force opponent to reroll`.
  Using one removes all three buttons on that side. `Reroll` rerolls **only the main d100**; support rolls stay fixed.
- **Actor-bound authorization:** `your` is bound to the invoker. The opponent side is bound by `opponent_user`
  or by anyone clicking **Claim opponent side**; until claimed, an unclaimed opponent row may be used by
  anyone. Server admins/managers may override. Change logs record `<@user_id>` of who triggered each change
  (no notification ping — mentions are disabled everywhere).
- **Automatic / Impossible** participants have no main die to Reroll or Flip but **can Force** an opponent to reroll.
- **Utility buttons:**
  - **New roll (same stats)** — posts a fresh independent result with fresh main and support dice (cooldown-limited).
  - **Open in guided setup** — opens a private setup for you prefilled with the result's stats.
  - **Add opponent** — on solo results, spins up an opposed private setup with your stats prefilled.
- **Output format & permissions:** every posted result is a titled, colored embed with a footer (consistent
  look and permissions whether short or long; tier names are always written, color is only an accent).
- **Button lifetime:** buttons live for **10 minutes idle** (session-only). They **do not survive bot restarts**
  and are not for play-by-post. Graceful shutdown best-effort disables buttons on active messages. Details on
  modal grace windows and timeout cleanup are in [RULES.md §7](RULES.md#7-result-buttons-authorization-reroll-semantics-and-lifetimes).

## 2. Setup from scratch

### 2.1 Python environment

Requires **Python 3.12 or newer**.

With [`uv`](https://github.com/astral-sh/uv) (recommended — reproducible via committed `uv.lock`):

```bash
uv sync --group dev
# Run via: uv run python ...
```

Or standard `venv` + `pip`:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt          # runtime direct dependency: discord.py>=2.6.4,<3.0
pip install ruff mypy hypothesis pip-audit  # optional dev/check tools (see pyproject.toml dev group)
```

`pyproject.toml` is the canonical dependency manifest (`discord.py>=2.6.4,<3.0`, dev group `hypothesis`,
`mypy`, `pip-audit`, `ruff`). `requirements.txt` lists only direct runtime dependencies for plain pip users.
`PyNaCl` has been removed because the bot has no voice features.

### 2.2 Create the Discord application

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) and create an application.
2. Under **OAuth2 → URL Generator**, select scopes **`bot`** and **`applications.commands`**.
3. Required bot/channel permissions:
   - **Send Messages** (required to post results and ephemeral panels).
   - **Embed Links** (required — every posted result is an embed).
   - **Read Message History** (recommended — lets timeout/shutdown cleanup fetch messages via the bot
     token to remove buttons reliably; without it the bot falls back to interaction edits within Discord's
     webhook lifetime).
   - You do **not** need any privileged gateway intent (Message Content, Server Members, Presence) — the bot
     uses only `discord.Intents(guilds=True)` and disables message caching (`max_messages=None`).
4. Invite the bot to a development server using the generated URL (or `/about` once running).

### 2.3 Configure credentials locally

Create `constants.py` in the repository root (already listed in `.gitignore`, untracked):

```python
BOT_TOKEN = "your-discord-bot-token-here"
```

- `bot.py` does **not** import `constants.py` or construct a client at import time — token reading happens
  only inside `main()`. Tests never need `constants.py` or a real token.
- `constants.py` is kept local; CI verifies it is not tracked by git. Never commit tokens.

### 2.4 Sync slash commands explicitly (never automatic on startup)

`ServitorClient.setup_hook()` **never** calls `tree.sync()` — restarting the bot does not overwrite commands.
Use the explicit sync CLI:

```bash
# Development / staging guild sync (instant propagation; supports multiple --guild flags):
python -m sync_commands --guild 123456789012345678

# Production global sync (can take up to an hour to propagate — run only on deliberate releases):
python -m sync_commands --global

# Preview what would change without syncing; sync also skips tree.sync when already in sync:
python -m sync_commands --guild 123456789012345678 --dry-run
```

The CLI logs sync failures (`discord.HTTPException`) and exits with a non-zero status without crash loops.
Always use a **separate Discord application for development** so a dev sync can never overwrite production
commands (especially important since global commands are shared per application ID).

## 3. Running tests and checks

No network, real Discord token, or `constants.py` is required by the test suite:

```bash
# Full unit, integration, real ViewStore lifecycle, and property tests:
python -m unittest discover -v

# Individual suites:
python -m unittest -v test_rolls.py test_interactions.py

# If using uv:
uv run python -m unittest discover -v

# Lint + formatting (ruff configured in pyproject.toml: E, F, I, UP, B, SIM):
ruff check .
ruff format --check .

# Static types (strict on rolls/validation/text_utils, type-checked bodies on bot/roll_ui):
mypy .

# Lockfile freshness and dependency vulnerability audit:
uv lock --check
uv export --frozen --no-dev --no-hashes --format requirements-txt -o /tmp/servitor-reqs.txt
pip-audit -r /tmp/servitor-reqs.txt
```

`pytest` also works if installed, but nothing depends on it (`unittest` is the standard runner).

## 4. Running and deploying the bot

Run locally with your configured `constants.py`:

```bash
python bot.py
```

### Operational checklist

- **Single instance per bot application/token:** run exactly **one** process/replica per Discord bot token.
  Running two bot instances on one application causes duplicate interaction delivery and `10062` / already-acknowledged
  errors (logged by `log_expired_interaction` with age and latency). Avoid overlapping replicas during rolling deploys;
  prefer stop-then-start or a single-replica deployment strategy.
- **Separate dev application:** use a different Discord application for local/staging testing; never point
  a dev instance at the production application ID.
- **Graceful shutdown:** stop via SIGTERM/SIGINT so `ServitorClient.close()` runs — it best-effort stops
  open modals and removes buttons from active tracked messages before closing the gateway connection.
- **Restart behavior:** any buttons on previously posted results from before a restart are inert on Discord's
  side of routing once views close; users simply run `/tiered` or `/opposed` again (the posted embed footer says so).
  To support persistent play-by-post buttons in the future, implement persistent `custom_id` views with
  durable storage **and update `privacy.txt` first** — persistent storage is deliberately not enabled today.
- **Logging:** `main()` configures `logging.INFO` with timestamps and named loggers (`servitor.bot`,
  `servitor.rules` for domain validation vs `servitor.http`/`servitor.ui` for Discord API transport, and
  `servitor.ui` for expiry cleanup). `on_ready`, `on_resumed`, `on_disconnect`, and unhandled event errors
  are logged. Diagnostic logs include interaction/guild/channel/user IDs and command names, **never raw
  `comment` text**. `allowed_mentions=AllowedMentions.none()` is set on the client and every send/edit helper.
- **Intents & DM policy:** least-privilege `Intents(guilds=True)`, `max_messages=None`. Commands explicitly
  allow both guild and DM contexts (`allowed_contexts(guilds=True, dms=True, private_channels=True)` with
  `DM_PERMISSION = True` in `bot.py`). Server admins can restrict commands per channel/role using Discord's
  built-in Integration permissions.
- **Discord Developer Portal URLs (manual portal step):** in **General Information**, enter:
  - `Privacy Policy URL`: `https://github.com/VassilisRoussochatzakis/MythodesServitor/blob/main/privacy.txt`
  - `Terms of Service URL`: `https://github.com/VassilisRoussochatzakis/MythodesServitor/blob/main/terms_of_use.txt`
  The Terms file already links to the Privacy Policy URL above.

## 5. Continuous integration and automated updates

`.github/workflows/ci.yml` runs on every push and pull request:

- **Tests** across Python `3.12` and `3.13` using the locked dependency set (`uv sync --frozen --group dev`).
- **Lint and format:** `ruff check .` and `ruff format --check .` (`E`, `F`, `I`, `UP`, `B`, `SIM` ruleset).
- **Types:** `mypy .` (strict on rules/validation modules; permissive on test mocks).
- **Security:** `pip-audit` against locked runtime requirements, `gitleaks` secret scanning over full git
  history, a check that `constants.py` / `.env` are not tracked in git, and `uv lock --check`.
- **Dependabot** (`.github/dependabot.yml`) opens weekly dependency PRs for Python dependencies and GitHub Actions.

## 6. Rules, policies, and licensing

- **Rules reference and rulebook pins:** [RULES.md](RULES.md) — pins core Tiered Test rules to
  `RPG-Code` `Mythodes_Akmon/chapters/Skills.typ` commit `6e8614c94f56cc5951c422b6f848878abe505581`, pins
  revised Supporting Skills baselines by commit, and documents deliberate deviations (notably **Fumbles always
  stay Fumbles**, including the rules' Ward worked example which lifts a Fumble).
- **Policies:** [privacy.txt](privacy.txt), [terms_of_use.txt](terms_of_use.txt) — kept synchronized with
  features (Discord user IDs restrict setup and result row controls, change logs record clicker mentions
  without pings, cooldowns use transient memory only, no database or profile storage).
- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md).
- **Licensing:** Proprietary / all rights reserved unless otherwise stated by the copyright owner. Rights in
  the bot's original software, branding, and documentation remain with their respective owners, as stated in
  `terms_of_use.txt`. No open-source license grant is implied; please contact the owner before redistributing
  or relicensing code, and review `CONTRIBUTING.md` before submitting pull requests. Third-party software
  (`discord.py`, etc.) and game materials remain under their own licenses/rights.

## 7. Contact and support

- **Email:** `vassilisr1993@gmail.com` (matches the contact in `privacy.txt` and `terms_of_use.txt`).
- **Bugs / feature requests:** https://github.com/VassilisRoussochatzakis/MythodesServitor/issues
  (structured issue templates are provided in `.github/ISSUE_TEMPLATE/`). Do not post bot tokens or
  private credentials in issues or Discord channels.
