"""Mythodes Akmon test mechanics and Discord result formatting.

Rules reference (pinned — see RULES.md for full provenance and deviations):
- Core Tiered Tests and difficulties: Mythodes_Akmon/chapters/Skills.typ in RPG-Code at commit
  6e8614c94f56cc5951c422b6f848878abe505581.
- Supporting Skills tables and Fumble policy: revised tables as implemented in commits
  71b974d5bd670ea3be58b035d919956f283295af (Gambit) and e86d5c09caacab6eb53f6248da755a18fe484c1c
  (Foretelling and Fumbles stay Fumbles).

Mechanics return structured traces (``TestOutcome`` / ``OpposedOutcome``). The ``format_*``
functions render Markdown and escape user-supplied text at the rendering boundary.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum, IntEnum, StrEnum
from fractions import Fraction
from typing import Literal

from text_utils import escape_inline, escape_markdown, format_comment
from validation import (
    MAX_ROLL,
    ValidationError,
    validate_modifier,
    validate_roll,
    validate_skill_rating,
)

RULEBOOK_CORE_COMMIT = "6e8614c94f56cc5951c422b6f848878abe505581"
RULEBOOK_CORE_URL = f"https://github.com/VassilisRoussochatzakis/RPG-Code/blob/{RULEBOOK_CORE_COMMIT}/Mythodes_Akmon/chapters/Skills.typ"

_SYSTEM_RNG = random.SystemRandom()
Rng = Callable[[], int]


class Difficulty(StrEnum):
    IMPOSSIBLE = "impossible"
    HERCULEAN = "herculean"
    FORMIDABLE = "formidable"
    HARD = "hard"
    STANDARD = "standard"
    EASY = "easy"
    VERY_EASY = "very_easy"
    TRIVIAL = "trivial"
    AUTOMATIC = "automatic"


# Explicit gameplay ladder from hardest to easiest; never reorder for cosmetic reasons.
DIFFICULTY_LADDER: tuple[Difficulty, ...] = (
    Difficulty.IMPOSSIBLE,
    Difficulty.HERCULEAN,
    Difficulty.FORMIDABLE,
    Difficulty.HARD,
    Difficulty.STANDARD,
    Difficulty.EASY,
    Difficulty.VERY_EASY,
    Difficulty.TRIVIAL,
    Difficulty.AUTOMATIC,
)
DIFFICULTY_INDEX: dict[Difficulty, int] = {d: i for i, d in enumerate(DIFFICULTY_LADDER)}
DIFFICULTY_MULTIPLIER: dict[Difficulty, Fraction | None] = {
    Difficulty.IMPOSSIBLE: None,
    Difficulty.HERCULEAN: Fraction(1, 10),
    Difficulty.FORMIDABLE: Fraction(1, 2),
    Difficulty.HARD: Fraction(2, 3),
    Difficulty.STANDARD: Fraction(1, 1),
    Difficulty.EASY: Fraction(3, 2),
    Difficulty.VERY_EASY: Fraction(2, 1),
    Difficulty.TRIVIAL: Fraction(3, 1),
    Difficulty.AUTOMATIC: None,
}

NO_ROLL = (Difficulty.AUTOMATIC, Difficulty.IMPOSSIBLE)


class Tier(IntEnum):
    FUMBLE = 0
    SERIOUS_FAILURE = 1
    FAILURE = 2
    PARTIAL_FAILURE = 3
    STANDARD_SUCCESS = 4
    SUPERB_SUCCESS = 5
    GRAND_SUCCESS = 6
    CRITICAL_SUCCESS = 7


class RollSource(StrEnum):
    BOT = "bot"
    MANUAL = "manual"


class SupportKind(StrEnum):
    """Supporting Skill mechanics in rulebook order."""

    HONING = "Honing"
    BOLSTERING = "Bolstering"
    EMPOWERING = "Empowering"
    REINING = "Reining"
    FORETELLING = "Foretelling"
    USURPING = "Usurping"
    GAMBIT = "Gambit"
    TEMPER = "Temper"
    ATTUNE = "Attune"
    WARD = "Ward"
    MEND = "Mend"
    RALLY = "Rally"
    REDEEM = "Redeem"
    MIRROR = "Mirror"


Relation = Literal["higher", "equal_or_lower"]
Timing = Literal["before_main", "same_roll", "after_success", "after_failure"]


@dataclass(frozen=True)
class SupportSpecMeta:
    summary: str
    relation: Relation
    timing: Timing
    max_rolls: int = 1
    skip_unless: str = ""  # Human-facing condition summary; handlers implement the exact rule.


# Single source of truth for supporting-skill labels, UI options, relations, and timing.
SUPPORT_SPECS: dict[SupportKind, SupportSpecMeta] = {
    SupportKind.HONING: SupportSpecMeta(
        summary="Higher skill. Same roll; a successful test gains +1 Tier if the support's Tier is better.",
        relation="higher",
        timing="after_success",
    ),
    SupportKind.BOLSTERING: SupportSpecMeta(
        summary="Higher skill. Same roll; +1 Tier if the support's Tier is better, even on a failure.",
        relation="higher",
        timing="same_roll",
    ),
    SupportKind.EMPOWERING: SupportSpecMeta(
        summary="Higher skill. Rolled after a successful test; the better Tier counts.",
        relation="higher",
        timing="after_success",
    ),
    SupportKind.REINING: SupportSpecMeta(
        summary="Higher skill. Rolled first; a success guarantees at least a Standard Success.",
        relation="higher",
        timing="before_main",
    ),
    SupportKind.FORETELLING: SupportSpecMeta(
        summary="Higher skill. Rolled first; its Tier makes your test easier or harder, and may add Tiers.",
        relation="higher",
        timing="before_main",
    ),
    SupportKind.USURPING: SupportSpecMeta(
        summary="Higher skill. Same roll against both skills; the better result counts.",
        relation="higher",
        timing="same_roll",
    ),
    SupportKind.GAMBIT: SupportSpecMeta(
        summary="Equal or lower skill, penalized test. Rolled first, a step harder; shifts difficulty, may add Tiers.",
        relation="equal_or_lower",
        timing="before_main",
        skip_unless="harder_than_standard",
    ),
    SupportKind.TEMPER: SupportSpecMeta(
        summary="Equal or lower skill. Rolled after a successful test; a success adds +1 Tier.",
        relation="equal_or_lower",
        timing="after_success",
    ),
    SupportKind.ATTUNE: SupportSpecMeta(
        summary="Equal or lower skill. Same roll; +1 Tier if it succeeds against both skills.",
        relation="equal_or_lower",
        timing="same_roll",
    ),
    SupportKind.WARD: SupportSpecMeta(
        summary="Equal or lower skill. Rolled first; a success softens your failures.",
        relation="equal_or_lower",
        timing="before_main",
    ),
    SupportKind.MEND: SupportSpecMeta(
        summary="Equal or lower skill. Rolled after a failed test, one penalty less; a success adds +1 Tier.",
        relation="equal_or_lower",
        timing="after_failure",
    ),
    SupportKind.RALLY: SupportSpecMeta(
        summary="Up to 3 equal or lower skills, rolled after a failed test; each success adds +1 Tier.",
        relation="equal_or_lower",
        timing="after_failure",
        max_rolls=3,
    ),
    SupportKind.REDEEM: SupportSpecMeta(
        summary="Equal or lower skill. Rolled after a failed test; a success makes it a Standard Success.",
        relation="equal_or_lower",
        timing="after_failure",
    ),
    SupportKind.MIRROR: SupportSpecMeta(
        summary="Equal or lower skill. Rolled first; a success lets your roll be flipped.",
        relation="equal_or_lower",
        timing="before_main",
    ),
}

# Backwards-compatible mapping keyed by display name (also used by docs/tests).
SUPPORTS: dict[str, str] = {kind.value: meta.summary for kind, meta in SUPPORT_SPECS.items()}
HIGHER_SUPPORTS: frozenset[SupportKind] = frozenset(
    kind for kind, meta in SUPPORT_SPECS.items() if meta.relation == "higher"
)

# A Supporting Tier's (penalties negated, steps easier, Tiers added to the roll) for the Main Test;
# a Fumble is an automatic Fumble.
FORETELLING: dict[Tier, tuple[int, int, int]] = {
    Tier.SERIOUS_FAILURE: (0, -3, 0),
    Tier.FAILURE: (0, -2, 0),
    Tier.PARTIAL_FAILURE: (0, -1, 0),
    Tier.STANDARD_SUCCESS: (1, 0, 0),
    Tier.SUPERB_SUCCESS: (2, 0, 0),
    Tier.GRAND_SUCCESS: (2, 0, 1),
    Tier.CRITICAL_SUCCESS: (2, 0, 2),
}
GAMBIT: dict[Tier, tuple[int, int, int]] = {
    **FORETELLING,
    Tier.STANDARD_SUCCESS: (0, 1, 0),
    Tier.SUPERB_SUCCESS: (0, 1, 1),
    Tier.GRAND_SUCCESS: (0, 2, 1),
    Tier.CRITICAL_SUCCESS: (0, 2, 2),
}

PRE_MAIN_KINDS = frozenset(kind for kind, meta in SUPPORT_SPECS.items() if meta.timing == "before_main")


class InvalidSupportError(ValidationError):
    """Raised when a Supporting Skill cannot legally apply to the main test."""


@dataclass(frozen=True, init=False)
class SupportSpec:
    """What a user configured for a Supporting Skill (no dice state on input).

    Accepts ``kind`` as ``SupportKind`` or its exact display string and ``ratings``/``names``
    as any iterable, coercing them to typed tuples, and rejects unknown kinds or wrong
    numbers of ratings immediately. Per-attempt supporting dice are generated lazily by
    the engine (or supplied via ``support_rolls``) rather than stored on user input.
    """

    kind: SupportKind
    ratings: tuple[int, ...]
    names: tuple[str, ...]

    def __init__(self, kind: SupportKind | str, ratings: Iterable[int], names: Iterable[str] | None = None) -> None:
        try:
            resolved_kind = SupportKind(kind)
        except ValueError:
            raise ValidationError(f"Unknown supporting skill: {kind!r}.") from None
        try:
            ratings_tuple = tuple(ratings)
        except TypeError:
            raise ValidationError("Supporting skill ratings must be a list of whole numbers.") from None
        names_tuple = tuple(names or ())
        object.__setattr__(self, "kind", resolved_kind)
        object.__setattr__(self, "ratings", ratings_tuple)
        object.__setattr__(self, "names", names_tuple)

        meta = SUPPORT_SPECS[resolved_kind]
        if not (1 <= len(ratings_tuple) <= meta.max_rolls):
            if meta.max_rolls > 1:
                raise ValidationError(f"{resolved_kind.value} takes 1 to {meta.max_rolls} supporting skill ratings.")
            raise ValidationError(f"{resolved_kind.value} takes exactly one supporting skill rating.")
        for rating in ratings_tuple:
            try:
                validate_skill_rating(rating, "Supporting skill rating")
            except ValidationError as error:
                raise ValidationError(*error.messages) from None


# Familiar alias so callers can write Support(...) for input configuration.
Support = SupportSpec


def support_problem(skill_rating: int, difficulty: Difficulty, support: SupportSpec) -> str | None:
    """Explain why a Supporting Skill cannot help this Main Skill Test, or None if it can."""
    difficulty = Difficulty(difficulty)
    try:
        kind = SupportKind(support.kind)
    except ValueError:
        return f"Unknown supporting skill: {support.kind!r}."
    if kind not in SUPPORT_SPECS:
        return f"Unknown supporting skill: {support.kind!r}."
    meta = SUPPORT_SPECS[kind]
    ratings = tuple(support.ratings)
    if not ratings or len(ratings) > meta.max_rolls:
        if meta.max_rolls > 1:
            return f"{kind.value} requires between 1 and {meta.max_rolls} ratings."
        return f"{kind.value} requires exactly one rating."
    if difficulty in NO_ROLL:
        return f"{kind.value} needs a test with a die roll, not an {title(difficulty)} one."
    higher = meta.relation == "higher"
    if any((rating > skill_rating) != higher for rating in ratings):
        relation = "higher than" if higher else "equal to or lower than"
        return f"{kind.value} needs supporting skill ratings {relation} the main skill rating ({skill_rating})."
    if kind == SupportKind.GAMBIT and DIFFICULTY_INDEX[difficulty] >= DIFFICULTY_INDEX[Difficulty.STANDARD]:
        return "Gambit needs a test that is already harder than Standard."
    return None


def validate_support(skill_rating: int, difficulty: Difficulty, support: SupportSpec | None) -> SupportSpec | None:
    """Validate a SupportSpec against domain rules and raise InvalidSupportError if invalid."""
    if support is None:
        return None
    try:
        spec = (
            support if isinstance(support, SupportSpec) else SupportSpec(support.kind, support.ratings, support.names)
        )
    except ValidationError as error:
        raise InvalidSupportError(*error.messages) from None
    problem = support_problem(skill_rating, difficulty, spec)
    if problem:
        raise InvalidSupportError(problem)
    return spec


def roll_d100(rng: Rng | None = None) -> int:
    """Roll a single d100 using an injectable RNG (defaults to SystemRandom)."""
    value = _SYSTEM_RNG.randint(1, MAX_ROLL) if rng is None else rng()
    validated = validate_roll(value, "Rolled die")
    assert validated is not None
    return validated


def modify_skill_rating(skill_rating: int, difficulty: Difficulty, modifier: int = 0) -> int:
    difficulty = Difficulty(difficulty)
    adjusted = skill_rating + modifier
    multiplier = DIFFICULTY_MULTIPLIER[difficulty]
    if multiplier is None:
        return adjusted
    # Exact fractions so rounding up (math.ceil) cannot drift at integer boundaries.
    return math.ceil(adjusted * multiplier)


def difficulty_multiplier_label(difficulty: Difficulty) -> str:
    """Human-readable exact multiplier label, e.g. '2/3', '1.5', 'no roll'."""
    multiplier = DIFFICULTY_MULTIPLIER[Difficulty(difficulty)]
    if multiplier is None:
        return "no roll"
    if multiplier.denominator != 1 and multiplier.denominator != 2 and multiplier.denominator != 10:
        return f"{multiplier.numerator}/{multiplier.denominator}"
    return f"{float(multiplier):g}"


@dataclass(frozen=True)
class DieResult:
    roll: int | None
    tier: Tier
    success: bool


def resolve_test(
    skill_rating: int,
    roll: int | None = None,
    difficulty: Difficulty = Difficulty.STANDARD,
    *,
    rng: Rng | None = None,
) -> DieResult:
    """Resolve an already-modified skill rating on a Tiered Test (or no-roll difficulty)."""
    difficulty = Difficulty(difficulty)
    if difficulty == Difficulty.AUTOMATIC:
        # Automatic Tiered Tests count as the best possible Grand Success.
        return DieResult(None, Tier.GRAND_SUCCESS, True)
    if difficulty == Difficulty.IMPOSSIBLE:
        return DieResult(None, Tier.SERIOUS_FAILURE, False)

    roll = validate_roll(roll, "Manual roll")
    if roll is None:
        roll = roll_d100(rng)

    # Fixed values: specific numbers always override ranges.
    if roll == 100:
        return DieResult(roll, Tier.FUMBLE, False)
    if roll == 99:
        tier = Tier.FUMBLE if skill_rating < 100 else Tier.SERIOUS_FAILURE
        return DieResult(roll, tier, False)
    if 96 <= roll <= 98:
        return DieResult(roll, Tier.SERIOUS_FAILURE, False)

    crit_thresh = max(math.ceil(Fraction(skill_rating, 10)), 1)
    grand_thresh = math.ceil(Fraction(skill_rating * 3, 10))
    superb_thresh = math.ceil(Fraction(skill_rating * 3, 5))
    standard_thresh = max(skill_rating, 5)
    partial_failure_thresh = math.ceil(Fraction(skill_rating * 3, 2))
    failure_thresh = skill_rating * 2

    if roll <= crit_thresh:
        return DieResult(roll, Tier.CRITICAL_SUCCESS, True)
    if roll <= grand_thresh:
        return DieResult(roll, Tier.GRAND_SUCCESS, True)
    if roll <= superb_thresh:
        return DieResult(roll, Tier.SUPERB_SUCCESS, True)
    if roll <= standard_thresh:
        return DieResult(roll, Tier.STANDARD_SUCCESS, True)
    if roll <= partial_failure_thresh:
        return DieResult(roll, Tier.PARTIAL_FAILURE, False)
    if roll <= failure_thresh:
        return DieResult(roll, Tier.FAILURE, False)
    return DieResult(roll, Tier.SERIOUS_FAILURE, False)


def flip_roll(roll: int) -> int:
    """Swap a d100's tens and units dice: 71 becomes 17, 07 becomes 70, and 00 (100) stays 100."""
    return roll % 10 * 10 + roll // 10 % 10 or 100


def title(member: Enum) -> str:
    return member.name.replace("_", " ").title()


def shift(difficulty: Difficulty, *, easier: int = 0, negate: int = 0) -> Difficulty:
    """Move a difficulty by steps; negating penalties stops at Standard, and four steps reach Automatic or Impossible."""
    difficulty = Difficulty(difficulty)
    steps = DIFFICULTY_LADDER
    index = DIFFICULTY_INDEX[difficulty]
    index = max(index, min(index + negate, DIFFICULTY_INDEX[Difficulty.STANDARD]))
    return steps[min(max(index + easier, 0), len(steps) - 1)]


def improve(tier: Tier, tiers: int = 1) -> Tier:
    return Tier(min(tier + tiers, Tier.CRITICAL_SUCCESS))


@dataclass(frozen=True)
class Step:
    """One structured event in a test trace, in chronological order."""

    kind: str  # "main", "support", "support_skipped", "flip", "auto_fumble"
    label: str = ""
    skill_name: str | None = None
    target: int | None = None
    roll: int | None = None
    tier: Tier | None = None
    difficulty: Difficulty | None = None
    same_roll: bool = False
    new_difficulty: Difficulty | None = None
    bonus_tiers: int = 0


@dataclass(frozen=True)
class TestOutcome:
    """Structured result of one Tiered Test (including any Supporting Skill)."""

    name: str
    base_skill: int
    target: int
    difficulty: Difficulty
    modifier: int
    effective_difficulty: Difficulty
    skill_name: str | None
    main_roll: int | None
    roll: int | None
    tiebreak_roll: int | None
    tier: Tier
    success: bool
    granted_success: bool = False
    auto_fumble: bool = False
    roll_source: RollSource = RollSource.BOT
    steps: tuple[Step, ...] = ()


class Winner(StrEnum):
    YOUR = "your"
    OPPONENT = "opponent"
    BOTH_FAIL = "both_fail"
    TIE = "tie"


@dataclass(frozen=True)
class OpposedOutcome:
    your: TestOutcome
    opponent: TestOutcome | None
    winner: Winner | None
    margin: int = 0
    by_tiebreak: bool = False
    magnitude: str | None = None


class _TestRun:
    """Mutable working state for one test execution, producing immutable TestOutcome."""

    def __init__(
        self,
        name: str,
        skill_rating: int,
        difficulty: Difficulty,
        modifier: int,
        roll: int | None,
        skill_name: str | None,
        support: SupportSpec | None,
        support_rolls: Sequence[int] | None,
        rng: Rng | None,
        roll_source: RollSource | None,
    ) -> None:
        self.name = name
        self.base_skill = skill_rating
        self.difficulty = Difficulty(difficulty)
        self.diff = self.difficulty
        self.modifier = modifier
        self.roll = validate_roll(roll, "Manual roll")
        self.roll_source = (
            (RollSource.MANUAL if self.roll is not None else RollSource.BOT)
            if roll_source is None
            else RollSource(roll_source)
        )
        self.skill_name = skill_name
        self.support = validate_support(skill_rating, self.difficulty, support)
        self.kind: SupportKind | None = self.support.kind if self.support is not None else None
        self.rng = rng
        self.dice: Iterator[int] | None = iter(support_rolls) if support_rolls is not None else None

        self.steps: list[Step] = []
        self.first: Tier | None = None
        self.bonus = 0
        self.auto_fumble = False
        self.flipped = False

        self.target = modify_skill_rating(self.base_skill, self.diff, self.modifier)
        self.results = resolve_test(self.target, self.roll, self.diff, rng=self.rng)
        # resolve_test drew from rng if self.roll was None; capture the actual main roll.
        self.roll = self.results.roll

    def supporting(self, i: int, support_difficulty: Difficulty | None = None, same_roll: bool = False) -> Tier:
        assert self.support is not None and self.kind is not None
        sd = self.difficulty if support_difficulty is None else support_difficulty
        support_target = modify_skill_rating(self.support.ratings[i], sd)
        if same_roll:
            die_roll = self.roll
        elif self.dice is not None:
            try:
                die_roll = next(self.dice)
            except StopIteration:
                die_roll = roll_d100(self.rng)
            die_roll = validate_roll(die_roll, "Support roll")
        else:
            die_roll = roll_d100(self.rng)
        result = resolve_test(support_target, die_roll, sd)
        skill_name = self.support.names[i] if i < len(self.support.names) else ""
        step = Step(
            kind="support",
            label=self.kind.value,
            skill_name=skill_name or None,
            target=support_target,
            roll=result.roll,
            tier=result.tier,
            difficulty=sd,
            same_roll=same_roll,
        )
        self.steps.append(step)
        return result.tier

    def run_pre_main(self) -> None:
        if self.kind in PRE_MAIN_KINDS:
            assert self.kind is not None
            support_difficulty = (
                shift(self.difficulty, easier=-1) if self.kind == SupportKind.GAMBIT else self.difficulty
            )
            first = self.supporting(0, support_difficulty)
            self.first = first
            if self.kind in (SupportKind.FORETELLING, SupportKind.GAMBIT) and first != Tier.FUMBLE:
                table = FORETELLING if self.kind == SupportKind.FORETELLING else GAMBIT
                negate, easier, self.bonus = table[first]
                new_diff = shift(self.difficulty, easier=easier, negate=negate)
                # Record the difficulty shift on the support step so formatters can narrate it.
                prev = self.steps[-1]
                self.steps[-1] = Step(
                    kind=prev.kind,
                    label=prev.label,
                    skill_name=prev.skill_name,
                    target=prev.target,
                    roll=prev.roll,
                    tier=prev.tier,
                    difficulty=prev.difficulty,
                    same_roll=prev.same_roll,
                    new_difficulty=new_diff,
                    bonus_tiers=self.bonus,
                )
                self.diff = new_diff

        self.target = modify_skill_rating(self.base_skill, self.diff, self.modifier)
        if self.kind in (SupportKind.FORETELLING, SupportKind.GAMBIT) and self.first == Tier.FUMBLE:
            self.auto_fumble = True
            self.results = DieResult(None, Tier.FUMBLE, False)
            self.roll = None
            self.roll_source = RollSource.BOT
            self.steps.append(Step(kind="auto_fumble", tier=Tier.FUMBLE))
        else:
            self.results = resolve_test(self.target, self.roll, self.diff, rng=self.rng)
            self.roll = self.results.roll
            self.steps.append(
                Step(
                    kind="main",
                    label=self.name,
                    target=self.target,
                    roll=self.results.roll,
                    tier=self.results.tier,
                    difficulty=self.diff,
                )
            )

    def run_post_main(self) -> Tier:
        kind = self.kind
        if kind is None:
            return self.results.tier
        assert self.support is not None

        main = self.results.tier

        if main == Tier.FUMBLE:
            # Fumbles always stay Fumbles, so support not rolled yet goes unused.
            if self.first is None:
                self._skipped(kind)
            return main

        handler = _SUPPORT_HANDLERS[kind]
        return handler(self, main)

    def _skipped(self, kind: SupportKind) -> None:
        self.steps.append(Step(kind="support_skipped", label=kind.value))

    def run(self) -> TestOutcome:
        if self.support is None or self.difficulty in NO_ROLL:
            self.results = resolve_test(self.target, self.roll, self.diff, rng=self.rng)
            self.roll = self.results.roll
            if self.difficulty in NO_ROLL:
                self.roll_source = RollSource.BOT
            final = self.results.tier
            steps: tuple[Step, ...] = (
                Step(
                    kind="main",
                    label=self.name,
                    target=self.target,
                    roll=self.results.roll,
                    tier=final,
                    difficulty=self.diff,
                ),
            )
        else:
            self.run_pre_main()
            final = self.run_post_main()
            steps = tuple(self.steps)

        # A success granted to a failed roll has no positive d100 result to win ties with.
        granted = (
            final >= Tier.STANDARD_SUCCESS
            and self.results.tier < Tier.STANDARD_SUCCESS
            and self.kind != SupportKind.USURPING
        )
        tiebreak_roll = 0 if granted else self.results.roll
        display_roll = self.results.roll
        return TestOutcome(
            name=self.name,
            base_skill=self.base_skill,
            target=self.target,
            difficulty=self.difficulty,
            modifier=self.modifier,
            effective_difficulty=self.diff,
            skill_name=self.skill_name,
            main_roll=self.roll,
            roll=display_roll,
            tiebreak_roll=tiebreak_roll,
            tier=final,
            success=final >= Tier.STANDARD_SUCCESS,
            granted_success=granted,
            auto_fumble=self.auto_fumble,
            roll_source=self.roll_source,
            steps=steps,
        )


# Handlers below operate on _TestRun after the main roll (non-Fumble main only).


def _after_forecast_or_gambit(run: _TestRun, main: Tier) -> Tier:
    return improve(main, run.bonus)


def _after_reining(run: _TestRun, main: Tier) -> Tier:
    assert run.first is not None
    s = Tier.STANDARD_SUCCESS
    if run.first >= s:
        return improve(max(run.first, main)) if main >= s else s
    if main < s:
        return max(run.first, main)
    return main


def _after_ward(run: _TestRun, main: Tier) -> Tier:
    assert run.first is not None
    s = Tier.STANDARD_SUCCESS
    if run.first >= s and main < s:
        if run.first == Tier.CRITICAL_SUCCESS:
            return s
        # Each Level of Success softens the failure, but at best to a Partial Failure.
        # (Fumbles never reach here: Fumbles stay Fumbles by design.)
        return Tier(min(main + run.first - Tier.PARTIAL_FAILURE, Tier.PARTIAL_FAILURE))
    return main


def _after_mirror(run: _TestRun, main: Tier) -> Tier:
    assert run.first is not None
    if run.first >= Tier.STANDARD_SUCCESS and run.roll is not None:
        flipped = resolve_test(run.target, flip_roll(run.roll), run.diff)
        # A higher roll in the same Tier wins opposed ties, so it is also worth flipping for.
        if (flipped.tier, flipped.roll or 0) > (main, run.roll):
            run.steps.append(Step(kind="flip", label=SupportKind.MIRROR.value, roll=flipped.roll, tier=flipped.tier))
            run.results = flipped
            run.roll_source = RollSource.BOT
            return flipped.tier
    return main


def _after_usurping(run: _TestRun, main: Tier) -> Tier:
    return max(main, run.supporting(0, same_roll=True))


def _after_honing_or_bolstering(run: _TestRun, main: Tier) -> Tier:
    if run.kind == SupportKind.HONING and main < Tier.STANDARD_SUCCESS:
        run._skipped(run.kind)
        return main
    if run.supporting(0, same_roll=True) > main:
        return improve(main)
    return main


def _after_attune(run: _TestRun, main: Tier) -> Tier:
    if run.supporting(0, same_roll=True) >= Tier.STANDARD_SUCCESS and main >= Tier.STANDARD_SUCCESS:
        return improve(main)
    return main


def _after_empowering(run: _TestRun, main: Tier) -> Tier:
    if main < Tier.STANDARD_SUCCESS:
        run._skipped(SupportKind.EMPOWERING)
        return main
    return max(main, run.supporting(0))


def _after_temper(run: _TestRun, main: Tier) -> Tier:
    if main < Tier.STANDARD_SUCCESS:
        run._skipped(SupportKind.TEMPER)
        return main
    return improve(main) if run.supporting(0) >= Tier.STANDARD_SUCCESS else main


def _after_mend(run: _TestRun, main: Tier) -> Tier:
    if main >= Tier.STANDARD_SUCCESS:
        run._skipped(SupportKind.MEND)
        return main
    return improve(main) if run.supporting(0, shift(run.difficulty, negate=1)) >= Tier.STANDARD_SUCCESS else main


def _after_redeem(run: _TestRun, main: Tier) -> Tier:
    if main >= Tier.STANDARD_SUCCESS:
        run._skipped(SupportKind.REDEEM)
        return main
    return Tier.STANDARD_SUCCESS if run.supporting(0) >= Tier.STANDARD_SUCCESS else main


def _after_rally(run: _TestRun, main: Tier) -> Tier:
    assert run.support is not None
    if main >= Tier.STANDARD_SUCCESS:
        run._skipped(SupportKind.RALLY)
        return main
    final = main
    # Each success, at a stacking one-step penalty, softens the failure; any failure ends the Rally.
    for i in range(len(run.support.ratings)):
        if (
            final >= Tier.STANDARD_SUCCESS
            or run.supporting(i, shift(run.difficulty, easier=-i)) < Tier.STANDARD_SUCCESS
        ):
            break
        final = Tier(final + 1)
    return final


_SupportHandler = Callable[[_TestRun, Tier], Tier]

# Typed dispatch table keyed by SupportKind — adding or renaming a kind cannot silently fall through.
_SUPPORT_HANDLERS: dict[SupportKind, _SupportHandler] = {
    SupportKind.FORETELLING: _after_forecast_or_gambit,
    SupportKind.GAMBIT: _after_forecast_or_gambit,
    SupportKind.REINING: _after_reining,
    SupportKind.WARD: _after_ward,
    SupportKind.MIRROR: _after_mirror,
    SupportKind.USURPING: _after_usurping,
    SupportKind.HONING: _after_honing_or_bolstering,
    SupportKind.BOLSTERING: _after_honing_or_bolstering,
    SupportKind.ATTUNE: _after_attune,
    SupportKind.EMPOWERING: _after_empowering,
    SupportKind.TEMPER: _after_temper,
    SupportKind.MEND: _after_mend,
    SupportKind.REDEEM: _after_redeem,
    SupportKind.RALLY: _after_rally,
}

assert set(_SUPPORT_HANDLERS) == set(SupportKind), "Every SupportKind must have exactly one handler."


def perform_test(
    name: str,
    skill_rating: int,
    difficulty: Difficulty = Difficulty.STANDARD,
    modifier: int = 0,
    roll: int | None = None,
    skill_name: str | None = None,
    support: SupportSpec | None = None,
    support_rolls: Sequence[int] | None = None,
    rng: Rng | None = None,
    roll_source: RollSource | None = None,
) -> TestOutcome:
    """Resolve a Tiered Test and any Supporting Skills, returning a structured TestOutcome.

    Raises ValidationError for invalid skill ratings/modifiers/manual rolls and
    InvalidSupportError (a ValidationError subclass) for illegal Supporting Skills.
    Supporting dice are only rolled when a support is actually tested (unless pre-supplied
    via ``support_rolls``); those supplied dice are consumed only on demand.
    """
    skill_rating = validate_skill_rating(skill_rating)
    modifier = validate_modifier(modifier)
    if difficulty is None:  # Defensive for dynamic callers bypassing type checks.
        difficulty = Difficulty.STANDARD
    difficulty = Difficulty(difficulty)
    if roll_source is not None:
        roll_source = RollSource(roll_source)
    run = _TestRun(name, skill_rating, difficulty, modifier, roll, skill_name, support, support_rolls, rng, roll_source)
    return run.run()


def describe_roll(
    subject: str,
    skill_rating: int,
    results: TestOutcome | DieResult | dict,
    *,
    original_skill_rating: int | None = None,
    difficulty: Difficulty = Difficulty.STANDARD,
    modifier: int = 0,
    manual: bool = False,
) -> str:
    """Render one roll line (without trailing punctuation) with target provenance."""
    roll_value = results.roll if not isinstance(results, dict) else results.get("roll")
    success = results.success if not isinstance(results, dict) else bool(results.get("success"))
    details = _target_detail(original_skill_rating, skill_rating, Difficulty(difficulty), modifier)
    suffix = f" [{details}]" if details else ""
    subject_text = escape_inline(subject)
    if roll_value is None:
        action = "succeeds automatically" if success else "cannot attempt an impossible test"
        return f"{subject_text} {action}{suffix}"
    manual_tag = " (manual roll)" if manual else ""
    return f"{subject_text} rolled: **{roll_value}**{manual_tag} with a target of **{skill_rating}**{suffix}"


def _target_detail(original: int | None, target: int, difficulty: Difficulty, modifier: int) -> str:
    if difficulty in NO_ROLL:
        return f"modifier: {modifier:+d}" if modifier else ""
    if difficulty == Difficulty.STANDARD:
        if original is not None and (original != target or modifier):
            expr = f"{original} {modifier:+d}" if modifier else f"{original}"
            return f"{expr} = {target}"
        if modifier:
            return f"modifier: {modifier:+d}"
        return ""
    mult = DIFFICULTY_MULTIPLIER[difficulty]
    mult_label = difficulty_multiplier_label(difficulty)
    if original is not None:
        base_expr = f"{original} {modifier:+d}" if modifier else f"{original}"
        expr = f"({base_expr})" if modifier else base_expr
        if mult is not None:
            return f"{expr} × {title(difficulty)} ({mult_label}) = {target}"
        return f"{expr} at {title(difficulty)}"
    return f"{title(difficulty)} ({mult_label})"


def describe_tier(tier: Tier, skill_name: str | None = None) -> str:
    skill_suffix = f" on {escape_inline(skill_name)}" if skill_name else ""
    return f"**{title(tier)}**{skill_suffix}!"


def _format_step(step: Step) -> str:
    label = escape_markdown(step.label)
    if step.kind == "support":
        skill = f" with {escape_inline(step.skill_name)}" if step.skill_name else ""
        sd = step.difficulty or Difficulty.STANDARD
        hardness = "" if sd == Difficulty.STANDARD else f" ({title(sd)})"
        if step.roll is None:
            action = "cannot be attempted"
        else:
            rolled = "the same roll" if step.same_roll else f"rolled **{step.roll}**"
            action = f"{rolled} with a target of **{step.target}**"
        line = f"*{label}*{skill}{hardness}: {action}"
        if step.new_difficulty is not None:
            stayed = step.new_difficulty == step.difficulty
            line += f"; the test {'stays' if stayed else 'becomes'} {title(step.new_difficulty)}"
            if step.bonus_tiers:
                tiers_word = "Tier" if step.bonus_tiers == 1 else "Tiers"
                line += f", +{step.bonus_tiers} {tiers_word} to the roll"
        assert step.tier is not None
        return f"{line} → {title(step.tier)}"
    if step.kind == "support_skipped":
        return f"*{label}*: not used"
    if step.kind == "flip":
        assert step.roll is not None and step.tier is not None
        return f"*{label}*: flipped to **{step.roll}** → {title(step.tier)}"
    raise ValueError(f"Unknown trace step kind: {step.kind}")


def format_test(outcome: TestOutcome, comment: str | None = None) -> str:
    """Render a TestOutcome as Markdown, escaping user text at the boundary."""
    lines: list[str] = []
    for step in outcome.steps:
        if step.kind == "main":
            assert step.tier is not None
            main_line = _main_line_for_step(outcome, step)
            lines.append(f"{main_line} → {title(step.tier)}" if step.roll is not None else f"{main_line}.")
        elif step.kind == "auto_fumble":
            lines.append(f"{escape_inline(outcome.name)} fumbles automatically.")
        else:
            lines.append(_format_step(step))
    lines.append(describe_tier(outcome.tier, outcome.skill_name))

    body = "\n".join(lines)
    prefix = format_comment(comment)
    return f"{prefix}\n{body}" if prefix else body


def _main_line_for_step(outcome: TestOutcome, step: Step) -> str:
    view = DieResult(
        roll=step.roll,
        tier=step.tier or outcome.tier,
        success=step.tier >= Tier.STANDARD_SUCCESS if step.tier is not None else False,
    )
    return describe_roll(
        outcome.name,
        step.target if step.target is not None else outcome.target,
        view,
        original_skill_rating=outcome.base_skill,
        difficulty=step.difficulty or outcome.effective_difficulty,
        modifier=outcome.modifier,
        manual=outcome.roll_source == RollSource.MANUAL and step.roll is not None,
    )


def get_victory_magnitude(levels_of_success: int) -> str:
    """Name the magnitude of a victory from its nonnegative tier difference."""
    if levels_of_success >= 6:
        return "Absolute"
    if levels_of_success >= 4:
        return "Overwhelming"
    if levels_of_success >= 2:
        return "Decisive"
    if levels_of_success == 1:
        return "Clear"
    return "Marginal"


def resolve_opposed(
    your_skill_rating: int,
    your_difficulty: Difficulty = Difficulty.STANDARD,
    your_modifier: int = 0,
    your_roll: int | None = None,
    opponent_skill_rating: int | None = None,
    opponent_difficulty: Difficulty = Difficulty.STANDARD,
    opponent_modifier: int = 0,
    opponent_roll: int | None = None,
    your_name: str = "You",
    opponent_name: str = "Your opponent",
    your_skill_name: str | None = None,
    opponent_skill_name: str | None = None,
    your_support: SupportSpec | None = None,
    opponent_support: SupportSpec | None = None,
    *,
    your_support_rolls: Sequence[int] | None = None,
    opponent_support_rolls: Sequence[int] | None = None,
    your_roll_source: RollSource | None = None,
    opponent_roll_source: RollSource | None = None,
    rng: Rng | None = None,
) -> OpposedOutcome:
    """Resolve one or two participants into a structured OpposedOutcome."""
    your = perform_test(
        your_name,
        your_skill_rating,
        Difficulty(your_difficulty),
        your_modifier,
        your_roll,
        your_skill_name,
        your_support,
        your_support_rolls,
        rng,
        your_roll_source,
    )
    if opponent_skill_rating is None:
        return OpposedOutcome(your=your, opponent=None, winner=None)

    opponent = perform_test(
        opponent_name,
        opponent_skill_rating,
        Difficulty(opponent_difficulty),
        opponent_modifier,
        opponent_roll,
        opponent_skill_name,
        opponent_support,
        opponent_support_rolls,
        rng,
        opponent_roll_source,
    )

    # Explicit tie-break decision table (documented in RULES.md):
    # 1. Both sides fail (including any combination of Failure/Fumble) -> both fail, no levels of success.
    # 2. Different tiers -> higher tier wins; magnitude comes from tier difference.
    # 3. Same tier (both non-failing):
    #    a. Both have an eligible d100 comparison value -> higher tiebreak_roll wins
    #       (support-granted successes on a failed roll use 0, so a real positive roll beats them;
    #       Usurping and Mirror-flipped results use their actual d100).
    #    b. Otherwise (equal tiebreak_roll, or no-roll outcomes like Automatic/Impossible):
    #       higher unmodified base skill rating wins (never the modified target).
    #    c. Still tied -> true tie.
    if not your.success and not opponent.success:
        return OpposedOutcome(your=your, opponent=opponent, winner=Winner.BOTH_FAIL)

    differential = your.tier - opponent.tier
    if differential > 0:
        return OpposedOutcome(
            your=your,
            opponent=opponent,
            winner=Winner.YOUR,
            margin=differential,
            magnitude=get_victory_magnitude(differential),
        )
    if differential < 0:
        return OpposedOutcome(
            your=your,
            opponent=opponent,
            winner=Winner.OPPONENT,
            margin=-differential,
            magnitude=get_victory_magnitude(-differential),
        )

    yr, oroll = your.tiebreak_roll, opponent.tiebreak_roll
    if yr is not None and oroll is not None and yr != oroll:
        winner = Winner.YOUR if yr > oroll else Winner.OPPONENT
    elif your.base_skill != opponent.base_skill:
        winner = Winner.YOUR if your.base_skill > opponent.base_skill else Winner.OPPONENT
    else:
        return OpposedOutcome(your=your, opponent=opponent, winner=Winner.TIE, by_tiebreak=True)

    return OpposedOutcome(
        your=your,
        opponent=opponent,
        winner=winner,
        margin=0,
        by_tiebreak=True,
        magnitude=get_victory_magnitude(0),
    )


def _victory_label(outcome: TestOutcome) -> str:
    label = escape_inline(outcome.name)
    if outcome.skill_name:
        label += f" ({escape_inline(outcome.skill_name)})"
    return f"{label} wins"


def format_opposed(outcome: OpposedOutcome, comment: str | None = None) -> str:
    """Render an OpposedOutcome (or single-participant outcome) as Markdown."""
    if outcome.opponent is None or outcome.winner is None:
        return format_test(outcome.your, comment)

    you = outcome.your
    opp = outcome.opponent
    body = f"{format_test(you)}\n\n{format_test(opp)}"

    if outcome.winner == Winner.BOTH_FAIL:
        winner_str = f"{escape_inline(you.name)} and {escape_inline(opp.name)} both fail."
    elif outcome.winner == Winner.TIE:
        winner_str = "A true tie."
    else:
        winner_outcome = you if outcome.winner == Winner.YOUR else opp
        label = _victory_label(winner_outcome)
        if outcome.by_tiebreak:
            winner_str = f"{label} by tiebreak (same Tier)"
        else:
            level_label = "Level" if outcome.margin == 1 else "Levels"
            winner_str = f"{label} with **{outcome.margin} {level_label} of Success**!"
        magnitude = outcome.magnitude or get_victory_magnitude(outcome.margin)
        winner_str += f"\nMagnitude of victory: **{magnitude}**."

    full = f"{body}\n\n{winner_str}"
    prefix = format_comment(comment)
    return f"{prefix}\n{full}" if prefix else full


def build_tiered_result(
    skill_rating: int,
    difficulty: Difficulty = Difficulty.STANDARD,
    modifier: int = 0,
    roll: int | None = None,
    your_name: str = "You",
    comment: str | None = None,
    skill_name: str | None = None,
    support: SupportSpec | None = None,
    *,
    support_rolls: Sequence[int] | None = None,
    rng: Rng | None = None,
    roll_source: RollSource | None = None,
) -> str:
    """Resolve a single test and return its public Markdown result message."""
    outcome = perform_test(
        your_name,
        skill_rating,
        difficulty,
        modifier,
        roll,
        skill_name,
        support,
        support_rolls,
        rng,
        roll_source,
    )
    return format_test(outcome, comment)


def build_opposed_result(
    your_skill_rating: int,
    your_difficulty: Difficulty = Difficulty.STANDARD,
    your_modifier: int = 0,
    your_roll: int | None = None,
    opponent_skill_rating: int | None = None,
    opponent_difficulty: Difficulty = Difficulty.STANDARD,
    opponent_modifier: int = 0,
    opponent_roll: int | None = None,
    your_name: str = "You",
    opponent_name: str = "Your opponent",
    comment: str | None = None,
    your_skill_name: str | None = None,
    opponent_skill_name: str | None = None,
    your_support: SupportSpec | None = None,
    opponent_support: SupportSpec | None = None,
    *,
    your_support_rolls: Sequence[int] | None = None,
    opponent_support_rolls: Sequence[int] | None = None,
    your_roll_source: RollSource | None = None,
    opponent_roll_source: RollSource | None = None,
    rng: Rng | None = None,
) -> str:
    """Resolve opposed tests (or a single participant) and return the Markdown result."""
    outcome = resolve_opposed(
        your_skill_rating=your_skill_rating,
        your_difficulty=your_difficulty,
        your_modifier=your_modifier,
        your_roll=your_roll,
        opponent_skill_rating=opponent_skill_rating,
        opponent_difficulty=opponent_difficulty,
        opponent_modifier=opponent_modifier,
        opponent_roll=opponent_roll,
        your_name=your_name,
        opponent_name=opponent_name,
        your_skill_name=your_skill_name,
        opponent_skill_name=opponent_skill_name,
        your_support=your_support,
        opponent_support=opponent_support,
        your_support_rolls=your_support_rolls,
        opponent_support_rolls=opponent_support_rolls,
        your_roll_source=your_roll_source,
        opponent_roll_source=opponent_roll_source,
        rng=rng,
    )
    return format_opposed(outcome, comment)


__all__ = [
    "DIFFICULTY_INDEX",
    "DIFFICULTY_LADDER",
    "DIFFICULTY_MULTIPLIER",
    "FORETELLING",
    "GAMBIT",
    "HIGHER_SUPPORTS",
    "NO_ROLL",
    "RULEBOOK_CORE_COMMIT",
    "RULEBOOK_CORE_URL",
    "SUPPORT_SPECS",
    "SUPPORTS",
    "Difficulty",
    "DieResult",
    "InvalidSupportError",
    "OpposedOutcome",
    "Rng",
    "RollSource",
    "Step",
    "Support",
    "SupportKind",
    "SupportSpec",
    "SupportSpecMeta",
    "TestOutcome",
    "Tier",
    "Winner",
    "build_opposed_result",
    "build_tiered_result",
    "describe_roll",
    "describe_tier",
    "difficulty_multiplier_label",
    "flip_roll",
    "format_opposed",
    "format_test",
    "get_victory_magnitude",
    "improve",
    "modify_skill_rating",
    "perform_test",
    "resolve_opposed",
    "resolve_test",
    "roll_d100",
    "shift",
    "support_problem",
    "title",
    "validate_support",
]
