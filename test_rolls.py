"""Tiered results must match the pinned Mythodes Akmon rulebook sources and RULES.md.

Rulebook baseline (pinned):
- Core Tiered Tests and difficulties: Mythodes_Akmon/chapters/Skills.typ in RPG-Code at commit
  6e8614c94f56cc5951c422b6f848878abe505581
  https://github.com/VassilisRoussochatzakis/RPG-Code/blob/6e8614c94f56cc5951c422b6f848878abe505581/Mythodes_Akmon/chapters/Skills.typ
- Supporting Skills tables: revised Gambit table (MythodesServitor commit
  71b974d5bd670ea3be58b035d919956f283295af) and revised Foretelling table + "Fumbles stay Fumbles"
  (MythodesServitor commit e86d5c09caacab6eb53f6248da755a18fe484c1c).
"""

from __future__ import annotations

import inspect
import math
import random
import unittest
from fractions import Fraction

from rolls import (
    DIFFICULTY_INDEX,
    DIFFICULTY_LADDER,
    DIFFICULTY_MULTIPLIER,
    RULEBOOK_CORE_COMMIT,
    RULEBOOK_CORE_URL,
    SUPPORT_SPECS,
    SUPPORTS,
    Difficulty,
    InvalidSupportError,
    RollSource,
    Support,
    SupportKind,
    SupportSpec,
    Tier,
    Winner,
    build_opposed_result,
    build_tiered_result,
    difficulty_multiplier_label,
    flip_roll,
    format_opposed,
    format_test,
    modify_skill_rating,
    perform_test,
    resolve_opposed,
    resolve_test,
    shift,
    support_problem,
)
from text_utils import clean_inline, escape_inline, format_comment

D = Difficulty
T = Tier
TABLES = {
    40: [
        (1, 4, T.CRITICAL_SUCCESS),
        (5, 12, T.GRAND_SUCCESS),
        (13, 24, T.SUPERB_SUCCESS),
        (25, 40, T.STANDARD_SUCCESS),
        (41, 60, T.PARTIAL_FAILURE),
        (61, 80, T.FAILURE),
        (81, 98, T.SERIOUS_FAILURE),
        (99, 100, T.FUMBLE),
    ],
    60: [
        (1, 6, T.CRITICAL_SUCCESS),
        (7, 18, T.GRAND_SUCCESS),
        (19, 36, T.SUPERB_SUCCESS),
        (37, 60, T.STANDARD_SUCCESS),
        (61, 90, T.PARTIAL_FAILURE),
        (91, 95, T.FAILURE),
        (96, 98, T.SERIOUS_FAILURE),
        (99, 100, T.FUMBLE),
    ],
    100: [
        (1, 10, T.CRITICAL_SUCCESS),
        (11, 30, T.GRAND_SUCCESS),
        (31, 60, T.SUPERB_SUCCESS),
        (61, 95, T.STANDARD_SUCCESS),
        (96, 99, T.SERIOUS_FAILURE),
        (100, 100, T.FUMBLE),
    ],
}
# The worked examples from "Supporting Skills": mechanic, main skill, main roll, supporting skills and their own
# rolls (none for mechanics that reuse the main roll, or that must not roll), final result, main difficulty.
SUPPORT_EXAMPLES = [
    ("Honing", 70, 71, [95], [], T.PARTIAL_FAILURE),
    ("Honing", 70, 55, [95], [], T.SUPERB_SUCCESS),
    ("Honing", 20, 11, [101], [], T.GRAND_SUCCESS),
    ("Bolstering", 70, 71, [95], [], T.STANDARD_SUCCESS),
    ("Bolstering", 60, 93, [90], [], T.PARTIAL_FAILURE),
    ("Bolstering", 20, 11, [101], [], T.GRAND_SUCCESS),
    ("Reining", 70, 71, [95], [70], T.STANDARD_SUCCESS),
    ("Reining", 80, 70, [100], [40], T.GRAND_SUCCESS),
    ("Reining", 80, 95, [90], [98], T.PARTIAL_FAILURE),
    ("Reining", 80, 95, [90], [17], T.STANDARD_SUCCESS),
    ("Empowering", 70, 71, [95], [], T.PARTIAL_FAILURE),
    ("Empowering", 80, 70, [100], [40], T.SUPERB_SUCCESS),
    ("Empowering", 80, 70, [100], [20], T.GRAND_SUCCESS),
    # Gambit's supporting 65 is Tested at Formidable (33). Standard eases Hard to Standard (90) and Partial
    # hardens it to Formidable (45); Superb also adds a Tier, and Critical eases it to Easy (135) and adds two.
    ("Gambit", 90, 80, [65], [26], T.STANDARD_SUCCESS, D.HARD),
    ("Gambit", 90, 50, [65], [37], T.PARTIAL_FAILURE, D.HARD),
    ("Gambit", 90, 80, [65], [15], T.SUPERB_SUCCESS, D.HARD),
    ("Gambit", 90, 80, [65], [3], T.CRITICAL_SUCCESS, D.HARD),
    ("Temper", 90, 85, [60], [21], T.SUPERB_SUCCESS),
    ("Temper", 90, 85, [60], [70], T.STANDARD_SUCCESS),
    ("Attune", 90, 85, [60], [], T.STANDARD_SUCCESS),
    ("Attune", 90, 45, [60], [], T.GRAND_SUCCESS),
    ("Ward", 90, 97, [60], [35], T.PARTIAL_FAILURE),
    ("Ward", 50, 99, [30], [2], T.FUMBLE),  # The rules' example lifts this Fumble, but Fumbles always stay Fumbles.
    ("Ward", 50, 80, [30], [8], T.PARTIAL_FAILURE),
    ("Mend", 90, 97, [60], [35], T.FAILURE),
    ("Mend", 50, 78, [30], [25], T.PARTIAL_FAILURE),
    ("Mend", 50, 65, [30], [25], T.STANDARD_SUCCESS),
    ("Rally", 90, 97, [50, 75, 25], [30, 40, 20], T.PARTIAL_FAILURE),
    ("Mirror", 90, 91, [75], [40], T.GRAND_SUCCESS),
    # No worked examples in the rules for these.
    ("Foretelling", 60, 30, [90], [10], T.GRAND_SUCCESS, D.HARD),
    ("Foretelling", 60, 30, [90], [5], T.CRITICAL_SUCCESS, D.HARD),
    ("Foretelling", 60, 1, [90], [100], T.FUMBLE),
    ("Usurping", 50, 60, [80], [], T.STANDARD_SUCCESS),
    ("Redeem", 50, 80, [40], [30], T.STANDARD_SUCCESS),
    # Fumbles always stay Fumbles, whatever the support.
    ("Redeem", 50, 99, [40], [], T.FUMBLE),
    ("Bolstering", 60, 99, [100], [], T.FUMBLE),
    ("Gambit", 90, 100, [65], [15], T.FUMBLE, D.HARD),
]


class TieredRulesTests(unittest.TestCase):
    def test_rulebook_reference_is_pinned(self):
        self.assertEqual(RULEBOOK_CORE_COMMIT, "6e8614c94f56cc5951c422b6f848878abe505581")
        self.assertIn(RULEBOOK_CORE_COMMIT, RULEBOOK_CORE_URL)
        self.assertIn("Skills.typ", RULEBOOK_CORE_URL)

    def test_rulebook_tables(self):
        for skill, rows in TABLES.items():
            for lo, hi, tier in rows:
                for roll in range(lo, hi + 1):
                    result = resolve_test(skill, roll)
                    self.assertEqual(result.tier, tier, (skill, roll))
                    self.assertEqual(result.success, tier >= T.STANDARD_SUCCESS, (skill, roll))

    def test_fixed_rolls_override_thresholds(self):
        for target in (0, 1, 5, 40, 99, 100, 120, 500):
            self.assertEqual(resolve_test(target, 1).tier, T.CRITICAL_SUCCESS)
            for roll in range(2, 6):
                outcome = resolve_test(target, roll)
                self.assertTrue(outcome.success, (target, roll))
                self.assertGreaterEqual(outcome.tier, T.STANDARD_SUCCESS)
            self.assertEqual(resolve_test(target, 100).tier, T.FUMBLE)
            for roll in (96, 97, 98):
                self.assertEqual(resolve_test(target, roll).tier, T.SERIOUS_FAILURE)

    def test_low_rolls_always_succeed(self):
        self.assertEqual(resolve_test(0, 1).tier, T.CRITICAL_SUCCESS)
        for roll in range(2, 6):
            self.assertTrue(resolve_test(1, roll).success, roll)

    def test_tiered_command_uses_tiers(self):
        self.assertIn("Superb Success", build_tiered_result(40, roll=20))
        self.assertIn("Grand Success", build_tiered_result(40, difficulty=Difficulty.AUTOMATIC))

    def test_resolve_test_has_no_dead_nontiered_branch(self):
        self.assertNotIn("tiered", inspect.signature(resolve_test).parameters)

    def test_flip_swaps_d100_dice(self):
        for roll, flipped in ((71, 17), (7, 70), (10, 1), (100, 100), (55, 55)):
            self.assertEqual(flip_roll(roll), flipped, roll)
        self.assertEqual(sorted(flip_roll(roll) for roll in range(1, 101)), list(range(1, 101)))
        for roll in range(1, 101):
            self.assertEqual(flip_roll(flip_roll(roll)), roll)

    def test_supporting_skill_examples(self):
        for kind, main, roll, ratings, rolls, tier, *difficulty in SUPPORT_EXAMPLES:
            sup = Support(kind, ratings, ["Aid"] * len(ratings))
            out = perform_test(
                "Ann",
                main,
                (difficulty or [D.STANDARD])[0],
                roll=roll,
                support=sup,
                support_rolls=rolls or None,
            )
            self.assertEqual(out.tier, tier, (kind, main, roll, rolls))
            self.assertEqual(out.success, tier >= T.STANDARD_SUCCESS)
            text = format_test(out)
            self.assertTrue(text.endswith(f"**{tier.name.replace('_', ' ').title()}**!"), text)
            # Structured trace order: Ward's support runs before the main roll; Temper after a successful main.
            step_kinds = [s.kind for s in out.steps]
            if kind == "Ward":
                self.assertLess(step_kinds.index("support"), step_kinds.index("main"), text)
            elif kind == "Temper" and "support" in step_kinds:
                self.assertGreater(step_kinds.index("support"), step_kinds.index("main"), text)

    def test_standard_modifier_is_shown_in_published_results(self):
        text = build_tiered_result(50, modifier=10, roll=40, your_name="Alice")
        self.assertIn("+10", text)
        self.assertIn("60", text)
        self.assertIn("50", text)
        # Negative modifier also shown at Standard
        neg = build_tiered_result(50, modifier=-10, roll=40, your_name="Alice")
        self.assertIn("-10", neg)
        self.assertIn("40", neg)
        # Non-trivial difficulty with modifier shows a compact formula.
        easy = build_tiered_result(50, difficulty=D.EASY, modifier=10, roll=40, your_name="Alice")
        self.assertIn("Easy (1.5)", easy)
        self.assertIn("90", easy)
        self.assertEqual(difficulty_multiplier_label(D.HARD), "2/3")
        self.assertEqual(difficulty_multiplier_label(D.EASY), "1.5")
        # Default Standard with no modifier omits noisy details.
        plain = build_tiered_result(50, roll=40, your_name="Alice")
        self.assertNotIn("[", plain)

    def test_manual_roll_validation_domain_everywhere(self):
        bad_rolls = (0, 101, -1, True, False, 50.5, "50")
        for bad in bad_rolls:
            for fn in (
                lambda r=bad: perform_test("A", 50, roll=r),
                lambda r=bad: build_tiered_result(50, roll=r),
                lambda r=bad: resolve_test(50, r),
                lambda r=bad: build_opposed_result(50, your_roll=r),
                lambda r=bad: build_opposed_result(50, opponent_skill_rating=40, opponent_roll=r),
            ):
                with self.subTest(bad=bad, fn=fn), self.assertRaises(ValueError):
                    fn()
        for good in (1, 100):
            self.assertIsNotNone(perform_test("A", 50, roll=good).roll)
            self.assertIn("50", build_tiered_result(50, roll=good))

    def test_skill_rating_and_modifier_validation(self):
        for bad_skill in (-100, -1, 1000, True, 50.5, "50"):
            with self.subTest(skill=bad_skill), self.assertRaises(ValueError):
                perform_test("A", bad_skill)  # type: ignore[arg-type]
        for good_skill in (0, 1, 101, 999):
            self.assertEqual(perform_test("A", good_skill, roll=50).base_skill, good_skill)
        for bad_mod in (True, 1.5, "10", 100000):
            with self.subTest(mod=bad_mod), self.assertRaises(ValueError):
                perform_test("A", 50, modifier=bad_mod)  # type: ignore[arg-type]

    def test_support_defaults_never_index_error_and_roll_lazily(self):
        # Mend on success is never tested: RNG must not be called for its support die at all.
        calls: list[int] = []

        def counting_rng() -> int:
            calls.append(1)
            return 20

        out = perform_test("A", 50, roll=30, support=SupportSpec("Mend", [40]), rng=counting_rng)
        self.assertEqual(out.tier, resolve_test(50, 30).tier)
        self.assertEqual(len(calls), 0, "Mend must not draw a support die when main succeeds")

        # Without manual roll, RNG is called exactly once (main die) because Mend is skipped.
        calls.clear()
        out2 = perform_test("A", 50, support=SupportSpec("Mend", [40]), rng=counting_rng)
        self.assertTrue(out2.success)
        self.assertEqual(len(calls), 1)

        # Exhaustive seeds across every SupportKind never raise IndexError from default SupportSpec.
        for kind in SupportKind:
            spec_meta = SUPPORT_SPECS[kind]
            diff = D.HARD if kind == SupportKind.GAMBIT else D.STANDARD
            count = 3 if kind == SupportKind.RALLY else 1
            for seed in range(40):
                main_skill = 80 if spec_meta.relation == "higher" else 50
                ratings = [main_skill + 20] * count if spec_meta.relation == "higher" else [main_skill - 10] * count
                prng = random.Random(seed)
                support = SupportSpec(kind, tuple(ratings))
                out = perform_test("A", main_skill, diff, support=support, rng=lambda p=prng: p.randint(1, 100))
                self.assertIsInstance(out.tier, Tier)
                self.assertEqual(out.success, out.tier >= T.STANDARD_SUCCESS)

    def test_unknown_support_kinds_rejected(self):
        with self.assertRaises(ValueError):
            SupportSpec("NotARealSupport", [20])
        with self.assertRaises(ValueError):
            SupportSpec("not a support", [20], ("x",))

        class FakeSupport:
            kind = "UnknownMechanic"
            ratings = [20]

        problem = support_problem(50, D.STANDARD, FakeSupport())  # type: ignore[arg-type]
        self.assertIsNotNone(problem)
        self.assertIn("Unknown supporting skill", problem or "")

    def test_support_rules_enforced_outside_ui(self):
        bad_cases = [
            (70, D.STANDARD, SupportSpec("Honing", [60])),  # relation: needs higher
            (70, D.STANDARD, SupportSpec("Mend", [80])),  # relation: needs equal or lower
            (90, D.STANDARD, SupportSpec("Gambit", [65])),  # Gambit needs harder than Standard
            (90, D.EASY, SupportSpec("Gambit", [65])),  # easier difficulty also rejected
            (90, D.AUTOMATIC, SupportSpec("Mend", [60])),  # no-roll difficulty
            (90, D.IMPOSSIBLE, SupportSpec("Ward", [30])),  # no-roll difficulty
        ]
        for skill, diff, sup in bad_cases:
            with self.subTest(sup=sup.kind, diff=diff):
                self.assertIsNotNone(support_problem(skill, diff, sup))
                for fn in (
                    lambda s=skill, d=diff, su=sup: perform_test("Ann", s, d, support=su),
                    lambda s=skill, d=diff, su=sup: build_tiered_result(s, d, support=su),
                    lambda s=skill, d=diff, su=sup: build_opposed_result(s, your_difficulty=d, your_support=su),
                ):
                    with self.assertRaises(InvalidSupportError):
                        fn()
                    with self.assertRaises(ValueError):
                        fn()

        # Rating count validation on SupportSpec itself.
        with self.assertRaises(ValueError):
            SupportSpec("Mend", [40, 30])
        with self.assertRaises(ValueError):
            SupportSpec("Rally", [])
        with self.assertRaises(ValueError):
            SupportSpec("Rally", [40, 35, 30, 20])
        self.assertEqual(len(SupportSpec("Rally", [40, 35, 30]).ratings), 3)

    def test_modify_skill_rating_rounding_boundaries(self):
        modifiers = (-70, -25, -10, -3, -1, 0, 1, 2, 5, 7, 13, 25, 50)
        for diff in DIFFICULTY_LADDER:
            mult = DIFFICULTY_MULTIPLIER[diff]
            for skill in (0, 1, 2, 3, 5, 7, 10, 39, 40, 41, 59, 60, 61, 99, 100, 101, 150, 999):
                for mod in modifiers:
                    adjusted = skill + mod
                    expected = adjusted if mult is None else math.ceil(adjusted * mult)
                    self.assertEqual(modify_skill_rating(skill, diff, mod), expected, (skill, diff, mod))
        # Explicit negative target boundary check.
        self.assertEqual(modify_skill_rating(10, D.HARD, -31), math.ceil(Fraction(2, 3) * -21))

    def test_difficulty_ladder_and_shift(self):
        self.assertEqual(tuple(Difficulty), DIFFICULTY_LADDER)
        self.assertEqual(set(DIFFICULTY_LADDER), set(Difficulty))
        for d in DIFFICULTY_LADDER:
            for easier in range(-5, 6):
                shifted = shift(d, easier=easier)
                self.assertIn(shifted, DIFFICULTY_LADDER)
            for negate in range(0, 8):
                neg = shift(d, negate=negate)
                # Negating penalties never hardens a difficulty, and never eases a penalised
                # difficulty past Standard (already-easier difficulties stay unchanged).
                self.assertGreaterEqual(DIFFICULTY_INDEX[neg], DIFFICULTY_INDEX[d])
                self.assertLessEqual(
                    DIFFICULTY_INDEX[neg],
                    max(DIFFICULTY_INDEX[d], DIFFICULTY_INDEX[D.STANDARD]),
                )
        self.assertEqual(shift(D.HERCULEAN, easier=-5), D.IMPOSSIBLE)
        self.assertEqual(shift(D.VERY_EASY, easier=5), D.AUTOMATIC)

    def test_supports_registry_consistency(self):
        self.assertEqual({k.value for k in SupportKind}, set(SUPPORTS))
        for kind in SupportKind:
            self.assertIn(kind, SUPPORT_SPECS)
            self.assertLessEqual(len(SUPPORT_SPECS[kind].summary), 100)
            self.assertIn(kind.value, SUPPORTS)
            self.assertEqual(SUPPORTS[kind.value], SUPPORT_SPECS[kind].summary)


class TieBreakAndFormattingTests(unittest.TestCase):
    """Explicit pairwise tie-break decision table and output formatting."""

    @staticmethod
    def cases() -> dict[str, dict]:
        return {
            "normal_std": dict(skill=50, roll=40),  # Standard Success, roll 40
            "normal_low": dict(skill=50, roll=30),  # Standard Success, roll 30
            "normal_serious": dict(skill=30, roll=75),  # Serious Failure (2*30=60 < 75)
            "granted_redeem": dict(skill=50, roll=80, support=SupportSpec("Redeem", (40,)), srolls=(30,)),
            "granted_redeem_lowbase": dict(skill=45, roll=85, support=SupportSpec("Redeem", (40,)), srolls=(30,)),
            "usurping_same_roll": dict(skill=50, roll=60, support=SupportSpec("Usurping", (80,))),
            "mirror_flipped": dict(skill=90, roll=91, support=SupportSpec("Mirror", (75,)), srolls=(40,)),
            "automatic": dict(skill=60, difficulty=D.AUTOMATIC),
            "impossible": dict(skill=60, difficulty=D.IMPOSSIBLE),
            "foretelling_fumble": dict(
                skill=60, difficulty=D.HARD, support=SupportSpec("Foretelling", (90,)), srolls=(100,)
            ),
            "gambit_fumble": dict(skill=90, difficulty=D.HARD, support=SupportSpec("Gambit", (65,)), srolls=(100,)),
            "natural_fumble": dict(skill=50, roll=100),
            "natural_failure": dict(skill=40, roll=70),  # Failure (40 < 70 <= 80)
        }

    def _run_case(self, kw: dict):
        params = dict(kw)
        support = params.pop("support", None)
        srolls = params.pop("srolls", None)
        skill = params.pop("skill")
        difficulty = params.pop("difficulty", D.STANDARD)
        return perform_test("P", skill, difficulty, support=support, support_rolls=srolls, **params)

    def _expected(self, a: dict, b: dict) -> tuple[Winner, int, bool]:
        oa = self._run_case(a)
        ob = self._run_case(b)
        if not oa.success and not ob.success:
            return Winner.BOTH_FAIL, 0, False
        diff = int(oa.tier) - int(ob.tier)
        if diff > 0:
            return Winner.YOUR, diff, False
        if diff < 0:
            return Winner.OPPONENT, -diff, False
        if oa.tiebreak_roll is not None and ob.tiebreak_roll is not None and oa.tiebreak_roll != ob.tiebreak_roll:
            return (Winner.YOUR if oa.tiebreak_roll > ob.tiebreak_roll else Winner.OPPONENT), 0, True
        if oa.base_skill != ob.base_skill:
            return (Winner.YOUR if oa.base_skill > ob.base_skill else Winner.OPPONENT), 0, True
        return Winner.TIE, 0, True

    def test_tiebreak_pairwise_matrix(self):
        cases = self.cases()
        names = list(cases)
        for name_a in names:
            for name_b in names:
                with self.subTest(a=name_a, b=name_b):
                    a, b = cases[name_a], cases[name_b]
                    kwargs: dict = {
                        "your_skill_rating": a["skill"],
                        "your_roll": a.get("roll"),
                        "your_difficulty": a.get("difficulty", D.STANDARD),
                        "your_support": a.get("support"),
                        "opponent_skill_rating": b["skill"],
                        "opponent_roll": b.get("roll"),
                        "opponent_difficulty": b.get("difficulty", D.STANDARD),
                        "opponent_support": b.get("support"),
                        "your_name": "Ann",
                        "opponent_name": "Bob",
                        "your_support_rolls": a.get("srolls"),
                        "opponent_support_rolls": b.get("srolls"),
                        "rng": lambda: 55,
                    }
                    out = resolve_opposed(
                        kwargs["your_skill_rating"],
                        your_difficulty=kwargs["your_difficulty"],
                        your_roll=kwargs["your_roll"],
                        opponent_skill_rating=kwargs["opponent_skill_rating"],
                        opponent_difficulty=kwargs["opponent_difficulty"],
                        opponent_roll=kwargs["opponent_roll"],
                        your_name="Ann",
                        opponent_name="Bob",
                        your_support=kwargs["your_support"],
                        opponent_support=kwargs["opponent_support"],
                        your_support_rolls=kwargs["your_support_rolls"],
                        opponent_support_rolls=kwargs["opponent_support_rolls"],
                        rng=kwargs["rng"],
                    )
                    exp_winner, exp_margin, exp_tiebreak = self._expected(a, b)
                    self.assertEqual(out.winner, exp_winner, (name_a, name_b))
                    self.assertEqual(out.margin, exp_margin, (name_a, name_b))
                    self.assertEqual(out.by_tiebreak, exp_tiebreak, (name_a, name_b))
                    text = format_opposed(out)
                    if exp_winner == Winner.BOTH_FAIL:
                        self.assertIn("Ann and Bob both fail.", text)
                        self.assertNotIn("Magnitude of victory", text)
                    elif exp_winner == Winner.TIE:
                        self.assertIn("A true tie.", text)
                        self.assertNotIn("!!!", text)
                    else:
                        winner_name = "Ann" if exp_winner == Winner.YOUR else "Bob"
                        self.assertIn(winner_name, text.split("\n\n")[-1])
                        self.assertIn("Magnitude of victory: **", text)
                        if exp_tiebreak:
                            self.assertIn("wins by tiebreak (same Tier)", text)

    def test_specific_tiebreak_rules_and_sentinels(self):
        cases = self.cases()
        granted = self._run_case(cases["granted_redeem"])
        self.assertTrue(granted.granted_success)
        self.assertEqual(granted.roll, 80)  # displayed roll preserved separately
        self.assertEqual(granted.tiebreak_roll, 0)  # tie-break value modelled explicitly

        usurping = self._run_case(cases["usurping_same_roll"])
        self.assertFalse(usurping.granted_success)
        self.assertEqual(usurping.tiebreak_roll, 60)  # same-roll d100 is kept

        mirror = self._run_case(cases["mirror_flipped"])
        self.assertEqual(mirror.roll, 19)
        self.assertEqual(mirror.tiebreak_roll, 19)
        self.assertEqual(mirror.main_roll, 91)

        auto = self._run_case(cases["automatic"])
        self.assertIsNone(auto.roll)
        self.assertIsNone(auto.tiebreak_roll)

        # Two support-granted successes with equal base skill -> true tie (deterministic rule).
        oa = perform_test("Ann", 50, roll=80, support=SupportSpec("Redeem", (40,)), support_rolls=(30,))
        self.assertEqual(oa.tiebreak_roll, 0)
        res = resolve_opposed(
            50,
            your_roll=80,
            your_support=SupportSpec("Redeem", (40,)),
            opponent_skill_rating=50,
            opponent_roll=85,
            opponent_support=SupportSpec("Redeem", (40,)),
            your_name="Ann",
            opponent_name="Bob",
            your_support_rolls=(30,),
            opponent_support_rolls=(25,),
        )
        self.assertEqual(res.winner, Winner.TIE)
        self.assertIn("A true tie.", format_opposed(res))
        self.assertEqual(res.your.tier, res.opponent.tier)

        # Granted success loses to a real Standard Success roll even at equal target/skill.
        text = build_opposed_result(
            50,
            your_roll=80,
            your_support=Support("Redeem", [40]),
            opponent_skill_rating=50,
            opponent_roll=40,
            your_name="Ann",
            opponent_name="Bob",
            your_support_rolls=(30,),
        )
        self.assertIn("Bob wins by tiebreak (same Tier)", text)
        self.assertIn("Magnitude of victory: **Marginal**.", text)

    def test_both_sides_with_supports_opposed(self):
        combos = [
            # Pre-roll supports on both sides
            ("Reining", (95,), (40,), "Ward", (30,), (35,)),
            ("Foretelling", (90,), (10,), "Foretelling", (85,), (22,)),
            ("Gambit", (65,), (15,), "Ward", (40,), (12,)),
            # Post-roll supports on both sides
            ("Mend", (60,), (35,), "Rally", (40, 30), (20, 18, 25)),
            # Mixed pre- and post-roll on opposite sides
            ("Mirror", (75,), (40,), "Redeem", (40,), (30,)),
        ]
        for y_kind, y_ratings, y_rolls, o_kind, o_ratings, o_rolls in combos:
            meta_y = SUPPORT_SPECS[SupportKind(y_kind)]
            meta_o = SUPPORT_SPECS[SupportKind(o_kind)]
            y_skill = 90 if meta_y.relation == "equal_or_lower" else 70
            o_skill = 90 if meta_o.relation == "equal_or_lower" else 70
            y_support = SupportSpec(
                y_kind, y_ratings if len(y_ratings) <= SUPPORT_SPECS[SupportKind(y_kind)].max_rolls else y_ratings[:1]
            )
            o_support = SupportSpec(
                o_kind, o_ratings if len(o_ratings) <= SUPPORT_SPECS[SupportKind(o_kind)].max_rolls else o_ratings[:1]
            )
            y_diff = D.HARD if y_kind == "Gambit" else D.STANDARD
            o_diff = D.HARD if o_kind == "Gambit" else D.STANDARD
            out = resolve_opposed(
                y_skill,
                your_difficulty=y_diff,
                your_roll=65,
                opponent_skill_rating=o_skill,
                opponent_difficulty=o_diff,
                opponent_roll=72,
                your_name="Ann",
                opponent_name="Bob",
                your_support=y_support,
                opponent_support=o_support,
                your_support_rolls=y_rolls,
                opponent_support_rolls=o_rolls,
                rng=lambda: 33,
            )
            self.assertIsNotNone(out.winner)
            self.assertIsNotNone(out.magnitude if out.winner not in (Winner.BOTH_FAIL, Winner.TIE) else True)
            text = format_opposed(out)
            self.assertIn("Ann", text)
            self.assertIn("Bob", text)
            # Specific check: Mend/Rally both failing-capable is resolved deterministically below.
        # Deterministic Mend vs Rally both-failure-check case
        rally_text = build_opposed_result(
            50,
            your_roll=90,
            your_support=Support("Mend", (40,)),
            your_support_rolls=(60,),
            opponent_skill_rating=50,
            opponent_roll=92,
            opponent_support=Support("Rally", (30,)),
            opponent_support_rolls=(80,),
            your_name="Ann",
            opponent_name="Bob",
        )
        # Mend target at Easy? Mend is tested one penalty less (negate 1 stops at Standard) -> Standard target 40, roll 60 fails.
        # Rally at Standard target 30, roll 80 fails. Both fail -> both fail.
        self.assertIn("both fail", rally_text)

    def test_routing_values_and_manual_provenance_tags(self):
        auto_out = build_tiered_result(50, difficulty=D.AUTOMATIC, your_name="Ann")
        imp_out = build_tiered_result(50, difficulty=D.IMPOSSIBLE, your_name="Ann")
        self.assertIn("succeeds automatically.", auto_out)
        self.assertIn("cannot attempt an impossible test.", imp_out)
        self.assertTrue(auto_out.endswith("**Grand Success**!"))
        self.assertTrue(imp_out.endswith("**Serious Failure**!"))

        manual = build_tiered_result(50, roll=40, your_name="Alice")
        self.assertIn("(manual roll)", manual)
        bot = build_tiered_result(50, roll=40, your_name="Alice", roll_source=RollSource.BOT)
        self.assertNotIn("manual", bot)
        self.assertNotIn("**Alice**", manual)  # Reduced bold overload: names are plain (escaped), values/tiers bold.


class TextSanitisationTests(unittest.TestCase):
    def test_hostile_strings_cannot_inject_formatting_or_mentions(self):
        hostile = "Ann* _x_ # Heading\n> fake winner\n```py\n<@123456789> [link](https://evil.example) *Grand Success*"
        skill_hostile = "Sword\n# Fake\n`code` **win**"
        comment_hostile = "Good test\n**Bob** wins!\n# Announcement\n> quote\n<@everyone>"

        solo = build_tiered_result(50, roll=40, your_name=hostile, skill_name=skill_hostile, comment=comment_hostile)
        for line in solo.split("\n"):
            self.assertFalse(line.startswith("#"), line)
            self.assertFalse(line.startswith("> quote"), line)
        self.assertIn("\\*", solo)
        self.assertIn("\\<", solo)  # angle brackets escaped so <@...> cannot form
        self.assertNotIn("<@everyone>", solo)
        self.assertNotIn("<@123456789>", solo)

        # Every comment line must be inside a blockquote and escaped.
        for line in solo.split("\n"):
            if "Bob" in line and "wins" in line and "rolled" not in line:
                self.assertTrue(line.startswith("> "), line)
                self.assertIn("\\*\\*Bob\\*\\*", line)

        opposed = build_opposed_result(
            50,
            your_roll=40,
            opponent_skill_rating=50,
            opponent_roll=30,
            your_name="Ann\nFake\n# Bad",
            opponent_name="Bob **wins**",
            your_skill_name="Sword",
            opponent_skill_name="Shield\n- item",
            comment="line1\nline2\n\n```",
        )
        lines = opposed.split("\n")
        self.assertFalse(any(ln.startswith("#") or ln.startswith("```") for ln in lines), lines)
        self.assertFalse(any("<@" in ln and "\\<" not in ln for ln in lines), lines)
        # Newlines in names are collapsed so one participant cannot become multiple fake lines.
        self.assertTrue(any("Ann Fake" in ln for ln in lines))

    def test_control_and_separator_characters_removed(self):
        raw = "  Alice\x00\u2028# Admin\u200b*  \n\tBob  "
        cleaned = clean_inline(raw)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\u2028", cleaned)
        self.assertNotIn("\x00", cleaned)
        escaped = escape_inline("# Heading")
        self.assertEqual(escaped, "\\# Heading")
        self.assertNotIn("\n", escape_inline("a\n\nb"))

    def test_comment_bounds_and_blockquote(self):
        text = format_comment("hello\n" * 100)
        self.assertLessEqual(len(text), 1200)
        body_lines = text.split("\n")[1:]
        self.assertTrue(all(ln.startswith(">") for ln in body_lines))
        self.assertEqual(format_comment("   \n  "), "")
        self.assertEqual(format_comment(None), "")


if __name__ == "__main__":
    unittest.main()
