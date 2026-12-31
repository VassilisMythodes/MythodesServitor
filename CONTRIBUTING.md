# Contributing to Mythodes Servitor

Thanks for helping improve Mythodes Servitor. This project values rule accuracy, predictable Discord
behavior, and privacy-preserving defaults.

## Development setup

Requires **Python 3.12+** (`pyproject.toml` `requires-python = ">=3.12"`).

With `uv` (recommended, uses committed `uv.lock`):

```bash
uv sync --frozen --group dev
uv run python -m unittest discover -v
```

With standard `venv` and `pip`:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install ruff mypy hypothesis pip-audit
python -m unittest discover -v
```

Tests run completely offline — they do **not** need `constants.py`, a Discord token, or network access.

## Required checks before opening a pull request

Run all of these and make sure they pass:

```bash
python -m unittest discover -v     # or pytest -q if you use pytest
ruff check .
ruff format --check .
mypy .
uv lock --check                    # if you changed pyproject.toml dependencies: run `uv lock` first
```

Run `ruff format .` to apply formatting automatically. Keep `requirements.txt` aligned with direct
dependencies in `pyproject.toml` (runtime dependencies only in `requirements.txt`; dev tools belong in the
`dev` dependency group). Do **not** re-add `PyNaCl` unless voice support is actually implemented.

## Rules-change policy (read carefully)

Dice mechanics and tables are governed by a **pinned rulebook baseline**, not by memory or prose summaries:

1. **Cite the source.** Every PR that changes difficulty multipliers, tier thresholds, fixed 01–05 / 96–100
   rules, Supporting Skill behavior/tables, Fumble handling, or opposed tie-break rules must state the exact
   rulebook source (repository + file path + commit hash, or a versioned rulebook release and page/section).
2. **Update the pin explicitly if migrating.** Core Tiered Tests are pinned in `RULES.md` and
   `rolls.py` (`RULEBOOK_CORE_COMMIT`, `RULEBOOK_CORE_URL`). Supporting Skills are pinned by the baseline
   commits listed in `RULES.md` §1. A rulebook migration updates those pins, `RULES.md`, and the tests in
   the same PR — never leave the docs pointing at an older revision than the code implements.
3. **Tests must accompany rule changes.**
   - Add matching rulebook worked examples to `SUPPORT_EXAMPLES` / `TABLES` in `test_rolls.py` (with a
     comment citing the source example).
   - Add property or boundary tests in `test_properties.py` / `test_rolls.py` when changing math or invariants
     (rounding boundaries, `success` vs `tier`, `shift` bounds, tie-break matrix).
   - Assert on structured outcomes (`TestOutcome.tier`, `Step` kinds/order) for mechanics tests and reserve
     prose assertions for a small set of formatting tests.
   - **Deliberate deviations** (currently only documented ones, most importantly **Fumbles stay Fumbles**
     instead of the rules' Ward example lifting the Fumble) must be listed explicitly in `RULES.md` §4 with
     the reason and commit reference.
4. **Domain validation belongs in `rolls.py` / `validation.py`, not only in the UI.** Slash commands and
   modals may pre-check for friendly messages, but `perform_test`, `SupportSpec`, and `ParticipantSpec` must
   reject illegal inputs themselves so non-UI callers are never silently accepted.

## Code structure conventions

- **Rules (`rolls.py`):** pure mechanics returning structured `TestOutcome` / `OpposedOutcome` / `Step`
  objects; Markdown produced only by `format_*` / `describe_*` functions that escape user strings at render
  time via `text_utils.py`. No Discord network calls in `rolls.py`.
- **Support mechanics:** keyed by `SupportKind` and `SUPPORT_SPECS` metadata (`SupportSpecMeta`), with
  handlers registered in `_SUPPORT_HANDLERS` (asserted to cover every `SupportKind`). Never reintroduce
  stringly-typed `if/elif` ladders that silently ignore misspelled support names. Generate UI select options
  from `SupportKind` and `SUPPORT_SPECS` so labels, descriptions, validation, and rules cannot drift apart.
- **Drafts vs specs:** forms mutate `ParticipantDraft` (`skill_rating: int | None`); execution and
  `RollResultView` use validated `ParticipantSpec` (`skill_rating: int`) produced via `ParticipantDraft.to_spec()`
  which raises `ValidationError` listing user-friendly messages.
- **User text:** use `text_utils.py` helpers (`escape_inline`, `format_comment` for blockquoted comments,
  `button_label` for button labels ≤ 80 chars) in both previews and published results. Always pass
  `allowed_mentions=discord.AllowedMentions.none()` on sends and edits. Never log raw `comment` strings.

## Discord API constraints you must not break

- **Modals:** at most **5 top-level items** (`Label` containers); `Label` text ≤ 45 characters; `TextInput`
  lengths and `Select` limits respected (Select ≤ 25 options, option descriptions ≤ 100 characters).
  `ParticipantModal` already has 5 items — **do not add fields directly to it**; put extra fields in a
  separate modal (like `AdvancedModal` or `SupportModal`) or reorganize screens.
- **Buttons / components:** at most **5 action rows** per message and **5 buttons per row**; button labels
  1–80 characters and single-line (sanitised with `text_utils.button_label`). Keep action rows (0, 1) and the
  utility row (row 2) within these limits.
- **Views and modals need a running event loop** in `discord.py` 2.6+ — construct them inside async functions
  in tests (`unittest.IsolatedAsyncioTestCase`).
- **Modal lifecycle:** rejected modals must `self.stop()` because base `Modal._scheduled_task` does not stop
  them when `interaction_check()` returns `False`. Stop/clean up tracked `open_modals` when closing setups.
- **Timeouts and cleanup edits:** prefer `edit_message_bot_first` (`channel.fetch_message` → bot-token
  `Message.edit`) rather than expiring interaction webhook tokens, and never raise exceptions from
  `on_timeout` or `on_error` cleanup paths.
- **Command sync:** **never** call `tree.sync()` in `setup_hook` or startup. Use
  `python -m sync_commands --guild ...` (dev) or `python -m sync_commands --global` (production).
- **Client creation:** build clients via `create_client()`; never instantiate a client or read `constants.py`
  at module import time.

## Privacy and policy synchronization

Before adding **any** stateful persistence (saved presets, guild settings stored on disk/DB, analytics) or
changing how user IDs / names / inputs are displayed or logged:

1. Update `privacy.txt` (and `terms_of_use.txt` if disclaimers or user obligations change) to state what is
   stored, where, for how long, and how users can delete it.
2. Update the **Effective Date** in those files.
3. Provide deletion commands/mechanisms for any persisted user data.
4. Update `README.md` and `RULES.md` so feature descriptions, sample outputs, and control rules match.

Never commit `constants.py`, `.env`, tokens, or real server member data. See `.gitignore` and CI's
credential-tracking check.

## Pull request etiquette

- Keep PRs focused; describe what changed and why, with rulebook citations for rules changes.
- CI (`.github/workflows/ci.yml`) runs unit/lifecycle/property tests on Python 3.12 and 3.13, `ruff`, `mypy`,
  `pip-audit`, `gitleaks`, and credential-file checks. All checks must pass before merge.
- By submitting a pull request, you confirm you have the right to contribute your changes and agree they
  are licensed under the same terms as the project (proprietary / all rights reserved by the copyright
  holder unless explicitly agreed otherwise — see `README.md` and `terms_of_use.txt`).
