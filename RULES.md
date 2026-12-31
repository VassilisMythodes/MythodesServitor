# Mythodes Servitor — Rules Reference and Intentional Deviations

This document pins the rulebook sources implemented by Mythodes Servitor, states exact arithmetic and
resolution rules, and lists every deliberate deviation from the source text or examples.

## 1. Pinned rulebook sources

Rules changes must be treated as explicit migrations, never silent drift. To update the baseline,
update this file, the pins in `rolls.py` / `test_rolls.py`, and the corresponding tests in the same PR.

### Core Tiered Tests, Difficulties, Automatic/Impossible, and Opposed Tests

- **Source:** `Mythodes_Akmon/chapters/Skills.typ` (moved from `Mythodes_Akmon/Skills.typ` by commit `6e8614c`)
  in `VassilisRoussochatzakis/RPG-Code`.
- **Pinned commit:** `6e8614c94f56cc5951c422b6f848878abe505581` (2026-10-11, *"chore(akmon): restructure Mythodes_Akmon directory"*).
- **Pinned URL:** https://github.com/VassilisRoussochatzakis/RPG-Code/blob/6e8614c94f56cc5951c422b6f848878abe505581/Mythodes_Akmon/chapters/Skills.typ
- Also present unchanged at repository `main` commit `5a913174b71dda949272e42dbcf5bb38a77ee350`.
- Cross-checked against compiled rulebook PDF **Mythodes Akmon Version 1.2.0 “Vastness” (March 05, 2026)**.

### Supporting Skills worked examples and tables

Supporting Skills are an in-progress rulebook addition: PDF Version 1.2.0 and `Skills.typ` at the commit
above do **not** yet contain the Supporting Skills section. The bot's Supporting Skills tables and worked
examples are therefore pinned to specific `MythodesServitor` implementation commits that encode the
author's revised Supporting Skills draft:

| Baseline | Commit | URL |
| --- | --- | --- |
| Initial Supporting Skills mechanics and worked examples | `9ab51a8375b049dcbbad937452330348a62467fd` | https://github.com/VassilisRoussochatzakis/MythodesServitor/commit/9ab51a8375b049dcbbad937452330348a62467fd |
| Revised Gambit table (Standard eases one step instead of negating a penalty; Superb/Grand/Critical add Tiers) | `71b974d5bd670ea3be58b035d919956f283295af` | https://github.com/VassilisRoussochatzakis/MythodesServitor/commit/71b974d5bd670ea3be58b035d919956f283295af |
| Revised Foretelling table (Grand/Critical negate two penalties and add 1/2 Tiers instead of easing steps) and Fumbles-stay-Fumbles policy | `e86d5c09caacab6eb53f6248da755a18fe484c1c` | https://github.com/VassilisRoussochatzakis/MythodesServitor/commit/e86d5c09caacab6eb53f6248da755a18fe484c1c |

When Supporting Skills are published in a specific commit or numbered rulebook release, update this
pin first and migrate the tables/tests to that release explicitly.

## 2. Skill ratings, modifiers, manual rolls, and difficulty arithmetic

Input bounds enforced at slash commands, modals, and the domain layer (`validation.py`, `rolls.py`):

- **Skill rating:** whole number (`int`, booleans rejected) in `0..999`. Ratings above 100 remain valid.
- **Modifier:** whole number (`int`, booleans rejected) in `-9999..9999`. Default is `0`.
- **Manual roll:** whole number (`int`, booleans rejected) in `1..100`, or omitted for a random d100.
  Bot random rolls use `random.SystemRandom().randint(1, 100)` via an injectable `rng` callable.

Difficulty targets are computed by `modify_skill_rating(skill_rating, difficulty, modifier)`:

1. Add the flat modifier first: `adjusted = skill_rating + modifier`.
2. Multiply by the exact `Fraction` multiplier and round **up** (`math.ceil`).

| Difficulty | Ladder index | Exact multiplier (`Fraction`) | Shorthand |
| --- | ---: | --- | --- |
| Impossible | 0 | `None` (no roll) | — |
| Herculean | 1 | `1/10` | × 0.1 |
| Formidable | 2 | `1/2` | × 0.5 |
| Hard | 3 | `2/3` | × 2/3 |
| Standard | 4 | `1` | × 1 |
| Easy | 5 | `3/2` | × 1.5 |
| Very Easy | 6 | `2` | × 2 |
| Trivial | 7 | `3` | × 3 |
| Automatic | 8 | `None` (no roll) | — |

- Exact multipliers live in `DIFFICULTY_MULTIPLIER`; order lives in `DIFFICULTY_LADDER` and
  `DIFFICULTY_INDEX` (gameplay order from Impossible to Automatic — never reordered for cosmetics).
- `shift(difficulty, easier=..., negate=...)` first negates penalties (moving right by `negate` indices
  toward Standard, never past Standard, never making an already-easier difficulty harder), then applies
  `easier` steps (`+` easier, `-` harder), clamping to `[Impossible, Automatic]`.
  `Standard` is 4 steps from either `Impossible` or `Automatic`.

## 3. Tier thresholds and fixed d100 results

Let `t` be the final target (`skill_rating` after flat modifiers and difficulty scaling). Specific roll
numbers **always override** ranges:

| d100 roll | Result (Tiered Test) |
| --- | --- |
| `01` | Always `Critical Success` (even if `t = 0`) |
| `02–05` | At least `Standard Success` |
| `96–98` | Always `Serious Failure` |
| `99` | `Fumble` if `t < 100`, otherwise `Serious Failure` |
| `100` | Always `Fumble` |

For all other rolls (`06–95`):

- `Critical Success`: `roll <= max(ceil(t / 10), 1)` — also threshold `crit_thresh`
- `Grand Success`: `roll <= ceil(3t / 10)`
- `Superb Success`: `roll <= ceil(3t / 5)`
- `Standard Success`: `roll <= max(t, 5)`
- `Partial Failure`: `roll <= ceil(3t / 2)` (`success = False`)
- `Failure`: `roll <= 2t` (`success = False`)
- `Serious Failure`: anything above `2t` (`success = False`)

`success` is `True` exactly when `Tier >= STANDARD_SUCCESS`.

**No-roll difficulties:**
- `Automatic` → `Grand Success`, `success = True`, `roll = None` (never rolled). Shown as *"succeeds automatically."*
- `Impossible` → `Serious Failure`, `success = False`, `roll = None` (never rolled). Shown as *"cannot attempt an impossible test."*

**Modifier provenance in published output:**
Whenever difficulty is non-Standard or a non-zero modifier was applied, the result shows a compact
formula in square brackets, e.g. `[50 +10 = 60]` at Standard or `[(50 +10) × Easy (1.5) = 90]` at Easy.
Published results always render as embeds with the written Tier name (color is never the only signal).

## 4. Fumble policy and other deliberate deviations from source text

1. **Fumbles always stay Fumbles (deliberate deviation from the rules' Ward worked example).**
   - The rules' Supporting Skills worked example for **Ward** (main skill `50`, main roll `99` = Fumble,
     Ward rating `30`, Ward roll `2` = Critical Success) lifts the Fumble to a `Standard Success` in the source text.
   - **This bot keeps that result a `Fumble`** (`test_rolls.py` pins `("Ward", 50, 99, [30], [2], Tier.FUMBLE)`).
   - By the same policy (commit `e86d5c09caacab6eb53f6248da755a18fe484c1c`), **no** Supporting Skill lifts
     a Fumble — not Foretelling/Gambit bonus Tiers, Bolstering, Usurping, Rally, Redeem, Reining, or Ward's
     Critical Success. Support not yet rolled when a Fumble occurs is **not used** (recorded as a
     `support_skipped` trace step).
   - **Automatic Fumble from Foretelling/Gambit:** if the pre-main Supporting Skill itself Fumbles on
     Foretelling or Gambit, the main test becomes an **automatic Fumble** without rolling the main d100
     (`roll = None`, `tier = FUMBLE`, `auto_fumble = True`).
2. **Impossible maps to `Serious Failure`, `Automatic` to unrolled `Grand Success`.**
   - `Skills.typ` suggests treating an Impossible test as *Failed* (or pseudo-roll `98` when a d100 is
     required). Pseudo-rolling `98` on the Tiered table yields `Serious Failure` (`96–98` fixed rule), so
     the bot uses `Serious Failure` with no die rolled (`roll = None`).
   - For `Automatic`, the bot uses `Grand Success` directly (`roll = None`) rather than assigning a
     numeric pseudo-roll of `crit + 1` ("Use the unmodified Skill rating"). Consequences: Automatic and
     Impossible have no d100 roll for tie-breaks (see decision table below).
3. **Target-60 Standard Success band uses `37–60` (formula), not `33–60`.**
   - In pinned `Skills.typ`, the target-60 table cell reads `Standard Success: $33 - 60$`, which overlaps
     its own `Superb Success: $19 - 36$` row and its decile prose (`3/5 × 60 = 36`). The bot follows the
     exact decile formula and the consistent 40/100 tables: Superb `19–36`, Standard `37–60`.
4. **Provenance labels are informational.**
   - Rolls entered via manual inputs (`roll`, `your_roll`, `opponent_roll`, or Advanced options) are tagged
     `(manual roll)` on the roll line. After Reroll, Flip, or Force buttons run, the change log records the
     exact transition and the manual tag is removed because the bot generated/modified the value. The bot
     cannot verify physical dice (see `terms_of_use.txt`).

## 5. Supporting Skills rules summary

There are 14 Supporting Skills, defined in one registry (`SUPPORT_SPECS`, keyed by `SupportKind`) with
summary, relation (`higher` vs `equal_or_lower`), timing, and maximum rating count (`max_rolls`, `3` for
Rally, `1` for all others). UI select options, domain validation (`support_problem`), and mechanics
handlers (`_SUPPORT_HANDLERS` + `PRE_MAIN_KINDS`) all read from this registry.

Domain enforcement (`validate_support` raises `InvalidSupportError`, a `ValueError`/`ValidationError`):
- Unknown support kinds are rejected at `SupportSpec` construction (`ValueError`).
- Higher-skill supports require every supporting rating **strictly higher** than the main skill rating;
  equal-or-lower supports require every supporting rating **≤** the main skill rating.
- Supporting Skills require a difficulty with a die roll (not `Automatic` or `Impossible`).
- `Gambit` additionally requires a main difficulty **harder than Standard** (checked by ladder index, not floats).

### Foretelling and Gambit shift tables

The supporting die for Gambit is tested **one step harder** (`shift(difficulty, easier=-1)`); Foretelling
is tested at the main difficulty. Penalty negation happens first (up to Standard), then step easing/hardening:

| Support Tier | Foretelling: (negate, steps, bonus Tiers) | Gambit: (negate, steps, bonus Tiers) |
| --- | --- | --- |
| Serious Failure | (0, −3, 0) | (0, −3, 0) |
| Failure | (0, −2, 0) | (0, −2, 0) |
| Partial Failure | (0, −1, 0) | (0, −1, 0) |
| Standard Success | (1, 0, 0) | (0, +1, 0) |
| Superb Success | (2, 0, 0) | (0, +1, +1) |
| Grand Success | (2, 0, +1) | (0, +2, +1) |
| Critical Success | (2, 0, +2) | (0, +2, +2) |

A Support Tier of Fumble on Foretelling/Gambit triggers the automatic Fumble described above.

Pre-main supports (rolled before main, results referenced after): `Reining`, `Foretelling`, `Gambit`,
`Ward`, `Mirror`. Exact post-main dispatch lives in `_SUPPORT_HANDLERS` and is pinned by
`SUPPORT_EXAMPLES` in `test_rolls.py`. Note `Usurping` and `Attune` test the support on the same roll
whenever the main roll is not a Fumble; `Bolstering` works on failed *and* successful main rolls;
`Honing`, `Empowering`, `Temper` are skipped (`not used`) on failed main rolls; `Mend`, `Redeem`, `Rally`
are skipped on successful main rolls; `Mend` tests its support at `shift(difficulty, negate=1)`; `Rally`
stops on the first support failure or as soon as the main tier reaches Standard Success.

## 6. Opposed tests, granted successes, and explicit tie-break decision table

`TestOutcome` separates these values explicitly (no overloading of the display `roll`):

- `base_skill`: the participant's unmodified skill rating (never overwritten with target).
- `target`: final modified target for the main roll (after pre-main shifts and modifier).
- `main_roll`: d100 initially rolled for the main test (`None` if never rolled).
- `roll`: final displayed d100 (after a Mirror flip, else `main_roll`, else `None` if no roll was made).
- `tiebreak_roll`: value used for opposed d100 tie-break comparison:
  - Normal result (success or non-failure not covered by granted rule below): the d100 value (`main_roll`,
    or the flipped value after a successful Mirror flip).
  - Usurping same-roll success on a failed main skill test: the **actual rolled d100** (not `0`).
  - Support-granted success (`final >= STANDARD_SUCCESS` and main tier `< STANDARD_SUCCESS`, and support
    is **not** Usurping): `0` — meaning "success granted to a failed roll with no winning d100 of its own",
    so any real positive d100 roll beats it. `roll` (display) still shows the original d100 (e.g. `80`).
  - `Automatic` (`Grand Success`, unrolled) and `Foretelling`/`Gambit` auto-Fumble: `None` (`None` is never
    used for support-granted successes — `0` and `None` remain distinct).
  - `Impossible`: `None` (fails, handled by rule 1 below).

### Decision table (implemented by `resolve_opposed`, tested pairwise in `test_tiebreak_pairwise_matrix`)

| Step | Condition | Outcome | Text |
| ---: | --- | --- | --- |
| 1 | Both sides fail (`success` False on both — any mix of Fumble, Serious Failure, Failure, Partial Failure, auto-Fumble, or Impossible) | Both fail; **no Levels of Success gained** (per `Skills.typ` Opposed item 4); no magnitude line | `Ann and Bob both fail.` |
| 2 | Not both failing and `tier` differs | Higher Tier wins with `abs(tier diff)` Levels of Success; Magnitude from `abs(tier diff)` (`1` Clear, `2–3` Decisive, `4–5` Overwhelming, `6+` Absolute) | `Ann wins with **2 Levels of Success**!` + `Magnitude of victory: **Decisive**.` |
| 3a | Same Tier (both succeeding) and **both** `tiebreak_roll` non-`None` and unequal | Higher `tiebreak_roll` wins by tiebreak | `Ann wins by tiebreak (same Tier)` + `Magnitude of victory: **Marginal**.` |
| 3b | Same Tier, rule 3a does not decide (equal `tiebreak_roll` — e.g. `0` vs `0` two granted successes — or at least one side has `tiebreak_roll = None`, e.g. `Automatic` vs natural Grand Success), and `base_skill` differs | Higher **unmodified base skill** wins by tiebreak (never modified `target`, per `Skills.typ` "Tied D100 results go to the higher Skill" and unmodified Skill rating convention) | `Ann wins by tiebreak (same Tier)` + `Magnitude of victory: **Marginal**.` |
| 3c | Same Tier, neither rule 3a nor 3b decides | True tie; no winner, no magnitude | `A true tie.` |

Worked consequences:
- Two support-granted successes on failed rolls (`tiebreak_roll = 0` each) at the same Tier and equal
  `base_skill` → **`A true tie.`** (explicitly pinned, never decided by accidental target overwrite).
- `Automatic` (Grand Success, `tiebreak_roll = None`) vs natural Grand Success (`tiebreak_roll` > 0): rule
  3a is skipped because not both are non-`None`; higher `base_skill` wins, else `A true tie.`
- Support-granted success (`tiebreak_roll = 0`) vs a natural `Standard Success` with d100 `40`: `40 > 0`, so
  the natural roll wins by tiebreak.

## 7. Result buttons, authorization, reroll semantics, and lifetimes

### Controls on posted results (also stated in each result's footer and `/help`)

- **One shared one-time action per side (row):** `Reroll`, `Flip`, or `Force <opponent> to reroll`.
  Clicking any of them consumes all three buttons in that row immediately (removed before the first
  `await` so double clicks cannot fire twice). If Discord rejects the edit, state and buttons roll back.
- **`Reroll` rerolls the main d100 only**; **supporting dice stay fixed** across Rerolls and Forces.
  This is deliberate so players cannot fish for better support rolls by rerolling the main die, and so
  already-tested supports keep their outcomes. Supporting dice are generated lazily on first use and
  cached (`_FixedSupportDice`), so supports never rolled never raise `IndexError` and never consume RNG
  when skipped (on the test view, separate support rolls are generated lazily via `_FixedSupportDice`).
- **`Flip` swaps tens and units digits:** `71 → 17`, `07 → 70`, `10 → 1`, `55 → 55`, `100 → 100`.
- **`Force` requires the *opponent* (`target`) to have a die**, not the actor: a participant on
  `Automatic` or `Impossible` has no `Reroll`/`Flip` for itself but **can still Force an opponent with a
  rollable difficulty to reroll**.
- **Change log:** appends lines recording who triggered each change (`Ann flipped: **71** → **17** (<@user_id>)`).
  Client-wide `allowed_mentions=AllowedMentions.none()` ensures `<@user_id>` renders as a name without pinging.

### Authorization model chosen: Actor-bound with claim and admin override

- `ParticipantSpec.user_id` stores the bound Discord user:
  - `your` is bound to the invoking user (`interaction.user.id`) automatically.
  - `opponent` is bound via `/opposed` `opponent_user` option or by clicking **Claim opponent side** on
    the posted result. Until claimed, an unclaimed opponent row is open to anyone.
- Only the bound user for a row (or unclaimed rows, or a server admin / `manage_guild` member) may use
  that row's buttons. Unauthorized clicks get a rate-limited ephemeral refusal and mutate nothing.
- Abusing/clicking a row that was already used gets a rate-limited *"already changed this roll"* reply.
- Spam limits: per-user refusal replies are rate-limited (3s), `New roll (same stats)` is limited per user
  per view (3s), and slash commands have per-user cooldowns (`tiered`/`opposed`: 1 per 3s; `ping`: 3 per 5s).

### Utility buttons on posted results

- **New roll (same stats):** posts a **new, independent** public result message with the same stats and
  **fresh main and support dice** (unlike the one-time `Reroll` button). Restricted to the original
  invoker, bound participants, or server admins, with the per-user cooldown above. Original message and
  its controls are unaffected.
- **Open in guided setup:** opens a new private (ephemeral) `RollSetupView` prefilled with the result's
  stats, owned by the clicking user (`opponent` user binding cleared so the new owner can fill it).
- **Add opponent** (on solo results): opens a private opposed setup with `your` prefilled and an empty
  `opponent` draft to fill in.

### Button and modal lifetimes (session-only model chosen)

- Views are **non-persistent, in-memory** views with `timeout = SETUP_TIMEOUT = 600` (10 minutes idle).
  They are session controls, **not play-by-post**: **restarting the bot disables buttons on old messages**
  and they do not survive deploys. Nothing is written to disk or a database (preserving `privacy.txt`).
- On **graceful shutdown** (`ServitorClient.close()`), the bot best-effort stops open modals and edits
  active tracked messages to remove/disable buttons (`close_active_views_and_modals`).
- Timeout and shutdown cleanup prefer **bot-token edits** (`channel.fetch_message(id)` → `Message.edit`)
  rather than interaction webhook tokens (which expire after 15 minutes while view timeouts refresh on
  button clicks). If fetching fails (e.g. missing `Read Message History`), it falls back to stored
  message / webhook edit while still inside the webhook window. Failures are logged at debug/info (with
  message ID and status/code), quietly for deleted messages/webhooks (`10008`, `10015`, `10062`).
- **Setup close states** give distinct feedback: `rolling` (*"Posting your roll… please wait a moment."*),
  `cancelled`, `expired`, and `finished` (*"This setup has closed…"*).
- **Modal lifecycle hygiene:**
  - Open modals are tracked on `RollSetupView.open_modals` and removed automatically on `stop()`.
  - `SetupModal` uses `timeout=None` so a user is never killed by an independent modal timer while the
    setup is open. Modal activity (`interaction_check` on submit) refreshes the setup view's idle timer
    (`_refresh_timeout()`), and the setup footer explicitly states time inside an open form counts toward
    the 10-minute idle limit.
  - On setup close (`cancel`, successful `submit_roll`, `on_timeout`), open modals enter a bounded
    **5-minute grace window** (`MODAL_CLOSE_GRACE = 300`) so a late submission still reaches
    `SetupModal.interaction_check` and gets a **friendly ephemeral** *"setup closed / cancelled / expired"*
    message instead of Discord's generic failure. In that rejection path the modal **always calls
    `self.stop()`** (base `Modal._scheduled_task` does not call `stop()` on `interaction_check() == False`),
    which removes it from `ViewStore._modals` immediately. Any modal never submitted is stopped
    automatically when the grace timer fires — bounded memory, no lingering modals.
  - Submitted modals (`finally: self.stop()`) and errored modals (`SetupModal.on_error`) also stop and
    unregister themselves explicitly.
