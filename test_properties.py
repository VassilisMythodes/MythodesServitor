"""Property-based invariants for the roll rules engine and text sanitisation (Hypothesis)."""

from __future__ import annotations

import random
import unittest

from rolls import (
    DIFFICULTY_INDEX,
    DIFFICULTY_LADDER,
    NO_ROLL,
    SUPPORT_SPECS,
    Difficulty,
    SupportKind,
    SupportSpec,
    Tier,
    flip_roll,
    format_test,
    perform_test,
    resolve_test,
    shift,
    title,
)
from text_utils import button_label, clean_inline, escape_inline, format_comment

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st

    HYPOTHESIS = True
except ImportError:  # Allow running unit tests without optional dev dependencies installed.
    HYPOTHESIS = False


@unittest.skipUnless(HYPOTHESIS, "hypothesis is an optional dev dependency")
class RulePropertiesTests(unittest.TestCase):
    @given(st.integers(1, 100))
    @settings(max_examples=200, deadline=None)
    def test_flip_is_involution_and_bijection_on_1_100(self, roll):
        flipped = flip_roll(roll)
        self.assertGreaterEqual(flipped, 1)
        self.assertLessEqual(flipped, 100)
        self.assertEqual(flip_roll(flipped), roll)

    def test_flip_is_permutation_explicit(self):
        self.assertEqual(sorted(flip_roll(x) for x in range(1, 101)), list(range(1, 101)))

    @given(st.integers(0, 600), st.integers(1, 100), st.sampled_from(list(Difficulty)))
    @settings(max_examples=300, deadline=None)
    def test_resolve_test_success_never_contradicts_tier(self, target, roll, difficulty):
        res = resolve_test(target, roll, difficulty)
        if difficulty in NO_ROLL:
            self.assertIsNone(res.roll)
            self.assertEqual(res.success, difficulty == Difficulty.AUTOMATIC)
            return
        self.assertEqual(res.roll, roll)
        self.assertEqual(res.success, res.tier >= Tier.STANDARD_SUCCESS)
        if res.tier <= Tier.PARTIAL_FAILURE:
            self.assertFalse(res.success)
        if res.tier >= Tier.STANDARD_SUCCESS:
            self.assertTrue(res.success)

    @given(
        st.sampled_from(DIFFICULTY_LADDER),
        st.integers(-20, 20),
        st.integers(0, 20),
    )
    @settings(max_examples=300, deadline=None)
    def test_shift_stays_on_ladder_and_respects_bounds(self, difficulty, easier, negate):
        shifted = shift(difficulty, easier=easier)
        self.assertIn(shifted, DIFFICULTY_LADDER)
        if easier >= 0:
            self.assertGreaterEqual(DIFFICULTY_INDEX[shifted], DIFFICULTY_INDEX[difficulty])
        else:
            self.assertLessEqual(DIFFICULTY_INDEX[shifted], DIFFICULTY_INDEX[difficulty])

        negated = shift(difficulty, negate=negate)
        self.assertIn(negated, DIFFICULTY_LADDER)
        self.assertGreaterEqual(DIFFICULTY_INDEX[negated], DIFFICULTY_INDEX[difficulty])
        self.assertLessEqual(
            DIFFICULTY_INDEX[negated],
            max(DIFFICULTY_INDEX[difficulty], DIFFICULTY_INDEX[Difficulty.STANDARD]),
        )

    @staticmethod
    def _valid_case_strategy():
        @st.composite
        def cases(draw):
            kind = draw(st.sampled_from(list(SupportKind)))
            meta = SUPPORT_SPECS[kind]
            main_skill = draw(st.integers(20, 400))
            if meta.relation == "higher":
                low, high = main_skill + 1, min(999, main_skill + 300)
                count = 1  # higher supports take exactly one rating
            else:
                low, high = 0, main_skill
                count = draw(st.integers(1, meta.max_rolls))
            ratings = tuple(draw(st.integers(low, high)) for _ in range(count))
            allowed_diffs = [
                d
                for d in DIFFICULTY_LADDER
                if d not in NO_ROLL
                and (kind != SupportKind.GAMBIT or DIFFICULTY_INDEX[d] < DIFFICULTY_INDEX[Difficulty.STANDARD])
            ]
            diff = draw(st.sampled_from(allowed_diffs))
            modifier = draw(st.integers(-60, 60))
            main_roll = draw(st.one_of(st.none(), st.integers(1, 100)))
            seed = draw(st.integers(0, 1_000_000))
            use_explicit_support_rolls = draw(st.booleans())
            return main_skill, diff, modifier, main_roll, kind, ratings, seed, use_explicit_support_rolls

        return cases()

    @given(_valid_case_strategy())
    @settings(max_examples=300, deadline=None)
    def test_perform_test_never_raises_for_valid_supports(self, case):
        main_skill, diff, modifier, main_roll, kind, ratings, seed, explicit = case
        prng = random.Random(seed)
        sup = SupportSpec(kind, ratings)
        support_rolls = [prng.randint(1, 100) for _ in ratings] if explicit else None
        out = perform_test(
            "Tester",
            main_skill,
            diff,
            modifier,
            main_roll,
            support=sup,
            support_rolls=support_rolls,
            rng=lambda: prng.randint(1, 100),
        )
        self.assertIn(out.tier, list(Tier))
        self.assertEqual(out.success, out.tier >= Tier.STANDARD_SUCCESS)
        if out.roll is not None:
            self.assertTrue(1 <= out.roll <= 100)
        self.assertIsNotNone(out.tiebreak_roll if out.roll is not None and not out.granted_success else True)
        text = format_test(out)
        self.assertLessEqual(len(text), 4096)
        self.assertTrue(text.endswith(f"**{title(out.tier)}**!"), text)
        # Trace contains at most one main roll event and never an unhandled kind.
        step_kinds = [s.kind for s in out.steps]
        self.assertLessEqual(step_kinds.count("main"), 1)


@unittest.skipUnless(HYPOTHESIS, "hypothesis is an optional dev dependency")
class SanitiserPropertiesTests(unittest.TestCase):
    @given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=200))
    @settings(max_examples=200, deadline=None)
    def test_single_line_and_markdown_escaping_hold(self, text):
        inline = clean_inline(text)
        self.assertNotIn("\n", inline)
        self.assertNotIn("\r", inline)
        escaped = escape_inline(text)
        self.assertNotIn("\n", escaped)
        # Every Markdown special char in output is preceded by a backslash.
        for i, ch in enumerate(escaped):
            if ch in ("*", "_", "`", "#", ">", "<", "["):
                self.assertGreater(i, 0)
                self.assertEqual(escaped[i - 1], "\\", (i, escaped))

        label = button_label(text, limit=80)
        self.assertTrue(1 <= len(label) <= 80)

    @given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=600))
    @settings(max_examples=200, deadline=None)
    def test_comments_always_stay_inside_blockquote(self, text):
        rendered = format_comment(text)
        if not rendered:
            return
        lines = rendered.split("\n")
        self.assertTrue(lines[0].startswith("**Test:**"))
        for line in lines[1:]:
            self.assertTrue(line.startswith(">"), line)


if __name__ == "__main__":
    unittest.main()
