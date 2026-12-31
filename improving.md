# Improving Mythodes Servitor

This document collects prioritized, actionable recommendations for improving Mythodes Servitor's security, correctness, reliability, user experience, and maintainability.

It is based on a review of the repository at commit `97b4129` (`bot.py`, `rolls.py`, `roll_ui.py`, `constants.py`, tests, `requirements.txt`, and policy files) with Python 3.12 and `discord.py` 2.6.4.

## Baseline and verification

- **Tests:** All 17 existing offline tests pass (`python -m unittest -v test_rolls.py test_interactions.py`).
- **Credentials in git:** `constants.py` is untracked, listed in `.gitignore`, and does **not** appear in git history (`git log --all -- constants.py` is empty). Its plaintext contents and compiled bytecode are, however, still exposed on the local machine (see [1.1](#11-p0--rotate-and-externalize-the-bot-token)).
- **Verification method:** Findings marked as bugs or risks were checked against code paths, Discord command payloads (`command.to_dict(...)`), `discord.py` 2.6.4 internals, or small offline reproductions. Items in Section 5 are **product decisions and feature ideas**, not confirmed defects.

### Priority and effort legend

| Label | Meaning |
| --- | --- |
| **P1** | High: user-facing correctness, trust/safety, or major failure modes |
| **P2** | Medium: reliability, operations, maintainability, and core UX quality |
| **P3** | Low / optional: polish, nice-to-have features, and longer-term ideas |
| **S / M / L** | Rough effort: Small (hours), Medium (a day or two), Large (multi-day feature) |

## What already works well (keep these patterns)

- **Good privacy defaults on Discord messages:** `allowed_mentions=discord.AllowedMentions.none()` is set on the client and in message helpers (`bot.py:17`, `roll_ui.py:492`), preventing user-supplied names or comments from pinging users or `@everyone`.
- **Owner checks on guided setup:** `RollSetupView.interaction_check` restricts setup buttons and modals to the user who started them (`roll_ui.py:321-330`), and setup panels are ephemeral.
- **Draft preservation on validation errors:** Invalid modal submissions save drafts and prefill them when the user reopens the form (`roll_ui.py:145-166`), which is much friendlier than discarding input.
- **Concurrency guards with rollback:** `RollSetupView.submit_roll` (`roll_ui.py:447-454`) and `RollResultView.change` (`roll_ui.py:565-581`) mutate state before the first `await` to block double clicks, and `change` rolls back state and buttons if Discord rejects the edit.
- **Modal-first setup is not deferred:** `/tiered` opens its modal directly without an illegal defer-then-modal sequence, and expiry error `10062` is logged with useful diagnostics instead of retrying a dead token (`bot.py:29-33`, `roll_ui.py:21-34`).
- **Strong rule-table tests:** Tier thresholds, flip permutations, and the rules' worked supporting-skill examples are checked directly in `test_rolls.py`.

## Top priorities at a glance

| Priority | Effort | Recommendation | Primary location |
| --- | --- | --- | --- |
| P1 | S | Escape Markdown and sanitize newlines in published names, skills, and comments | `rolls.py:185-204,208-317,365-435` |
| P1 | S | Enforce manual roll range `1..100` on slash commands and in the domain layer | `bot.py:60,97,101`, `rolls.py:86,208` |
| P1 | S | Add a concise explanation of result buttons on public result messages | `roll_ui.py:496-546` |
| P1 | M | Decide and enforce who can use public Reroll / Flip / Force buttons | `roll_ui.py:496-585` |
| P1 | S | Reply to users on non-expiry command and view errors instead of only logging | `bot.py:28-33`, `roll_ui.py:592-594` |
| P1 | M | Make `Support` safe outside guided UI (default rolls `IndexError`, unknown kinds ignored) | `rolls.py:68-73,225-332` |
| P1 | S | Move global command sync out of every startup and support dev-guild sync | `bot.py:20-21` |
| P2 | S | Fix hidden `modifier` in published results when difficulty is Standard | `rolls.py:190-196` |
| P2 | M | Add CI (tests, lint, types, dependency and secret scanning) and fill `README.md` | `.github/`, `README.md` |

---

## 1. Security, Privacy, and Abuse Resistance

### 1.2 P1 — Escape user text in published results and button labels
**Effort:** S · **Where:** `rolls.py:185-204,228-235,347-435`, `roll_ui.py:518-521,564-567`

**Problem**
`RollSetupView.participant_summary` escapes Markdown (`roll_ui.py:338-356,375`), but the **published** result strings interpolate user-controlled fields directly into Markdown:
- `name` (`your_name`, `opponent_name`, modal name, and Discord display name)
- `skill_name` and supporting-skill `names`
- `comment`

Only `allowed_mentions` prevents pings; it does **not** prevent Markdown formatting injection. For example, a name containing newlines and `# Heading` or `**` produces headings or fake result lines inside the bot's authoritative-looking message, and a crafted `comment` can inject fake winner lines or blockquotes. Newlines in slash-supplied names also flow into button labels (`f"{actor.name[:30]}: {action}"` at `roll_ui.py:521`), which can produce malformed-looking or rejected buttons.

**Recommendations**
- Centralize user-text sanitization in one helper used by both previews and final output:
  - Escape Markdown with `discord.utils.escape_markdown(...)` when embedding user text inside bold labels such as `**{escape(name)}**`.
  - For single-line fields (character names, skill names, button labels), strip newlines and control characters (`" ".join(value.split())`) and cap button-label length safely.
  - For `comment` (multiline allowed), either escape Markdown or render it in a bounded blockquote with each line prefixed by `> ` so user text cannot break out into fake bot lines. Avoid wrapping arbitrary user text in triple-backtick fences without sanitizing backticks.
- Keep `allowed_mentions=AllowedMentions.none()` everywhere, including future buttons, embeds, and error messages.
- Add regression tests with names/comments containing `*`, `_`, `#`, `>`, backticks, `[link](https://example.com)`, `<@user_id>`, and `\n`.

---

### 1.3 P1 — Define and enforce who may use public result buttons
**Effort:** M (decision + implementation) · **Where:** `roll_ui.py:496-585`, `privacy.txt:15`

**Problem**
`RollResultView` docstring says *"each participant may once reroll, flip, or force the opponent to reroll"* (`roll_ui.py:497`), but in code:
- There is **no `interaction_check`** on `RollResultView`, and `Participant` stores only a display name — no Discord user ID.
- Anyone in the channel (or thread) can click `"Bob: Reroll"`, `"Bob: Flip"`, or `"Ann: Force Bob to reroll"` — even if Bob never agreed to participate or is away from keyboard.
- Clicking **any** button in a participant's row removes **all** of that row's buttons (`roll_ui.py:558-570`). Thus a troll can click through one participant's buttons immediately after a roll is posted and consume that participant's entire allowance.
- A participant on `Difficulty.AUTOMATIC` or `IMPOSSIBLE` gets no Reroll/Flip buttons for themselves, but still gets a **Force opponent to reroll** button (`roll_ui.py:515-523`, because the filter checks `target.difficulty`, not `actor.difficulty`). This may be intended, but it is undocumented.

**Recommendations (choose a model explicitly)**
1. **Trusted-table model (simplest):** Anyone in the channel may use the controls, and the UI explicitly says so on the message. This fits friendly home games but offers no protection against button griefing.
2. **Actor-bound model (recommended default):**
   - Give `Participant` an optional `user_id: int | None`.
   - Automatically bind the initiating user to `your`. Let a second user claim `opponent` via a **"Claim opponent side"** button (or bind to an optional `opponent_user` slash option).
   - In `RollResultView.interaction_check` (or per-button check), allow a participant's row only for its bound `user_id` (or unclaimed `opponent` before someone claims it), plus an optional GM/admin override.
   - Record the Discord user who triggered each change in `self.changes` (e.g. *"Reroll by <user>"* in addition to the affected character) for transparency.
3. Keep the in-memory double-click guard and rollback — they work well for same-process races — and combine them with rate limits (`discord.app_commands` cooldowns or per-message cooldown timestamps) so repeated API clicks cannot spam error replies.

This aligns the UI with `privacy.txt:15`, which already describes Discord user IDs being used to restrict controls.

---

### 1.4 P2 — Use least-privilege intents, cooldowns, and an explicit DM policy
**Effort:** S–M · **Where:** `bot.py:24,42-131`

**Observations**
- `intents = discord.Intents.default()` enables message-related intents (guild/DM messages, reactions, etc.) and message caching even though the bot only uses application commands and components. `discord.py` also caches messages by default (`max_messages=1000`), retaining unnecessary data in memory.
- `/ping`, `/tiered`, and `/opposed` have **no cooldowns**. A user can script slash commands to flood a channel with long public rolls and cause the bot to hit Discord HTTP rate limits.
- All commands currently serialize with `"dm_permission": true` (Discord's default). That may be fine, but it should be an explicit decision rather than an accident.

**Recommendations**
- Use minimal intents (e.g. `discord.Intents(guilds=True)` — verify behavior in staging, since command interactions arrive without message-content intents) and disable or minimize message caching with `max_messages=None`.
- Add per-user cooldowns (`@app_commands.checks.cooldown(1, 2.0, key=lambda i: i.user.id)` or burst-friendly equivalent) on public roll commands and higher frequency allowance on `/ping`; handle `app_commands.CommandOnCooldown` with an ephemeral reply stating remaining seconds.
- Explicitly set `dm_permission=False` on roll commands if tests should only happen in guild channels (server admins can also use Discord's built-in command permissions), or keep DMs supported and mention it in docs.

---

### 1.5 P2 — Keep privacy and terms documents synchronized with features
**Effort:** S per change · **Where:** `privacy.txt`, `terms_of_use.txt`

`privacy.txt` currently states:
- `"Your Discord user ID is used to restrict access to your setup controls."` (`privacy.txt:15`)
- `"The bot does not save user profiles, command histories, or roll results to a separate database or application data files."` (`privacy.txt:29`)
- `"The bot does not maintain usage analytics tracking how frequently or how long individual users use it."` (`privacy.txt:12`)

Several natural improvements — persistent roll buttons across restarts, saved character presets, server-level settings (such as disabling manual rolls), command usage analytics, or logging full command arguments — would change those statements.

**Recommendation:** Before shipping any stateful persistence, guild configuration, or usage analytics:
- Update `privacy.txt` (and `terms_of_use.txt` if behavior/disclaimers change) to describe what is stored, where, for how long, and how users delete it.
- Update the Effective Date in both documents when changed.
- Provide a deletion mechanism (e.g. `/settings clear` or `/preset delete`) if user profiles or presets are saved.

---

## 2. Correctness, Validation, and Rules Integrity

### 2.1 P1 — Enforce manual-roll and skill validation on every entry point
**Effort:** S for roll bounds (M for full domain policy) · **Where:** `bot.py:55-63,92-106`, `rolls.py:76-83,86-161,208-225`, `roll_ui.py:46-77`

**Problem**
Guided setup validates manual rolls through `parse_roll` (`1 <= roll <= 100`, `roll_ui.py:62-66`), but quick slash parameters `roll` (`bot.py:60`), `your_roll` (`bot.py:97`), and `opponent_roll` (`bot.py:101`) are plain `Optional[int]` with no range constraint and no domain check. Offline reproductions confirmed:

- `build_tiered_result(50, roll=0)` → `**Critical Success**!` ("rolled: **0**")
- `build_tiered_result(50, roll=101)` → `**Serious Failure**!` ("rolled: **101**")
- `build_tiered_result(-100, roll=5)` → `**Standard Success**!` against a target of `-100`

Other inconsistencies:
- `parse_integer` allows negative skill ratings and reports `"such as 65 or -10"` for every field, including skill rating (`roll_ui.py:56`).
- `RollResultView` can be constructed with `Participant("Ann")` where `skill_rating is None`: `sides` filters it out so no buttons render, then `.text()` passes `None` into `modify_skill_rating` and raises `TypeError` (`roll_ui.py:515,528-532`).
- Slash parameters `difficulty: Optional[Difficulty] = Difficulty.STANDARD` and `modifier: Optional[int] = 0` (`bot.py:58-59,95-100`) claim `None` is acceptable even though `Participant` expects a `Difficulty` and an `int`.

**Recommendations**
1. Constrain slash arguments in Discord's UI:
   ```python
   roll: Optional[app_commands.Range[int, 1, 100]] = None
   your_roll: Optional[app_commands.Range[int, 1, 100]] = None
   opponent_roll: Optional[app_commands.Range[int, 1, 100]] = None
   ```
   Update descriptions from `"Force a specific roll"` to `"Manual d100 result (1-100); leave blank for a random roll"`.
2. **Do not rely on Discord option constraints alone.** Also validate in `perform_test` (or a domain-level request validator) that any supplied manual roll is an `int` in `1..100` (rejecting booleans too), raising `ValueError` with a clear message. Slash commands, modals, buttons, and future callers then share one rule.
3. Decide sensible skill-rating policy (for example `0 <= rating` or an explicit warning for negative skill ratings, with an upper bound such as `999` — keeping `>100` valid because tests use ratings like `101`). Make field-specific error messages (`"Skill rating must be a non-negative whole number"` vs `"Modifier must be a whole number, such as 10 or -10"`).
4. Validate non-`None` skill ratings in `RollResultView.__init__` (raise `ValueError` if missing) and use non-`Optional` annotations for non-`None` default parameters (`difficulty: Difficulty = Difficulty.STANDARD`, `modifier: int = 0`).

---

### 2.2 P1 — Make Supporting Skills safe and self-contained outside guided UI
**Effort:** M · **Where:** `rolls.py:35-73,208-333`, `roll_ui.py:69-76,503-510`

**Problem**
Supporting Skills only work reliably today because `RollResultView.__init__` secretly patches them before use (`roll_ui.py:506-509`). Offline tests confirmed:

1. **`IndexError` on default `Support` instances:** `Support` defaults `rolls` to `[]` (`rolls.py:73`). Calling `perform_test(..., support=Support("Mend", [60]))` or `Support("Foretelling", [80])` raises `IndexError` at `support.rolls[i]` (`rolls.py:231`) as soon as a separate supporting die is read. `Empowering` appears fine when the main roll fails, then also raises `IndexError` when the main roll succeeds and it tries to roll.
2. **Unknown support kinds are silently accepted:**
   - `support_problem(50, Difficulty.STANDARD, Support("NotARealSupport", [20]))` returns `None` (`rolls.py:320-330`).
   - `perform_test` matches `kind` against hardcoded string literals, falls through every `if/elif` branch, and silently runs a plain test with no support effect (`rolls.py:240-313`).
3. **Domain rules live only in UI validation:** `support_problem` (rating relation, harder-than-Standard for Gambit, no-roll difficulties) is only called from `RollSetupView.submit_roll` (`roll_ui.py:440-446`). Direct calls to `perform_test` or `build_tiered_result` with a `Support` do not enforce it.
4. **Hidden coupling with reroll semantics:** `parse_support` creates `Support` with `rolls=[]`, and `RollResultView` replaces them with pre-rolled lists. Pre-rolls are generated for all supports at view creation, even supports that may never be rolled.

**Recommendations**
- Separate **what the user configured** from **the dice rolled for an attempt**:
  - Immutable `SupportSpec(kind: SupportKind, ratings: tuple[int, ...], names: tuple[str, ...])` for input.
  - Per-attempt roll values generated or supplied by the engine (or an explicit `rng` / roll provider), never read from an uninitialized list on user input.
- Have `perform_test` (or a validated test-request builder it calls) invoke `support_problem` — or raise a domain `InvalidSupportError` — so invalid supports cannot run silently from non-UI callers.
- Use `SupportKind(str, Enum)` (or a registry key type) instead of raw strings so misspellings fail at construction/deserialization rather than being ignored.
- Lazy-roll supporting dice **only when a support is actually tested**, and pass explicit roll state into reroll logic so the behavior on reroll (fixed support dice vs rerolled support dice) is deliberate and documented.

---

### 2.3 P2 — Show modifiers in published results when difficulty is Standard
**Effort:** S · **Where:** `rolls.py:185-200`

**Problem**
`describe_roll` only adds the `(original: ..., modifier: ..., difficulty: ...)` suffix when `difficulty != Difficulty.STANDARD` (`rolls.py:190`).

Reproduction:
```python
build_tiered_result(50, modifier=10, roll=40, your_name="Alice")
# -> **Alice** rolled: **40** with a target of **60**
#    **Standard Success**!
```
The player sees a target of **60** when they entered skill **50**, with no visible explanation of the `+10` modifier. This also affects `perform_test` calls where support changes difficulty or leaves it Standard with a modifier.

**Recommendation:** Show details whenever **any** non-default input affected the target:
```python
if difficulty != Difficulty.STANDARD or modifier:
```
and include the original skill rating whenever `original_skill_rating` differs from the final target (or whenever `modifier` or non-Standard difficulty is present). Even better, show a compact formula for non-trivial targets, e.g. `(50 + 10) × Easy (1.5) → 90` (or `50 + 10 = 60` at Standard).

---

### 2.4 P2 — Separate display rolls from tie-break values and clarify opposed ties
**Effort:** M · **Where:** `rolls.py:314-317,386-431`

**Problem**
`results["roll"]` is overloaded with special values:
- `None` for no-roll difficulties (`AUTOMATIC`, `IMPOSSIBLE`) and automatic Fumble from a failed Foretelling/Gambit (`rolls.py:252-253`).
- `0` when support grants a success on a failed roll (`tie_roll = 0 ...`, `rolls.py:315`) so it cannot beat a real positive d100 roll in ties.

In `build_opposed_result` (`rolls.py:388-421`):
1. Parameters `opponent_skill_rating` and `your_skill_rating` are **overwritten with the modified `target`** returned by `perform_test` (`rolls.py:388,395`). The tie-break comment says `"break a tied tier using skill ratings"` (`rolls.py:412`), but lines 418–421 compare modified targets, not base skill ratings.
2. Two support-granted successes (for example two Redeem successes, or a Redeem success vs another support-granted success at the same Tier) both end up with `roll == 0`. Because `0 is not None`, `both_rolled` is `True` (`rolls.py:413`), neither roll comparison wins, and it falls through to comparing the modified targets. Whether two granted successes should be decided by target/skill, be a true tie, or follow another rule is not tested.
3. Cases such as `AUTOMATIC` (Tier 6 Grand Success, `roll=None`) tying a naturally rolled Grand Success, or Foretelling-fumble `roll=None` outcomes, have no dedicated tie-break tests. (Both-fail and both-Fumble cases are grouped under `"both fail"`, which is fine.)

**Recommendations**
- Model tie-break inputs explicitly on a result type instead of overloading `roll` with `0`/`None` sentinels, for example:
  ```python
  @dataclass(frozen=True)
  class TestOutcome:
      tier: Tier
      success: bool
      roll: int | None  # the d100 value, or None if never rolled / not used
      tiebreak_roll: int | None  # value used for opposed roll comparison, if eligible
      target: int
      base_skill: int
      modifier: int
      difficulty: Difficulty
  ```
- Never overwrite `your_skill_rating` with `target`; keep `base_skill`, `modifier`, and `target` distinct so tie-break rules clearly reference one of them.
- Write an explicit tie-break decision table (and confirm against the rulebook) covering: normal roll, support-granted success, `Usurping` same-roll result, `Mirror` flipped roll, `AUTOMATIC`, `IMPOSSIBLE`, and support-caused automatic Fumble. Add pairwise tests for every combination.

---

### 2.5 P3 — Tighten difficulty arithmetic and ordering representation
**Effort:** S–M · **Where:** `rolls.py:11-20,76-83,173-178,329`

**Problem**
- `Difficulty` uses floats as rules multipliers (`0.1`, `2 / 3`, `100.0`). `modify_skill_rating` converts floats via `Fraction(str(difficulty.value))` and special-cases `HARD` (`Fraction(2, 3)`), while `support_problem` compares floats (`difficulty.value >= Difficulty.STANDARD.value` at `rolls.py:329`).
- `shift` (`rolls.py:173-178`) relies on `list(Difficulty)` — i.e. class declaration order — being the exact ladder from Impossible to Automatic. Reordering enum members for cosmetic reasons would silently change game rules.

**Recommendations**
- Define an explicit, named ladder constant `DIFFICULTY_LADDER: tuple[Difficulty, ...]` and `DIFFICULTY_STEPS` or index map derived from it, with a comment explaining it is gameplay order.
- Store exact `Fraction` multipliers in a lookup table (`DIFFICULTY_MULTIPLIER: dict[Difficulty, Fraction]`), with `None` for `IMPOSSIBLE` / `AUTOMATIC` (no-roll difficulties), rather than float round-trips and special cases. Use `difficulty` enum membership / ladder index instead of float comparisons.
- Replace `tiered == False` (`rolls.py:128`, PEP 8 prefers `not tiered`) — and consider whether the untested-in-production non-tiered branch of `resolve_test` is still needed. Every production caller passes `tiered=True` (`rolls.py:218,231,255`), so either test it thoroughly or remove dead branching.

---

### 2.6 P2 — Pin the rulebook source and document intentional deviations
**Effort:** S · **Where:** `test_rolls.py:1,49`, `README.md`

`test_rolls.py` cites `Mythodes_Akmon/Skills.typ`, and recent commits mention *revised* Foretelling and Gambit tables plus keeping Fumbles as Fumbles. `test_rolls.py:49` explicitly notes a rulebook worked example where Ward lifts a Fumble, whereas this bot deliberately keeps Fumbles as Fumbles (`# The rules' example lifts this Fumble, but Fumbles always stay Fumbles.`).

**Recommendations**
- Pin the rulebook reference in docs/tests with a **specific version, commit hash, or release tag and URL** so future rulebook edits are an explicit migration task, not silent drift.
- Add a short `RULES.md` (or README section) listing:
  - exact difficulty multipliers and rounding (`ceil`);
  - fixed outcomes for 96–100 and 01–05;
  - the rules' Fumble policy and any deliberate deviations from examples in the source text;
  - how opposed ties, granted successes, and manual reroll/flip buttons work.

---

## 3. Reliability, Discord API Usage, and Operations

### 3.1 P1 — Reply to users on command and view errors instead of only logging
**Effort:** M · **Where:** `bot.py:28-33`, `roll_ui.py:471-484,592-594`

**Problem**
`on_app_command_error` handles expiry `10062` and otherwise calls `app_commands.CommandTree.on_error(client.tree, interaction, error)` (`bot.py:33`). In `discord.py` 2.6.4, the default `CommandTree.on_error` **only logs the exception** — it sends nothing to Discord.

Consequences:
- On slash commands, users see Discord's generic *"The application did not respond"* after 3 seconds even for ordinary bugs, permission failures (`Forbidden`), or invalid-form errors (`HTTPException` 50035), with no explanation.
- Future `app_commands.CheckFailure` or cooldown errors (`CommandOnCooldown`, `MissingPermissions`) will also silently fall into default logging unless handled.
- `RollResultView.on_error` (`roll_ui.py:592-594`) likewise delegates to `super().on_error`, which only logs. By contrast, `RollSetupView.on_error` (`roll_ui.py:471-484`) already sends a friendly ephemeral message — the two views behave inconsistently.

**Recommendations**
- Extend `on_app_command_error` to handle expected app-command errors explicitly and reply ephemerally (only if `not interaction.response.is_done()`, otherwise `interaction.followup.send(..., ephemeral=True)` wrapped in `discord.HTTPException` handling):
  - `app_commands.CommandOnCooldown` → retry-after seconds;
  - `app_commands.MissingPermissions` / `BotMissingPermissions` / `Forbidden` → clear permission guidance;
  - `app_commands.CheckFailure` → generic ephemeral not-allowed message (or `error` message for custom checks);
  - `discord.NotFound` with code `10062` → keep existing `log_expired_interaction` behavior;
  - other `discord.NotFound` (e.g. `10008` deleted message) → short ephemeral notice if possible, log context;
  - unexpected exceptions → log full exception info with `interaction.id`, command name, guild/channel IDs (avoid logging raw `comment` text unnecessarily), and send `"Something went wrong running that roll. Please try again."` ephemerally.
- Give `RollResultView.on_error` the same ephemeral error reporting as `RollSetupView.on_error` (sharing one helper), while still ignoring unrecoverable `10062` without retries.
- Update `test_interactions.py:149-157` (`test_other_command_errors_keep_default_handler`), which currently asserts the log-only default handler is used.

---

### 3.2 P1 — Stop global command sync from running unconditionally at startup
**Effort:** S–M · **Where:** `bot.py:20-21`

**Problem**
`setup_hook` calls `await self.tree.sync()` with no guild argument on every boot. That performs a bulk overwrite of **all global commands** each time:
- Global command changes can take up to an hour to propagate to Discord clients, confusing developers who restart and expect edits to appear.
- Every restart consumes global command-write rate budget (Discord enforces daily global command limits); many restarts can cause rate-limit failures.
- If `tree.sync()` raises `HTTPException` (rate limit, outage, or invalid payload after an edit), startup aborts.
- A dev/staging instance using the same application ID overwrites production commands, and vice versa.

**Recommendations**
- Move syncing out of normal startup into an explicit command/CLI entry point (e.g. `python -m bot.sync --guild 123...` for development, `--global` for production, run deliberately or in deploy CI).
- If automatic sync is kept, compare the computed command payloads against Discord's current commands (`tree.fetch_commands()` / HTTP GET) and only call `tree.sync()` when changed, wrapped in exception handling that logs and allows the bot to start.
- Use **guild-scoped sync** (`tree.sync(guild=discord.Object(id=DEV_GUILD_ID))`) for development and staging because guild commands update instantly; reserve global sync for production releases.
- Keep `@client.tree.command()` registered on one `CommandTree` instance owned by the client, and instantiate the client inside a factory (`create_client()`) rather than at import time.

---

### 3.3 P2 — Decide button lifecycle across restarts, play-by-post, and modal timeouts
**Effort:** M–L depending on scope · **Where:** `roll_ui.py:18,79-95,461-470,499-510,548-554,586-590`

**In-memory views (`# ponytail` note at `roll_ui.py:500-501`)**
- Both `RollSetupView` and `RollResultView` live only in memory (`SETUP_TIMEOUT = 600`) with auto-generated random `custom_id`s for `RollResultView` buttons.
- After a bot restart or deploy, buttons still visible on existing Discord messages are no longer registered. Clicking them yields Discord's generic interaction failure, and their 10-minute cleanup never runs, leaving stale buttons permanently on old messages.

**Modal timeout behavior**
- `SetupModal` passes `timeout=SETUP_TIMEOUT` (`roll_ui.py:81`). In `discord.py`, when a `Modal`'s timeout fires, it is removed from `ViewStore._modals`. If a user leaves a modal open for 10+ minutes and submits it, `ViewStore.dispatch_modal` discards the unknown `custom_id` and the user gets a generic Discord failure with no draft saved.
- Also, time spent typing inside a modal does **not** refresh `RollSetupView`'s timeout (only view button interactions and modal submissions themselves run on separate objects — modal submission refreshes the modal's timeout, not `RollSetupView`'s). A user can therefore submit an active modal and be told `"This setup has closed"` without having `on_submit` save the draft.

**Recommendations**
1. **Choose a persistence target based on real usage:**
   - If buttons are meant for live sessions only (10 minutes is enough): keep non-persistent views, but on graceful shutdown (`close()`) best-effort remove or disable buttons on active tracked messages, and clearly tell users in docs that restarting the bot disables old buttons.
   - If buttons must survive restarts or support play-by-post: implement **persistent views** (`timeout=None`, deterministic `custom_id`s such as `roll:change:<session_id>:<action>`, registered via `client.add_view(...)` in `setup_hook` or `DynamicItem`). Store minimal session state keyed by message/session ID in SQLite (or a small database), and store an explicit expiry timestamp so old buttons can report `"This roll's controls have expired"` and clean themselves up.
2. **Use bot-token message edits for long-lived views:** `RollResultView.on_timeout` uses `self.interaction.edit_original_response(view=None)` (`roll_ui.py:588`). Interaction webhook tokens expire after 15 minutes. That works today only because timeout is 10 minutes from the last button click. Persistent views (`timeout=None`) or timeouts >15 minutes will fail to edit via `edit_original_response`; use `interaction.message.edit(...)` / bot REST `channel.fetch_message(message_id)` for bot-authored messages instead.
3. **Improve modal lifecycle hygiene:**
   - Track open modals on `RollSetupView` and explicitly `modal.stop()` them when the setup is rolled, cancelled, or times out.
   - If you set modal `timeout=None` so late submissions reach `RollSetupView.interaction_check` and receive a friendly ephemeral `"setup closed"` message, **always `self.stop()` rejected modals** in the rejection path — in `discord.py`, returning early from `Modal._scheduled_task` on `interaction_check() == False` does **not** call `stop()`, so repeatedly rejected modals otherwise linger in memory.
   - Alternatively keep modal timeouts, implement `SetupModal.on_timeout` to clean up references, and mention in the footer that time spent inside a modal counts toward the 10-minute limit.

---

### 3.4 P2 — Prevent duplicate bot instances and harden timeout cleanup
**Effort:** S–M · **Where:** `roll_ui.py:21-34,461-470,586-590`

**Problem**
- `log_expired_interaction` itself points out that an opened form rejecting with `10062` can mean **another bot instance handled it** (`roll_ui.py:28-29`). Two processes connected with the same token both receive interactions; only one can respond to a given initial interaction, causing random setup/modal failures.
- Both `on_timeout` methods catch `discord.HTTPException` and silently `pass` (`roll_ui.py:468-469,589-590`), leaving stale buttons with no diagnostics.
- `RollSetupView.on_timeout` calls `self.message.edit(...)` on an `InteractionMessage` (`roll_ui.py:465`). In `discord.py` 2.6, `InteractionMessage.edit` uses the interaction **webhook token**. Because view timeout refreshes on button interactions (`BaseView._scheduled_task`), a view last touched by a button at minute 14 (whose panel `self.message` was last created/updated at minute 1) can time out at minute 24 — well past the 15-minute token lifetime of `self.message`. Cleanup then fails silently and the ephemeral panel keeps enabled-looking buttons.

**Recommendations**
- Enforce **single-instance operation per token** in deployment (one container/replica, restart policy `unless-stopped`/`always` without overlapping replicas during rolling deploys, or a distributed advisory lock such as PostgreSQL advisory locks if running in an environment where replicas could overlap). Use a separate Discord application for local dev.
- For timeout cleanup edits, prefer editing via the bot token (`interaction.channel.fetch_message(message_id)` / stored `message_id` + `channel_id`) rather than expiring webhook tokens, or cap maximum absolute view lifetime below the webhook expiry window.
- Log cleanup failures at `debug` or `info` level with the message ID and status code rather than bare `pass` (keep `pass` for deleted messages `10008` and unknown webhooks `10015` if expected).

---

### 3.5 P2 — Add structured logging, a client factory, and graceful startup/shutdown
**Effort:** S–M · **Where:** `bot.py:11-44,131-132`, `test_interactions.py:14-16`

**Problem**
- Token import and client construction happen at module import time (`bot.py:2,25`). Tests must patch `sys.modules["constants"]` just to import commands.
- `on_ready` uses `print` (`bot.py:38-39`), and there is no logging configuration (`logging.basicConfig` or handler setup), no `on_disconnect`/`on_resumed` visibility, and no exception alerts for unexpected background task failures.
- `log_expired_interaction` logs potentially useful warning context on every expired interaction; without a configured logging pipeline it relies on Python's last-resort stderr handler.

**Recommendations**
- Introduce `create_client(intents: discord.Intents | None = None) -> MyClient` (rename `MyClient` to `ServitorClient`) and a `main()` entry point that reads env config, configures logging, and runs `client.run(token)` only under `if __name__ == "__main__":`. Tests can then import `bot` and `create_client` cleanly without patching modules.
- Configure structured logging (`logging.basicConfig(level=logging.INFO, format=...)`, or JSON logs if the hosting platform collects them), with separate loggers for rules errors vs Discord API transport errors.
- Log reconnects/resumes (`on_resumed`, `on_disconnect` at debug/info) and HTTP rate-limit events if rate limits become an operational concern.
- Make sure diagnostic logs exclude full `comment` strings and tokens by default (redact filter for any token-like patterns), consistent with `privacy.txt`.
- Handle `discord.HTTPException` around nonessential startup tasks so transient Discord outages do not put the process into a crash loop.

---

### 3.6 P2 — Modernize dependency packaging and clean up unused packages
**Effort:** S · **Where:** `requirements.txt`, `pythonenv/pyvenv.cfg`

**Problem**
- `requirements.txt` mixes direct dependencies (`discord.py`, `PyNaCl`) with every transitive dependency pinned flat (`aiohttp`, `yarl`, `attrs`, etc.). Updating `discord.py` by hand requires manually reconciling transitive pins.
- `PyNaCl==1.5.0` is pinned even though the bot has no voice functionality (`discord.py` only needs PyNaCl for voice encryption). Extra native dependencies increase build friction and supply-chain surface.
- Python version requirements are undocumented (`audioop-lts` marker hints at Python 3.13 consideration, while local venv is 3.12).

**Recommendations**
- Add `pyproject.toml` with project metadata (`requires-python = ">=3.11"` or `>=3.12`, matching what CI tests) and direct dependencies only:
  - runtime: `discord.py==2.6.4` (or a bounded range like `>=2.6.4,<3.0` with a lockfile for reproducible deploys);
  - optional dev dependency group: `pytest` (optional — `unittest` works fine), `ruff`, `mypy`, `pip-audit`, `hypothesis` (optional property testing).
- Keep using `uv` (the local `pythonenv` already has uv-style metadata) and commit `uv.lock` for reproducible deployments, or use `pip-tools` to compile `requirements.txt` from `pyproject.toml`.
- Remove `PyNaCl` unless voice features are planned.
- Enable Dependabot or Renovate for automated dependency update PRs and run `pip-audit` in CI.

---

## 4. Maintainability and Code Structure

### 4.1 P2 — Replace stringly typed support logic with a registry/strategy table
**Effort:** M · **Where:** `rolls.py:35-61,228-332`, `roll_ui.py:243-258`

Supporting-skill behavior is currently spread across several parallel structures keyed by string names:
- `SUPPORTS` (descriptions) and `HIGHER_SUPPORTS` (`rolls.py:35,52`);
- `FORETELLING` and `GAMBIT` tables (`rolls.py:55-61`);
- pre-roll timing tuple `("Reining", "Foretelling", "Gambit", "Ward", "Mirror")` (`rolls.py:240`);
- Fumble lookup tuple (`rolls.py:251`);
- large `if/elif` dispatch and skip tuples (`rolls.py:265-313`, e.g. `elif kind in ("Honing", "Empowering", "Temper") and main < S or ...` at `rolls.py:286`, where parentheses around the two `and` groups would make intent clearer);
- separate validation logic in `support_problem` (`rolls.py:320-331`).

Adding, renaming, or tweaking a support means remembering to update five or more places consistently, and typos are silently ignored.

**Recommendation**
- Define a `SupportKind(str, Enum)` with one metadata/strategy record per kind:
  ```python
  @dataclass(frozen=True)
  class SupportSpecMeta:
      summary: str
      relation: Literal["higher", "equal_or_lower"]
      timing: Literal["before_main", "same_roll", "after_success", "after_failure"]
      max_rolls: int = 1
  ```
- Register a handler function per mechanic (`def apply_honing(ctx) -> ...`, etc.) or small strategy classes for special cases (Foretelling, Gambit, Ward, Reining, Mirror, Rally).
- Generate modal select options from `SupportKind` / metadata so UI labels, validation, and rules engine cannot drift apart. Parenthesize boolean groupings until replaced.

---

### 4.2 P2 — Separate rules mechanics from Markdown formatting and view state
**Effort:** M–L · **Where:** `rolls.py` (especially `perform_test`, `describe_roll`, `build_*_result`), `roll_ui.py:46-76`

Right now `rolls.py` mixes pure dice/tier math with Discord-flavored Markdown string assembly (`**...**`, `*...*`, newlines, `→`), and `perform_test` appends narrative lines as side effects inside a nested closure (`supporting` mutates `lines`).

This causes several downstream issues:
- Tests assert ordering via string positions (`text.index("*" + kind)` at `test_rolls.py:100`), which breaks whenever copy or punctuation is polished.
- `results` is a plain `dict` with string keys (`results["result"]`, `results["success"]`), so typos and `None` vs `int` mistakes are only caught at runtime.
- Rendering changes (embeds, colors, localization, a future web/CLI frontend, or `/rules` previews) require editing rules code.

**Recommendation**
- Have the rules engine return a structured result/trace object, for example:
  ```python
  @dataclass(frozen=True)
  class Step:
      kind: str  # "main", "support", "support_skipped", "flip", "auto_fumble"
      label: str  # support kind / skill label (not user-unescaped markdown)
      target: int | None
      roll: int | None  # displayed die value
      tier: Tier | None
      note: str | None = None


  @dataclass(frozen=True)
  class TestOutcome:
      base_skill: int
      target: int
      difficulty: Difficulty
      modifier: int
      tier: Tier
      success: bool
      steps: tuple[Step, ...]
      tiebreak_roll: int | None
  ```
  plus an `OpposedOutcome(your: TestOutcome, opponent: TestOutcome | None, winner: ...)` for opposed comparisons.
- Put Markdown/embed rendering in a dedicated formatter module (or pure functions in `rolls.py` called `format_*` that only consume `TestOutcome`) and escape all user strings at the rendering boundary.
- Put `parse_integer`, `parse_roll`, and rating validators in a shared validation module used by slash commands, modals, and domain constructors (modals themselves can stay in `roll_ui.py` or move into a `ui/` package if the file keeps growing).

---

### 4.3 P3 — Split form state from validated domain state with static types
**Effort:** M · **Where:** `roll_ui.py:36-43,529`, `bot.py:55-127`

`Participant` allows `skill_rating: Optional[int]` everywhere, so types cannot distinguish a half-filled draft from a test that is ready to resolve (`roll_ui.py:529` passes `Optional[int]` to `build_tiered_result(skill_rating: int)`). Running `mypy` will flag several of these `Optional` mismatches once strict checking is enabled.

**Recommendation**
- Keep a mutable `ParticipantDraft` for forms (allows `None` skill rating, string drafts for in-progress fields).
- Convert to a validated `ParticipantSpec` with `skill_rating: int`, `modifier: int`, `roll: int | None` (validated 1–100), and `support: SupportSpec | None` via a single `to_spec() -> ParticipantSpec` method that raises a typed validation error listing user-friendly messages.
- Pass `ParticipantSpec` to `RollResultView` so `RollResultView` can never be constructed in a state where `result()` will raise `TypeError`.

---

## 5. User Experience and Product Features (Product Choices)

The items in this section are design and product recommendations. A few have correctness sub-points already proven above; the rest depend on how your group plays Mythodes.

### 5.1 P1 — Explain result controls and reroll semantics on the message itself
**Effort:** S · **Where:** `roll_ui.py:496-546`

**Problem**
The rules of the result buttons exist only in code comments and docstrings, never on the Discord message:
- Users are not told that **Reroll, Flip, and Force all share a single one-use allowance per side**: clicking Flip removes Reroll and Force for that side (`roll_ui.py:569-570`).
- Users are not told that **"Reroll" only rerolls the main d100**; supporting dice stay fixed across rerolls (`roll_ui.py:503-508`). For example, if `Mend` failed on its support roll, clicking Reroll keeps that exact same failing Mend roll for any subsequent failed main roll (`test_interactions.py:115-120` asserts support rolls are kept).
- Users are not told that an Automatic/Impossible participant can still Force the opponent to reroll (`roll_ui.py:515-523`).
- Clicking Roll twice quickly on setup can show `"This setup has closed. Run /... to start another test."` (`roll_ui.py:325-328`) to the person whose roll is currently being posted — accurate internally, confusing to a user who just sees a normal delay.

**Recommendations**
- Decide the intended reroll rule first: **"reroll main die only, keeping support dice"** vs **"reroll the whole test"**. If keeping support dice is the rules-correct choice (to prevent fishing for better support rolls or to lock in rolled dice), keep it and say so explicitly.
- Add a short footer/help line to result messages, for example:
  > Controls close after 10 min idle. Each side gets one action: Reroll (main die), Flip (swap digits), or Force opponent to reroll. Support rolls stay fixed.
  (Adjust text to match the authorization model chosen in [1.3](#13-p1--define-and-enforce-who-may-use-public-result-buttons).)
- Use distinct closed reasons for setup state (`rolling_in_progress` → *"Posting your roll…"*, `cancelled`, `expired`, `finished`) so users get accurate feedback.

---

### 5.2 P2 — Make manual/forced rolls visibly distinct from bot rolls
**Effort:** S–M · **Where:** `rolls.py:185-200`, `terms_of_use.txt:25-27`

**Problem**
Initial manual rolls supplied via slash options (`roll`, `your_roll`, `opponent_roll`) or Advanced options look **identical** in the public output to dice generated by the bot (`**Alice** rolled: **71** ...`). Only later button changes are logged. `terms_of_use.txt:27` explicitly acknowledges this (*"A published result does not necessarily identify whether a dice value was generated by the Bot or entered manually"*).

For groups playing with strangers, or when one player enters the opponent's forced roll, lack of provenance can cause disputes even though nothing in the rules forbids entering physical dice.

**Recommendations**
- Add a provenance field on participant/roll input (`is_manual_roll: bool` or an enum `RollSource.BOT | RollSource.MANUAL`) and render a clear tag on the first roll line: `(manual roll entered by player)` vs no tag (or `(bot-rolled d100)`), plus tag changes clearly.
- In setup summary, keep the current `Manual roll: **X**` display and show `(manual)` next to the target line on submission.
- Optionally offer a server-level setting (guild admins only) to **disable manual roll inputs** in that server (requires small guild-config storage and a privacy policy update — see [1.5](#15-p2--keep-privacy-and-terms-documents-synchronized-with-features)).

---

### 5.3 P2 — Clean up slash command choices, descriptions, and option order
**Effort:** S · **Where:** `bot.py:42-107`, `rolls.py:11-20`

Verified from the current command payloads (`command.to_dict(bot.client.tree)`):

1. **`/ping` description is the literal ellipsis `…`.** Because `@client.tree.command()` at `bot.py:42` has neither a `description=` argument nor a docstring, `discord.py` defaults to `"…"`. Use `@client.tree.command(description="Check bot connectivity and gateway latency")`.
2. **`/ping` latency label:** `interaction.client.latency` is gateway heartbeat latency, not HTTP round-trip time. Label the output `"Pong! Gateway latency: {ms} ms"` to be precise.
3. **Difficulty choices show raw enum names and ugly float values:**
   - Names appear as `"IMPOSSIBLE"`, `"VERY_EASY"`, `"HERCULEAN"` in Discord's picker instead of `"Very Easy"`.
   - Values are floats such as `0.6666666666666666` for Hard.
   Use explicit `@app_commands.choices` for `difficulty` / `your_difficulty` / `opponent_difficulty` (or a dedicated `str, Enum` slash-choice type plus explicit choice names) mapping human labels like `"Very Easy"` and `"Impossible"` to stable string values like `"very_easy"` and `"impossible"`, converting to `Difficulty` inside the command. Remove float values from the public API schema.
4. **Crowded 15-option `/opposed` with odd ordering:** `/opposed` currently exposes 15 flat optional options (`your_skill_rating` ... `opponent_skill_name`), and `comment` is declared between `opponent_name` and `your_skill_name` (`bot.py:102-106`), so Discord's UI shows Comment in the middle of the name/skill fields.
   - Move `comment` to the very end of the parameter list (Discord orders options by function signature order, not `describe()` order).
   - Consider whether to keep the current single-command flow (good for power users; guided setup via omitting skill rating is already documented in the command description) or add parameter grouping via subcommands. Avoid splitting into subcommands just for tidiness if it makes quick rolls take extra clicks — test with real players.
5. **Supporting skills in quick commands:** Supporting Skills currently require omitting your skill rating to open guided setup (`bot.py:46`). That is a reasonable simplification for slash option count, but mention it explicitly in `/help` and consider optional quick parameters (`support`, `support_rating`, `support_name`) or autocomplete only if players ask for one-shot supported rolls.

Also note modal limits if expanding guided forms: `ParticipantModal` already has **5 top-level `Label` items** (the maximum `discord.py` allows per modal — `Modal.add_item` raises at 5). Adding fields to `ParticipantModal` directly will raise `ValueError`; keep using the current pattern of separate modals (`Your support`, `Advanced options`) or reorganize into additional modal screens.

---

### 5.4 P3 — Use one consistent message format and permission model
**Effort:** S–M · **Where:** `roll_ui.py:486-493`

`message_kwargs` posts results `<=2000` characters as plain `content` and longer ones as an uncolored `discord.Embed(description=text)`.
- Output appearance changes abruptly depending on comment length (plain text vs embed box with left accent bar).
- Long rolls require the bot to hold **`Embed Links`** permission in that channel while short rolls do not. In a channel where the bot can `Send Messages` but lacks `Embed Links`, short tests succeed and long tests fail.
- Conversely, always using embeds would break channels where `Embed Links` is denied unless checked.

**Recommendations**
- Pick one primary rendering style (embeds with title, color, and footer are nicer for structured results; plain content is fine if kept under 2000 characters) and check/document required bot permissions (`Send Messages`, `Embed Links` if embeds are used, `Read Message History` only if you fetch messages for cleanup).
- If using embeds, note the 4096-character embed description limit (current inputs top out around ~2,900 characters in tests with worst-case lengths, but add a defensive assertion/truncation guard if formats grow).
- Use color as an enhancement, never the only signal of outcome — always keep the written tier name (e.g. `Fumble`, `Grand Success`) for colorblind users and screen readers.

---

### 5.5 P3 — Faster repeat rolls and "open in setup" from quick commands
**Effort:** M · **Where:** `bot.py:55-127`, `roll_ui.py:496-585`

Tabletop play is repetitive: characters make several skill tests in a row, and tweaking one number currently means retyping slash options or starting a fresh setup.

High-value UX additions:
1. **"Roll again" button** on `RollResultView`: posts a new independent result with the same criteria (fresh main and support dice — unlike the existing one-time main-only "Reroll" control — so label it clearly, e.g. `"New roll (same stats)"`). Cooldown-limit it and decide whether only the original tester or anyone can trigger it.
2. **"Open in guided setup" button** on quick-roll results (`RollResultView` posted directly from `/tiered` or `/opposed`): opens a private, prefilled `RollSetupView` owned by the clicking user (or original invoker) so they can add supporting skills, change difficulty/modifier, edit comment, and roll again without retyping. `RollSetupView` already supports prefilled `Participant` objects and owner checks; from a button interaction, initial response is unused so `start` can send the modal/panel directly.
3. **"Add opponent" from a solo result:** lets a solo guided result spin up an opposed comparison prefilled with the existing character's stats.

---

### 5.6 P3 — Two-player opposed tests (opponent claims their own side)
**Effort:** L · **Where:** `bot.py:92-127`, `roll_ui.py:292-470`

Today `/opposed` is filled in entirely by one person, including `opponent_roll` if forced. Adding an optional **"Invite opponent" flow** would fit player-vs-player or player-vs-GM social contracts much better:

- `/opposed opponent_user:@player your_skill_rating:...` (or an initial button `"Claim opponent side"`) posts a public lobby with join/ready controls.
- Each participant fills in their own details privately through guided modals (already built!), sees their own readiness status, and the result posts publicly only once both sides are ready (or after one side joins a pending roll).
- Supporting Skills work naturally here because each side uses its own private setup modal.

Design considerations:
- Reuse the existing setup views rather than building parallel state machines, but store lobby state keyed by message ID so views can be persistent or survive brief reconnects.
- Keep timeouts explicit (lobby expires after e.g. 15–30 minutes with a button to re-open) and handle user cancellation cleanly.

---

### 5.7 P3 — Optional character presets and skill autocomplete (with privacy updates)
**Effort:** M–L · **Where:** new feature; affects `privacy.txt`

Players repeatedly enter the same character names, skills, and ratings. Optional presets would remove most typing:

- Slash autocomplete on `skill_name` (and `your_skill_name` / `opponent_skill_name`) suggesting a user's saved skills.
- Commands such as `/preset save`, `/preset list`, `/preset delete`, or a `"Save as preset"` button in guided setup.
- An in-memory session-only preset option (cleared after e.g. 24 hours) is a lighter first step than permanent profiles.

If persisted to disk/database, this directly contradicts `privacy.txt:29` (*"The bot does not save user profiles..."*) unless `privacy.txt` is updated first, data minimization is followed (store Discord user ID + preset name + skill labels/ratings, nothing else), and deletion commands plus retention periods are documented.

---

### 5.8 P3 — Add `/help`, `/rules`, and `/about` commands and publish policy URLs
**Effort:** S–M · **Where:** `bot.py`, `terms_of_use.txt:57-62`, Discord Developer Portal

1. **Fill in the missing Privacy Policy URL in Terms of Use:** `terms_of_use.txt:59-62` ends with `"available at:"` followed by **blank lines**. Host `privacy.txt` and `terms_of_use.txt` at stable public URLs (GitHub repository blob URLs or GitHub Pages) and put the Privacy Policy URL in `terms_of_use.txt`.
2. **Enter those URLs in the Discord Developer Portal** (`Privacy Policy URL`, `Terms of Service URL`) — also required if you ever verify the app or use server discovery/listing features.
3. **`/help` (ephemeral):** explain the two ways to roll (quick slash vs omit skill rating for guided setup + supporting skills), what buttons on posted results do, and link to rules/privacy/terms.
4. **`/rules` or `/difficulties` (ephemeral):** concise tables of difficulty multipliers, tier thresholds (including fixed 96–100 / 01–05 rules and skill-based thresholds), victory magnitude tiers, and a summary of each Supporting Skill (reuse `SUPPORTS` descriptions so there is one source of truth).
5. **`/about` (ephemeral):** bot version/commit hash, uptime or gateway latency, support contact (matching the email already in the policies), and links to invite the bot, source repo (if public), and report bugs.

---

### 5.9 P3 — Output polish, RNG choice, and localization readiness
**Effort:** S–M · **Where:** `rolls.py:86-161,402-431,204-205`, `roll_ui.py:337-358`

- **Clean up opposed summary copy:**
  - `"A true tie!!!"` (`rolls.py:424`) uses three exclamation marks and inconsistent tone; prefer `"It's a true tie."` or `"A true tie."`.
  - When a tied tier is broken by roll/skill, output says `"... with a **marginal success**."` followed by `"Magnitude of victory: **Marginal**."` (`rolls.py:415-427`) — redundant and inconsistent capitalization. Consider `"... wins by tiebreak (same Tier)"` plus the standard Magnitude line.
  - Standardize title casing and punctuation across automatic tests (`"succeeds automatically"` / `"cannot attempt an impossible test"`) vs rolled tests, and always end lines consistently (`period` handling at `rolls.py:222` is a special case that can be normalized).
- **Reduce bold overload:** Almost every number, label, and name is bolded. Bold only final outcomes, roll values, and key targets so hierarchy stands out on mobile Discord.
- **Disambiguate duplicate participant names:** If `your_name == opponent_name`, button labels (`"Ann: Reroll"`, `"Ann: Reroll"`) and logs (`"Ann forced Ann to reroll"`) become ambiguous. Deduplicate or suffix buttons (`"Ann (you)"` / `"Ann (2)"`).
- **RNG source (low priority, keep proportionate):** `random.randint(1, 100)` (Mersenne Twister) is fine for recreational tabletop games, and `terms_of_use.txt` already excludes gambling/audited use. If you want cheap resistance to seed observation/prediction by players, use `random.SystemRandom().randint(1, 100)` (or `secrets.randbelow(100) + 1`) via an injectable RNG function — injectable also makes tests cleaner than patching `random.randint` module-wide.
- **Localization readiness:** All strings are hardcoded English inside mechanics. Once mechanics return structured traces (see [4.2](#42-p2--separate-rules-mechanics-from-markdown-formatting-and-view-state)), strings can be externalized and `discord.py`'s `CommandTree` translator / `Locale` support added later without rewriting rules.

---

## 6. Documentation and Project Hygiene

### 6.1 P1 — Write a real `README.md`
**Effort:** M · **Where:** `README.md` (currently 1 byte — effectively empty)

`README.md` is the first thing a contributor or server admin sees and is currently empty. Include:

1. **What it is:** Mythodes Servitor Discord bot — Tiered skill tests, opposed tests, supporting skills, difficulties, modifiers, guided Discord setup, and post-roll controls.
2. **Feature overview & examples:**
   - `/tiered` quick vs guided usage (with a sample output block);
   - `/opposed` with and without an opponent rating;
   - explanation of supporting-skill entry via guided setup;
   - screenshot/GIFs of the ephemeral panel and modals (very helpful for a UI-heavy bot).
3. **Setup from scratch:**
   - Python version requirement (e.g. 3.12+) and `uv` / `venv` instructions;
   - creating a Discord application, enabling `applications.commands` and `bot` scopes, required bot permissions (`Send Messages`, `Embed Links` if embeds are used);
   - setting `DISCORD_BOT_TOKEN` (and `DEV_GUILD_ID` for instant dev command sync) via environment variables / `.env` — never `constants.py`;
   - how to sync commands for dev (guild) vs production (global).
4. **Running tests and checks:** exact commands (`python -m unittest -v` / `pytest`, `ruff`, `mypy`).
5. **Deployment notes:** single instance per token, separate dev application, graceful restarts and button lifetime.
6. **Rules & policies:** link to `privacy.txt`, `terms_of_use.txt`, the Mythodes ruleset/version implemented, and any intentional deviations.
7. **Contact / support:** support email or issue tracker link.

### 6.2 P2 — Repository and metadata hygiene
**Effort:** S · **Where:** `.gitignore`, `roll_ui.py:500`, `terms_of_use.txt:59`

- Add `.env` / `.env.*` (with `!.env.example`) to `.gitignore` alongside `constants.py` (remove the `constants.py` special case once nothing uses that file).
- Replace the `# ponytail:` codename comment (`roll_ui.py:500`) with a normal explanatory comment or a tracked GitHub issue link (e.g. `# TODO(#12): persist button state across restarts if play-by-post is supported`).
- Add an explicit `LICENSE` file (or clearly state proprietary licensing in README/Terms). `terms_of_use.txt:69` states rights remain with their respective owners, which is fine for closed-source use, but contributors need explicit license terms before submitting pull requests.
- Add issue templates (bug report with command/expected tier vs actual tier, feature request) and a short `CONTRIBUTING.md` explaining rule-change PRs must include matching rulebook examples/tests.

---

## 7. Testing and CI Recommendations

### 7.1 P1 — Add CI on every push and pull request
**Effort:** M · **Where:** `.github/workflows/ci.yml` (new)

There is currently no CI configuration (`.github/` does not exist). Add GitHub Actions running on Ubuntu across supported Python versions (e.g. `3.12` and `3.13` if 3.13 is supported):

1. **Tests:** `python -m unittest discover -v` (or `pytest -q` if pytest is added). Tests are fast (0.017s locally) and require no real Discord token once client creation is moved out of import-time code.
2. **Lint + formatting:** `ruff check .` and `ruff format --check .` with a minimal initial ruleset (`E`, `F`, `I`, `UP`, `B`, `SIM`) to avoid huge one-off churn.
3. **Type checking:** `mypy` (start permissive on `bot.py` and `roll_ui.py`, stricter on `rolls.py` once it returns dataclasses instead of `dict`s).
4. **Security checks:**
   - `pip-audit` for known vulnerable dependencies;
   - `gitleaks` for leaked tokens;
   - verify `constants.py` / `.env` are not tracked (`git ls-files` check).

### 7.2 P1 — Close specific test coverage gaps

Current tests cover happy paths and `10062` error classification well, but miss several behaviors. Highest-value additions:

| Area | Test to add | What it catches today |
| --- | --- | --- |
| Slash roll validation | `tiered` / `opposed` reject `roll=0`, `101`, `-1`; accept `1`, `100` | `roll=0` currently resolves as Critical Success |
| Domain roll validation | `perform_test` / `build_tiered_result` reject out-of-range or non-int manual rolls | Callers bypassing UI skip validation |
| Standard modifier display | `describe_roll` / `build_tiered_result(50, modifier=10)` mention `+10` | Modifier hidden when difficulty is Standard |
| Support defaults | `Support` without pre-populated `rolls` never raises `IndexError`; rolls generated on demand | `Support("Mend", [60])` raises `IndexError` outside `RollResultView` |
| Unknown supports | Invalid support kind rejected at construction / validation | Unknown kinds silently run as plain tests |
| Support rules outside UI | Invalid rating relation / Gambit difficulty rejected by domain entry point | `support_problem` only called in `submit_roll` |
| Setup authorization | Non-owner clicking every setup button and submitting every modal gets ephemeral refusal and mutates nothing | Owner check in `RollSetupView.interaction_check` is untested |
| Setup cancel & timeout | Cancel sets `finished`, stops view, clears embed/view; `on_timeout` clears view and handles HTTP errors | Untested cleanup paths |
| Double-click Roll | Two overlapping `submit_roll` calls publish exactly one public result | Only `change` double-click is tested today |
| Modal draft round-trip | Invalid `ParticipantModal` and `AdvancedModal` submissions prefill drafts and clear `drafts` after valid fix | Only `SupportModal` draft prefill is tested |
| Result button authorization | Non-authorized user cannot use another participant's row (once [1.3](#13-p1--define-and-enforce-who-may-use-public-result-buttons) lands) | Anyone can click any row today |
| Independent rows | Using row 0's action leaves row 1's buttons intact and usable | Partially covered, but not user-specific |
| `content` ↔ `embed` switching on edit | Editing a result so text crosses 2000 chars in both directions produces valid payload with no stale content/embed | Initial `send` is tested at 2000/2001, but `edit_message` transitions are not |
| Non-expiry command errors | `Forbidden`, `HTTPException`, `CheckFailure` send appropriate ephemeral replies without raising a second error | Current handler delegates to log-only default |
| Tie-break matrix | Pairwise combinations of normal roll, support-granted success, Usurping, Mirror, Automatic, Impossible, Foretelling/Gambit Fumble | Only one granted-success tie test exists (`test_rolls.py:102-106`) |
| Both sides with supports | Opposed tests where both participants use supports (including pre-roll supports like Ward/Reining/Foretelling and post-roll like Mend/Rally) | Existing tests exercise one participant's support at a time |
| Rounding boundaries | `modify_skill_rating` for Hard (`2/3`) and all difficulties around integers with positive and negative modifiers (including negative targets) | Only tables at ratings 40, 60, 100 and one low-rating test are checked |

**Additional testing techniques worth adopting:**
- **Property-based tests (`hypothesis`)** for invariants that should always hold:
  - `flip_roll` is a bijection on `1..100` and an involution (`flip_roll(flip_roll(x)) == x`) — permutation is already tested;
  - `resolve_test` never returns `success=True` for `Tier.PARTIAL_FAILURE` or below, nor `False` for `Tier.STANDARD_SUCCESS` or above (when Fumbles stay Fumbles, etc.);
  - `shift` never leaves `[IMPOSSIBLE, AUTOMATIC]`, never eases past Automatic / hardens past Impossible, and `negate` never makes difficulty harder or exceeds Standard;
  - `perform_test` never raises for any valid `SupportSpec` and seed, regardless of whether earlier supports skip later ones (catch index errors when Rally stops early or names list is shorter than ratings).
- **Prefer asserting on structured outcomes/traces over prose substrings** once mechanics and formatting are separated (see [4.2](#42-p2--separate-rules-mechanics-from-markdown-formatting-and-view-state)); keep a smaller set of snapshot/golden string tests for formatting.
- **A few lifecycle tests with real `discord.ui.View` objects:** the current `SimpleNamespace` mocks are excellent for fast unit tests, but add a small test or manual staging checklist that actually registers views through a client's view store, runs `on_timeout`, and checks component payloads (`view.to_components()`) against Discord's constraints (button label lengths, row capacity, modal 5-item limit).

---

## 8. Suggested Implementation Roadmap

### Phase 0 — Today (before the next public session)
1. **Revoke and rotate the Discord bot token** in the Developer Portal; move to `DISCORD_BOT_TOKEN` environment variable.
2. Add `.env` to `.gitignore`, commit `.env.example`, delete old `constants.py` and `__pycache__` after rotation.
3. Add `app_commands.Range[int, 1, 100]` on all three manual-roll slash parameters and domain validation for manual roll range.
4. Escape Markdown and sanitize newlines on user names/skill names/comments in published output and button labels; add tests with hostile strings.
5. Add a one-sentence explanation of result button rules (one action per side, main die only, timeout) to posted results.

### Phase 1 — Next iteration (correctness and basic operability)
1. Decide and implement the public button authorization model ([1.3](#13-p1--define-and-enforce-who-may-use-public-result-buttons)); add its tests.
2. Fix the Standard-difficulty modifier display (`rolls.py:190`) and polish tie-break sentinel handling or at least pin it with tests.
3. Make `Support` safe outside the guided view (typed kind, generated/on-demand rolls, domain validation via `support_problem`), and reject invalid `RollResultView` construction.
4. Replace log-only command error handling with user-friendly ephemeral replies; match `RollResultView.on_error` to `RollSetupView.on_error`.
5. Move global command sync to an explicit script/CLI with guild sync for dev; stop `setup_hook` from bulk-syncing on every boot.
6. Move client creation into `create_client()` and token reading into `main()`, add basic logging configuration, and remove `sys.modules` token patching from tests.
7. Stand up GitHub Actions CI (tests, ruff, pip-audit, gitleaks) and write the initial `README.md`, fill in the Privacy Policy URL in `terms_of_use.txt`, and set URLs in Discord Developer Portal.

### Phase 2 — Stabilization and maintainability
1. Add `pyproject.toml` + `uv.lock`, drop unused `PyNaCl`, add `ruff` and `mypy` to CI, and resolve `Optional` type mismatches.
2. Narrow gateway intents (`Intents(guilds=True)` / `max_messages=None`), add command cooldowns, and make DM availability explicit.
3. Decide persistent views vs session-only buttons; track open modals and clean them up on setup close; harden timeout edits to use bot-token message operations or stay within webhook token lifetimes; enforce single-instance deployment and use a separate dev bot token.
4. Refactor support string dispatch into a typed registry and separate rules outcomes from Markdown/embed formatting.
5. Adopt one consistent result message container (embeds or content) and document required channel permissions.

### Phase 3 — Player-facing features (prioritize by table feedback)
1. Manual-roll provenance tags (`(manual)`) and optional guild setting to disallow manual rolls.
2. `"New roll (same stats)"` and `"Open in guided setup"` buttons on results.
3. Two-player opposed lobbies where the opponent claims their side and enters details privately.
4. `/help`, `/rules`, and `/about` commands linked to hosted policies and pinned rulebook version.
5. Optional character/skill presets with autocomplete (update `privacy.txt`, retention, and deletion support first).

---

## Appendix: Useful offline checks while iterating

```bash
# Run the existing test suite (no network or real token needed)
python -m unittest -v test_rolls.py test_interactions.py

# Confirm no credential file is tracked by git
git ls-files constants.py .env   # should print nothing
```

After migrating token loading into `main()` (Phase 1), inspecting the actual Discord command payloads locally will also be easy without mocking `constants`:

```python
from bot import create_client

client = create_client()
for cmd in client.tree.get_commands():
    print(cmd.name, cmd.to_dict(client.tree))
```
