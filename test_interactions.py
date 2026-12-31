"""Offline regression tests for slash commands, views, modals, errors, and sync CLI.

Imports `bot` directly with no `constants.py` patching and builds clients through `create_client()`.
"""

from __future__ import annotations

import asyncio
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord import app_commands

import bot
import roll_ui
import sync_commands
from rolls import Difficulty, RollSource, SupportSpec
from validation import parse_skill_rating


def not_found(code: int = 10062) -> discord.NotFound:
    return discord.NotFound(
        SimpleNamespace(status=404, reason="Not Found"),
        {"code": code, "message": "Unknown interaction" if code == 10062 else "Unknown message"},
    )


def http_error(status: int = 400, code: int = 50035) -> discord.HTTPException:
    return discord.HTTPException(
        SimpleNamespace(status=status, reason="Bad Request"),
        {"code": code, "message": "Invalid Form Body"},
    )


def forbidden() -> discord.Forbidden:
    return discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden"),
        {"code": 50013, "message": "Missing Permissions"},
    )


def make_interaction(
    *,
    user_id: int = 42,
    responded: bool = False,
    display_name: str = "Player",
    admin: bool = False,
    command_name: str = "tiered",
    guild_id: int | None = 777,
    channel_id: int = 888,
    message_id: int = 9001,
) -> SimpleNamespace:
    state = {"done": responded}
    perms = SimpleNamespace(administrator=admin, manage_guild=admin)

    async def _send_message(*args, **kwargs):
        if state["done"]:
            raise discord.InteractionResponded(SimpleNamespace(id=123, data={"name": command_name}))
        state["done"] = True

    async def _edit_message(*args, **kwargs):
        state["done"] = True

    async def _send_modal(*args, **kwargs):
        if state["done"]:
            raise discord.InteractionResponded(SimpleNamespace(id=123, data={"name": command_name}))
        state["done"] = True

    response = SimpleNamespace(
        is_done=Mock(side_effect=lambda: state["done"]),
        send_modal=AsyncMock(side_effect=_send_modal),
        send_message=AsyncMock(side_effect=_send_message),
        edit_message=AsyncMock(side_effect=_edit_message),
        defer=AsyncMock(),
    )
    bot_message = SimpleNamespace(id=message_id, edit=AsyncMock())
    channel = SimpleNamespace(id=channel_id, fetch_message=AsyncMock(return_value=bot_message))
    interaction = SimpleNamespace(
        id=123456,
        created_at=discord.utils.utcnow() - timedelta(seconds=4),
        command=None,
        type=discord.InteractionType.application_command,
        data={"name": command_name},
        client=SimpleNamespace(latency=0.125, user=None, started_at=None),
        user=SimpleNamespace(id=user_id, display_name=display_name, guild_permissions=perms),
        guild_id=guild_id,
        channel_id=channel_id,
        guild=SimpleNamespace(id=guild_id) if guild_id is not None else None,
        channel=channel,
        message=bot_message,
        response=response,
        followup=SimpleNamespace(send=AsyncMock()),
        original_response=AsyncMock(return_value=bot_message),
        edit_original_response=AsyncMock(),
        _bot_message=bot_message,
    )
    return interaction


def assert_no_mentions(case: unittest.TestCase, allowed) -> None:
    case.assertIsNotNone(allowed)
    case.assertFalse(any(allowed.to_dict().values()), allowed.to_dict())


def find_button(view: discord.ui.View, prefix: str) -> discord.ui.Button:
    for child in view.children:
        if isinstance(child, discord.ui.Button) and child.label.startswith(prefix):
            return child
    raise AssertionError(
        f"Button starting with {prefix!r} not found in {[c.label for c in view.children if hasattr(c, 'label')]}"
    )


class SlashCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        # Ensure all session-only test views do not leak between tests.
        await roll_ui.close_active_views_and_modals()

    async def test_create_client_factory_and_intents(self):
        c1 = bot.create_client()
        c2 = bot.create_client()
        self.assertIsInstance(c1, bot.ServitorClient)
        self.assertIsNot(c1, c2)
        self.assertIsNot(c1.tree, c2.tree)
        self.assertEqual(c1.intents.value, discord.Intents(guilds=True).value)
        self.assertIsNone(c1._connection.max_messages)
        assert_no_mentions(self, c1.allowed_mentions)
        self.assertEqual(
            {cmd.name for cmd in c1.tree.get_commands()}, {"ping", "tiered", "opposed", "help", "rules", "about"}
        )
        await c1.close()
        await c2.close()

    async def test_setup_hook_never_syncs_commands(self):
        client = bot.create_client()
        with patch.object(client.tree, "sync", new_callable=AsyncMock) as sync_mock:
            with self.assertNoLogs("servitor.bot", level="ERROR"):
                await client.setup_hook()
            sync_mock.assert_not_awaited()
        await client.close()

    async def test_command_payloads_clean_choices_ranges_and_order(self):
        client = bot.create_client()
        tree = client.tree
        ping_dict = bot.ping.to_dict(tree)
        self.assertEqual(ping_dict["description"], "Check bot connectivity and gateway latency")

        for command in (bot.tiered, bot.opposed):
            d = command.to_dict(tree)
            self.assertNotEqual(d["description"], "…")
            options = d["options"]
            self.assertEqual(options[-1]["name"], "comment", "comment must be the last slash option")
            for opt in options:
                self.assertNotEqual(opt["description"], "…", opt)
            roll_keys = {"roll", "your_roll", "opponent_roll"}
            difficulty_keys = {"difficulty", "your_difficulty", "opponent_difficulty"}
            for opt in options:
                if opt["name"] in roll_keys:
                    self.assertEqual(opt["type"], 4)  # integer
                    self.assertEqual((opt["min_value"], opt["max_value"]), (1, 100))
                    self.assertIn("1-100", opt["description"])
                if opt["name"] in difficulty_keys:
                    self.assertEqual(opt["type"], 3)  # string, never float
                    values = [c["value"] for c in opt["choices"]]
                    names = [c["name"] for c in opt["choices"]]
                    self.assertIn("very_easy", values)
                    self.assertIn("impossible", values)
                    self.assertIn("Very Easy", names)
                    self.assertIn("Hard", names)
                    self.assertNotIn("VERY_EASY", names)
                    self.assertTrue(all(isinstance(v, str) for v in values))
                    self.assertTrue(all("…" not in v for v in values))

        # Cooldowns attached to public roll commands and ping.
        self.assertGreaterEqual(len(bot.tiered.checks), 1)
        self.assertGreaterEqual(len(bot.opposed.checks), 1)
        self.assertGreaterEqual(len(bot.ping.checks), 1)
        await client.close()

    async def test_ping_latency_label(self):
        current = make_interaction()
        await bot.ping.callback(current)
        args, kwargs = current.response.send_message.await_args
        self.assertIn("Gateway latency: 125 ms", args[0])
        assert_no_mentions(self, kwargs["allowed_mentions"])

    async def test_guided_tiered_opens_modal_without_deferring(self):
        current = make_interaction()
        await bot.tiered.callback(current)
        current.response.send_modal.assert_awaited_once()
        modal = current.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, roll_ui.ParticipantModal)
        self.assertEqual(modal.setup.owner_id, current.user.id)
        self.assertEqual(modal.setup.state, "open")
        current.response.defer.assert_not_awaited()
        current.response.send_message.assert_not_awaited()

    async def test_slash_roll_validation_rejects_out_of_range_and_accepts_bounds(self):
        for cmd, kw_key in ((bot.tiered, "roll"), (bot.opposed, "your_roll")):
            for bad in (0, 101, -1, True, 1.5):
                with self.subTest(cmd=cmd.name, roll=bad):
                    current = make_interaction()
                    extra = {"your_skill_rating": 50} if cmd is bot.opposed else {"skill_rating": 50}
                    params = {kw_key: bad, **extra}
                    # Bind directly with defaults from signature for omitted options.
                    call_kw = {
                        "difficulty" if cmd is bot.tiered else "your_difficulty": Difficulty.STANDARD,
                        "modifier" if cmd is bot.tiered else "your_modifier": 0,
                        **params,
                    }
                    if cmd is bot.opposed:
                        call_kw.update(opponent_difficulty=Difficulty.STANDARD, opponent_modifier=0)
                    await cmd.callback(current, **call_kw)
                    # Must be an ephemeral refusal, not a published result.
                    sender = current.response.send_message
                    self.assertTrue(sender.await_count >= 1)
                    kwargs = sender.await_args.kwargs
                    self.assertTrue(kwargs.get("ephemeral"), kwargs)
                    if kwargs.get("embed") is not None:
                        # Only acceptable if it's a validation panel, never a posted result.
                        self.fail(f"Out-of-range roll {bad} posted an embed instead of rejecting")

        for good in (1, 100):
            current = make_interaction()
            await bot.tiered.callback(current, skill_rating=50, difficulty=Difficulty.STANDARD, modifier=0, roll=good)
            kwargs = current.response.send_message.await_args.kwargs
            self.assertIsNotNone(kwargs.get("embed"))
            self.assertIn("manual roll", kwargs["embed"].description)

        # Slash parameter defaults None never leak into domain (non-Optional defaults also tested).
        current = make_interaction()
        await bot.tiered.callback(current, skill_rating=50, difficulty=None, modifier=None)
        self.assertIsNotNone(current.response.send_message.await_args.kwargs["embed"])

    async def test_opposed_with_and_without_opponent_and_claim_option(self):
        opponent_user = SimpleNamespace(id=555, display_name="RivalPlayer")
        current = make_interaction()
        await bot.opposed.callback(
            current,
            your_skill_rating=60,
            your_difficulty=Difficulty.STANDARD,
            your_modifier=0,
            opponent_skill_rating=45,
            opponent_user=opponent_user,
        )
        kwargs = current.response.send_message.await_args.kwargs
        embed = kwargs["embed"]
        self.assertIn("RivalPlayer", embed.description)
        view = kwargs["view"]
        self.assertEqual(view.opponent.user_id, 555)
        # Pre-bound opponent needs no Claim button.
        self.assertFalse(any(getattr(c, "label", "") == "Claim opponent side" for c in view.children))

        # Solo guided from /opposed: opponent slot can be omitted then filled via "Add opponent".
        solo = make_interaction()
        await bot.opposed.callback(solo, your_skill_rating=60, your_difficulty=Difficulty.STANDARD, your_modifier=0)
        kwargs = solo.response.send_message.await_args.kwargs
        self.assertIsNotNone(kwargs["embed"])
        labels = [c.label for c in kwargs["view"].children if isinstance(c, discord.ui.Button)]
        self.assertIn("Add opponent", labels)

    async def test_manual_roll_provenance_marked_and_updated_on_buttons(self):
        current = make_interaction()
        await bot.tiered.callback(current, skill_rating=50, roll=71, difficulty=Difficulty.STANDARD, modifier=0)
        view = current.response.send_message.await_args.kwargs["view"]
        self.assertIsInstance(view, roll_ui.RollResultView)
        self.assertIn("manual roll", view.text())

        # Reroll is a bot-generated roll: manual tag is removed and change is recorded.
        reroll = find_button(view, "Player: Reroll")
        with _patch_d100(12):
            await reroll.callback(make_interaction(user_id=42))
        self.assertNotIn("manual roll", view.text().split("\n")[0] + view.text().split("\n")[1])
        self.assertIn("rerolled: **71** → **12**", view.text())

    async def test_help_rules_about_are_ephemeral_and_within_limits(self):
        for command in (bot.help_command, bot.rules, bot.about):
            current = make_interaction(command_name=command.name)
            await command.callback(current)
            kwargs = current.response.send_message.await_args.kwargs
            self.assertTrue(kwargs.get("ephemeral"), command.name)
            embed: discord.Embed = kwargs["embed"]
            self.assertLessEqual(len(embed.description or ""), 4096)
            self.assertLessEqual(len(embed.footer.text or ""), 2048)
            for field in embed.fields:
                self.assertLessEqual(len(field.name or ""), 256)
                self.assertLessEqual(len(field.value or ""), 1024, field.name)
            all_text = (embed.description or "") + " ".join(f.value or "" for f in embed.fields)
            self.assertNotIn("0.6666666666666666", all_text)
            if command is bot.rules:
                self.assertIn("2/3", all_text)
                for kind in ("Honing", "Gambit", "Rally", "Mirror", "Redeem"):
                    self.assertIn(kind, all_text)
            if command is bot.help_command:
                self.assertIn("supporting skills", all_text.lower())
                self.assertIn("Reroll", all_text)
                self.assertIn("Open in guided setup", all_text)
            if command is bot.about:
                self.assertIn(bot.SUPPORT_EMAIL, all_text)
                self.assertIn(bot.BOT_VERSION, (embed.description or "") + all_text)

    async def test_difficulty_choice_transforms_string_to_enum(self):
        # Simulate Discord's option transformer on the Command object.
        current = make_interaction()
        ns = SimpleNamespace(difficulty="very_easy")
        transformed = await bot.tiered._transform_arguments(current, ns)
        self.assertIs(transformed["difficulty"], Difficulty.VERY_EASY)


def _patch_d100(value: int):
    # Patch roll_d100 inside rolls and rebind where imported lazily (functions import inside methods use module attr).
    import rolls

    return patch.object(rolls, "roll_d100", return_value=value)


class CommandErrorHandlingTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_interaction_10062_never_retried_or_replied(self):
        current = make_interaction(command_name="tiered")
        wrapped = app_commands.CommandInvokeError(bot.tiered, not_found(10062))
        with self.assertLogs("servitor.ui", level="WARNING") as captured:
            await bot.on_app_command_error(current, wrapped)
            await bot.on_app_command_error(current, not_found(10062))
        self.assertTrue(any("10062" in line for line in captured.output))
        current.response.send_message.assert_not_awaited()
        current.followup.send.assert_not_awaited()

    async def test_non_expiry_command_errors_reply_ephemerally_without_raising_second_error(self):
        cooldown = app_commands.CommandOnCooldown(app_commands.Cooldown(1, 5.0), 2.5)
        missing_member = app_commands.MissingPermissions(["send_messages"])
        missing_bot = app_commands.BotMissingPermissions(["embed_links"])
        check_fail = app_commands.CheckFailure("not allowed")
        errors = [
            cooldown,
            missing_member,
            missing_bot,
            check_fail,
            forbidden(),
            http_error(),
            not_found(10008),
            app_commands.CommandInvokeError(bot.tiered, forbidden()),
            app_commands.CommandInvokeError(bot.tiered, not_found(10008)),
            app_commands.CommandInvokeError(bot.tiered, http_error(500, 0)),
            RuntimeError("unexpected boom"),
        ]
        for err in errors:
            for responded in (False, True):
                with self.subTest(error=type(err).__name__, responded=responded):
                    current = make_interaction(responded=responded, command_name="opposed")
                    # Attach sensitive comment-like data to ensure it is never logged verbatim.
                    current.data = {"name": "opposed", "options": [{"name": "comment", "value": "SECRET_COMMENT"}]}
                    sender = current.followup.send if responded else current.response.send_message
                    with self.assertLogs(level="DEBUG") as logs:
                        await bot.on_app_command_error(current, err)
                    sender.assert_awaited_once()
                    self.assertTrue(sender.await_args.kwargs.get("ephemeral"))
                    self.assertFalse(any("SECRET_COMMENT" in line for line in logs.output))
                    msg = sender.await_args.args[0]
                    if isinstance(err, app_commands.CommandOnCooldown):
                        self.assertIn("seconds", msg)
                    elif isinstance(err, app_commands.CheckFailure) and not isinstance(
                        err, (app_commands.MissingPermissions, app_commands.BotMissingPermissions)
                    ):
                        self.assertIn("not allowed", msg)

    async def test_error_notification_http_failures_are_swallowed(self):
        for exc in (not_found(10062), not_found(10008), http_error(403, 50001)):
            for responded in (False, True):
                current = make_interaction(responded=responded)
                sender = current.followup.send if responded else current.response.send_message
                sender.side_effect = exc
                # Must not raise a second error.
                with self.assertLogs(level="INFO"):
                    await bot.on_app_command_error(current, RuntimeError("original failure"))

    async def test_command_tree_on_error_bound_to_client(self):
        client = bot.create_client()
        current = make_interaction(command_name="help")
        with patch("bot.on_app_command_error", new_callable=AsyncMock) as handler:
            err = app_commands.CheckFailure("nope")
            await client.tree.on_error(current, err)
            handler.assert_awaited_once_with(current, err)
        await client.close()

    async def test_both_result_and_setup_views_share_error_reporter(self):
        for view in (
            roll_ui.RollSetupView(42, roll_ui.Participant("P")),
            roll_ui.RollResultView(roll_ui.Participant("P", 50)),
        ):
            current = make_interaction()
            with self.assertLogs("servitor.ui", level="WARNING"):
                await view.on_error(current, not_found(10062), None)
            current.response.send_message.assert_not_awaited()
            current.followup.send.assert_not_awaited()

            for responded in (False, True):
                c2 = make_interaction(responded=responded)
                with self.assertLogs("servitor.ui", level="ERROR"):
                    await view.on_error(c2, ValueError("bad"), None)
                sender = c2.followup.send if responded else c2.response.send_message
                sender.assert_awaited_once()
                self.assertTrue(sender.await_args.kwargs["ephemeral"])

            # 10008 during error notification does not propagate.
            c3 = make_interaction(responded=True)
            c3.followup.send.side_effect = not_found(10008)
            with self.assertLogs(level="INFO"):
                await view.on_error(c3, ValueError("bad"), None)

    async def test_log_expired_interaction_classification(self):
        current = make_interaction()
        with (
            patch("roll_ui.discord.utils.utcnow", return_value=current.created_at + timedelta(seconds=4)),
            self.assertLogs("servitor.ui", level="WARNING") as captured,
        ):
            self.assertTrue(roll_ui.log_expired_interaction(current, not_found()))
        self.assertIn("4.00s", captured.output[0])
        self.assertIn("125ms", captured.output[0])
        for error in (not_found(10008), ValueError("x"), http_error(400, 10062)):
            with self.subTest(error=type(error).__name__), self.assertNoLogs("servitor.ui"):
                self.assertFalse(roll_ui.log_expired_interaction(current, error))


class ResultViewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await roll_ui.close_active_views_and_modals()

    async def test_rejects_missing_or_invalid_construction(self):
        with self.assertRaises(ValueError):
            roll_ui.RollResultView(roll_ui.Participant("Ann"))
        with self.assertRaises(ValueError):
            roll_ui.RollResultView(roll_ui.Participant("Ann", 50), roll_ui.Participant("Bob"))
        with self.assertRaises(ValueError):
            roll_ui.RollResultView(roll_ui.Participant("Ann", 50, roll=0))
        with self.assertRaises(ValueError):
            roll_ui.RollResultView(roll_ui.Participant("Ann", 50, support=SupportSpec("Honing", (10,))))
        # Valid spec never has Optional skill_rating at runtime.
        v = roll_ui.RollResultView(roll_ui.Participant("Ann", 50, roll=20), rng=lambda: 33)
        self.assertEqual(v.your.skill_rating, 50)
        self.assertIsInstance(v.your.roll, int)

    async def test_actor_bound_buttons_and_claim_flow(self):
        view = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 50, roll=71),
            roll_ui.Participant("Bob", 40, roll=20),
            owner_id=42,
            rng=lambda: 5,
        )
        self.assertEqual(view.your.user_id, 42)
        self.assertIsNone(view.opponent.user_id)

        # Stranger (user 99) cannot use bound Ann's row and nothing mutates.
        stranger = make_interaction(user_id=99)
        await find_button(view, "Ann: Reroll").callback(stranger)
        self.assertEqual(view.your.roll, 71)
        self.assertEqual(view.changes, [])
        self.assertTrue(stranger.response.send_message.await_args.kwargs["ephemeral"])

        # Unclaimed Bob's row is open to anyone (e.g. user 99) and records who clicked.
        await find_button(view, "Bob: Flip").callback(make_interaction(user_id=99))
        self.assertEqual(view.opponent.roll, 2)  # 20 -> flip -> 02
        self.assertTrue(any("<@99>" in line for line in view.changes))
        # Row 0 buttons are untouched and still usable by Ann (user 42).
        ann_labels = [c.label for c in view.children if isinstance(c, discord.ui.Button) and c.row == 0]
        self.assertEqual(len(ann_labels), 3)

        # Claim flow on a fresh view: user 99 claims opponent; afterwards only 99 (or admin) may use it.
        v2 = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 50, roll=71),
            roll_ui.Participant("Bob", 40, roll=20),
            owner_id=42,
            rng=lambda: 5,
        )
        await find_button(v2, "Claim opponent side").callback(make_interaction(user_id=99))
        self.assertEqual(v2.opponent.user_id, 99)
        self.assertFalse(any(getattr(c, "label", "") == "Claim opponent side" for c in v2.children))

        intruder = make_interaction(user_id=100)
        await find_button(v2, "Bob: Reroll").callback(intruder)
        self.assertEqual(v2.opponent.roll, 20)
        intruder.response.send_message.assert_awaited_once()

        await find_button(v2, "Bob: Reroll").callback(make_interaction(user_id=99))
        self.assertNotEqual(v2.opponent.roll, 20)  # user 99 succeeded (rng or SystemRandom != 20 practically)

        # Admin override works even when a row is bound to someone else.
        v3 = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 50, roll=71),
            roll_ui.Participant("Bob", 40, roll=20),
            owner_id=42,
            rng=lambda: 5,
        )
        admin_i = make_interaction(user_id=777, admin=True)
        await find_button(v3, "Ann: Flip").callback(admin_i)
        self.assertEqual(v3.your.roll, 17)

    async def test_refusal_rate_limit_with_single_spy(self):
        view = roll_ui.RollResultView(roll_ui.Participant("Ann", 50, roll=71), owner_id=42, rng=lambda: 5)
        spy = make_interaction(user_id=99)
        # Keep response un-done between clicks to simulate repeated API clicks reaching callback.
        spy.response.is_done = Mock(return_value=False)
        spy.response.send_message = AsyncMock()
        for _ in range(6):
            await find_button(view, "Ann: Reroll").callback(spy)
        self.assertEqual(spy.response.send_message.await_count, 1, "Refusals must be rate-limited per user")

    async def test_duplicate_names_disambiguated_and_hostile_button_labels_safe(self):
        view = roll_ui.RollResultView(
            roll_ui.Participant("Ann\n", 50, roll=71),
            roll_ui.Participant("Ann", 40, roll=20),
            owner_id=1,
            rng=lambda: 5,
        )
        labels = [c.label for c in view.children if isinstance(c, discord.ui.Button)]
        self.assertIn("Ann (you): Reroll", labels)
        self.assertIn("Ann (2): Reroll", labels)
        self.assertTrue(all("\n" not in lbl and 1 <= len(lbl) <= 80 for lbl in labels if lbl is not None))

        # Extremely long names produce labels <= 80 characters.
        long_view = roll_ui.RollResultView(
            roll_ui.Participant("X" * 100, 50, roll=71),
            roll_ui.Participant("Y" * 100, 40, roll=20),
            owner_id=1,
        )
        for b in long_view.children:
            if isinstance(b, discord.ui.Button):
                self.assertLessEqual(len(b.label), 80)
        for row in long_view.to_components():
            self.assertLessEqual(len(row["components"]), 5)

    async def test_automatic_impossible_force_opponent_still_works(self):
        no_die = roll_ui.Participant("Ann", 50, Difficulty.AUTOMATIC)
        v_solo = roll_ui.RollResultView(no_die, owner_id=1)
        self.assertFalse(any(getattr(c, "row", None) == 0 for c in v_solo.children))

        bob = roll_ui.Participant("Bob", 50, Difficulty.STANDARD, roll=44)
        v_pair = roll_ui.RollResultView(no_die, bob, owner_id=1, rng=lambda: 12)
        labels = [c.label for c in v_pair.children if isinstance(c, discord.ui.Button)]
        self.assertNotIn("Ann: Reroll", labels)
        self.assertNotIn("Ann: Flip", labels)
        self.assertIn("Ann: Force Bob to reroll", labels)
        await find_button(v_pair, "Ann: Force Bob to reroll").callback(make_interaction(user_id=1))
        self.assertEqual(v_pair.opponent.roll, 12)

    async def test_double_click_guard_and_rollback_preserved(self):
        view = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 50, roll=71), roll_ui.Participant("Bob", 40, roll=20), owner_id=42
        )
        ann_flip = find_button(view, "Ann: Flip")
        rejected = make_interaction()
        rejected.response.edit_message.side_effect = http_error(500, 0)
        with self.assertRaises(discord.HTTPException):
            await ann_flip.callback(rejected)
        self.assertEqual((view.your.roll, len(view._row_buttons.get(0, [])), view.changes), (71, 3, []))

        await ann_flip.callback(make_interaction(user_id=42))
        stale = make_interaction(user_id=42)
        stale.response.is_done = Mock(return_value=False)
        stale.response.send_message = AsyncMock()
        await ann_flip.callback(stale)
        stale.response.send_message.assert_awaited_once()
        self.assertEqual(view.your.roll, 17)
        # Bob's row still has all three buttons and works independently.
        bob_labels = [c.label for c in view.children if isinstance(c, discord.ui.Button) and c.row == 1]
        self.assertEqual(len(bob_labels), 3)

        current = make_interaction(user_id=42)
        with _patch_d100(5):
            await find_button(view, "Bob: Force Ann to reroll").callback(current)
        # Bob's Force targets Ann; note Bob's row had not been used so Bob can force Ann even after Ann rerolled.
        self.assertEqual(view.your.roll, 5)
        # All one-time action rows are consumed; utility buttons remain until timeout.
        self.assertEqual(view._row_buttons, {})
        self.assertTrue(all(getattr(c, "row", None) == 2 for c in view.children))

    async def test_support_dice_stay_fixed_on_reroll(self):
        result = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 90, roll=97, support=SupportSpec("Mend", [60])), owner_id=1
        )
        self.assertIn("*Mend*: rolled", result.text())
        support_cache = result._support_dice["your"].cache.copy()
        with _patch_d100(50):
            await find_button(result, "Ann: Reroll").callback(make_interaction(user_id=1))
        self.assertIn("*Mend*: not used", result.text())
        self.assertEqual(result._support_dice["your"].cache, support_cache)

    async def test_new_roll_open_in_setup_and_add_opponent(self):
        view = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 60, roll=20, skill_name="Stealth"), owner_id=42, rng=lambda: 15
        )
        first_text = view.text()

        # Unauthorized user cannot spam repeat rolls.
        unauth = make_interaction(user_id=999)
        await find_button(view, "New roll").callback(unauth)
        self.assertEqual(view.text(), first_text)

        # Bound user triggers a brand-new independent public result with fresh dice.
        poster = make_interaction(user_id=42)
        with _patch_d100(88):
            await find_button(view, "New roll").callback(poster)
        new_embed = poster.response.send_message.await_args.kwargs["embed"]
        self.assertIn("88", new_embed.description)
        new_view = poster.response.send_message.await_args.kwargs["view"]
        self.assertIsInstance(new_view, roll_ui.RollResultView)
        self.assertIsNot(new_view, view)
        self.assertEqual(new_view.your.roll, 88)
        # Original view unchanged.
        self.assertEqual(view.your.roll, 20)

        # Repeat click within cooldown is refused.
        repeat = make_interaction(user_id=42)
        await find_button(view, "New roll").callback(repeat)
        self.assertIsNone(repeat.response.send_message.await_args.kwargs.get("embed"))

        # Open in guided setup: sends an ephemeral prefilled setup owned by the clicker.
        clicker = make_interaction(user_id=314)
        await find_button(view, "Open in guided setup").callback(clicker)
        kwargs = clicker.response.send_message.await_args.kwargs
        self.assertTrue(kwargs.get("ephemeral"))
        setup = kwargs["view"]
        self.assertIsInstance(setup, roll_ui.RollSetupView)
        self.assertEqual(setup.owner_id, 314)
        self.assertEqual(setup.your.skill_rating, 60)
        self.assertEqual(setup.your.skill_name, "Stealth")
        # Original result remains active.
        self.assertFalse(view.is_finished())
        setup.close_open_modals(immediate=True)
        setup.stop()

        # Add opponent from solo result opens an opposed setup prefilled with existing stats.
        adder = make_interaction(user_id=515)
        await find_button(view, "Add opponent").callback(adder)
        kwargs2 = adder.response.send_message.await_args.kwargs
        self.assertTrue(kwargs2.get("ephemeral"))
        opposed_setup = kwargs2["view"]
        self.assertIsInstance(opposed_setup, roll_ui.RollSetupView)
        self.assertIsNotNone(opposed_setup.opponent)
        self.assertEqual(opposed_setup.your.skill_rating, 60)
        self.assertEqual(opposed_setup.owner_id, 515)
        opposed_setup.close_open_modals(immediate=True)
        opposed_setup.stop()

    async def test_embed_payload_consistent_and_transitions_clean(self):
        # message_kwargs always uses embeds (never switches to plain content), capping at 4096.
        for length in (500, 2000, 2001, 4100, 5000):
            if length > 4096:
                with self.assertLogs("servitor.ui", level="WARNING"):
                    kw = roll_ui.message_kwargs("x" * length)
            else:
                kw = roll_ui.message_kwargs("x" * length)
            self.assertIsNone(kw["content"])
            self.assertIsNotNone(kw["embed"])
            self.assertLessEqual(len(kw["embed"].description), 4096)
            assert_no_mentions(self, kw["allowed_mentions"])

        # Simulate edits crossing length boundaries in both directions on a live view.
        v = roll_ui.RollResultView(roll_ui.Participant("Ann", 50, roll=40), owner_id=42)
        for length in (2000, 2001, 1500, 4500, 500):
            with patch.object(v, "_colour_and_text", return_value=(discord.Colour.blurple(), "x" * length)):
                buttons = [b for b in v.children if isinstance(b, discord.ui.Button) and b.row == 0]
                if not buttons:
                    b = _make_simple_action(v)
                    v.add_item(b)
                    buttons = [b]
                v._row_buttons[0] = buttons
                cur = make_interaction(user_id=42)
                if length > 4096:
                    with self.assertLogs("servitor.ui", level="WARNING"):
                        await v.change(cur, row=0, actor_side="your", target_side="your", flipped=True)
                else:
                    await v.change(cur, row=0, actor_side="your", target_side="your", flipped=True)
                kw = cur.response.edit_message.await_args.kwargs
                self.assertIsNone(kw["content"])
                self.assertIsNotNone(kw["embed"])
                self.assertLessEqual(len(kw["embed"].description), 4096)

    async def test_timeout_removes_buttons_and_uses_bot_token_edit(self):
        view = roll_ui.RollResultView(roll_ui.Participant("Ann", 50, roll=40), owner_id=42)
        current = make_interaction()
        await view.send(current)
        self.assertTrue(view.children)
        await view.on_timeout()
        self.assertEqual(view.children, [])
        self.assertTrue(view.is_finished())
        view.interaction.channel.fetch_message.assert_awaited_with(view.message_id)
        view.interaction._bot_message.edit.assert_awaited()
        edit_kw = view.interaction._bot_message.edit.await_args.kwargs
        self.assertIsNone(edit_kw["view"])
        self.assertIsNotNone(edit_kw["embed"])
        self.assertIn("closed", edit_kw["embed"].footer.text.lower())


def _make_simple_action(view: discord.ui.View) -> discord.ui.Button:
    from roll_ui import _make_button

    return _make_button("Ann: Flip", discord.ButtonStyle.secondary, 0, lambda i: None)


class SetupViewAndModalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await roll_ui.close_active_views_and_modals()

    async def test_non_owner_blocked_on_every_setup_button_and_modal(self):
        view = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 70), roll_ui.Participant("Bob", 50), comment="orig")
        modal_classes = [
            lambda: roll_ui.ParticipantModal(view, opponent=False),
            lambda: roll_ui.ParticipantModal(view, opponent=True),
            lambda: roll_ui.AdvancedModal(view),
            lambda: roll_ui.SupportModal(view, opponent=False),
            lambda: roll_ui.SupportModal(view, opponent=True),
        ]

        for item in list(view.children):
            if isinstance(item, discord.ui.Button):
                intruder = make_interaction(user_id=99)
                intruder.response.is_done = Mock(return_value=False)
                before = (
                    view.your.name,
                    view.your.skill_rating,
                    view.opponent.name,
                    view.comment,
                    dict(view.drafts),
                    view.state,
                )
                await item.callback(intruder)
                after = (
                    view.your.name,
                    view.your.skill_rating,
                    view.opponent.name,
                    view.comment,
                    dict(view.drafts),
                    view.state,
                )
                self.assertEqual(before, after, f"Non-owner mutated state via {item.label}")
                intruder.response.send_message.assert_awaited_once()
                self.assertTrue(intruder.response.send_message.await_args.kwargs.get("ephemeral"))
                intruder.response.send_modal.assert_not_awaited()

        for make_modal in modal_classes:
            modal = make_modal()
            intruder = make_interaction(user_id=99)
            self.assertFalse(await modal.interaction_check(intruder))
            # Modal stops itself on rejection so it cannot linger in ViewStore.
            self.assertTrue(modal.is_finished())
            # Even a direct on_submit call by non-owner mutates nothing.
            before = dict(view.drafts)
            intruder2 = make_interaction(user_id=99)
            await modal.on_submit(intruder2)
            self.assertEqual(view.drafts, before)

        view.close_open_modals(immediate=True)
        view.stop()

    async def test_owner_allowed_and_support_checked_at_roll(self):
        view = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 70), roll_ui.Participant("Bob", 50))
        self.assertTrue(await view.interaction_check(make_interaction(user_id=42)))

        view.opponent.support = SupportSpec("Rally", (40, 30), ("Climb", "Swim"))
        current = make_interaction()
        modal = roll_ui.SupportModal(view, opponent=True)
        view.drafts.pop("opponent_support", None)  # clean draft if pre-set
        await modal.on_submit(current)  # default ratings from support
        self.assertEqual(view.opponent.support.ratings, (40, 30))

        view.your.support = SupportSpec("Honing", (60,))  # invalid: Honing needs higher rating than 70
        roll_i = make_interaction(user_id=42)
        await view.submit_roll(roll_i)
        self.assertIn("Honing needs", roll_i.response.edit_message.await_args.kwargs["content"])
        self.assertEqual(view.state, "open")
        view.close_open_modals(immediate=True)
        view.stop()

    async def test_cancel_sets_state_and_cleans_buttons_and_open_modals(self):
        view = roll_ui.RollSetupView(42, roll_ui.Participant("Ann"))
        await view.show_panel(make_interaction())
        # Track a modal on setup (simulate an open modal tracked by the view).
        modal = roll_ui.ParticipantModal(view)
        current = make_interaction(user_id=42)
        await find_button(view, "Cancel").callback(current)
        self.assertTrue(view.finished)
        self.assertEqual(view.state, "cancelled")
        self.assertTrue(view.is_finished())
        kw = current.response.edit_message.await_args.kwargs
        self.assertIsNone(kw["embed"])
        self.assertIsNone(kw["view"])
        self.assertEqual(kw["content"], "Test cancelled.")
        # Late modal rejection path stops modal and gives friendly ephemeral feedback.
        late = make_interaction(user_id=42)
        allowed = await modal.interaction_check(late)
        self.assertFalse(allowed)
        self.assertTrue(modal.is_finished())
        late.response.send_message.assert_awaited_once()
        self.assertIn("cancelled", late.response.send_message.await_args.args[0].lower())

    async def test_timeout_sets_expired_state_clears_panel_and_handles_http_errors(self):
        view = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 50))
        setup_msg = SimpleNamespace(id=5555, edit=AsyncMock())
        view.message = setup_msg
        view.message_id = 5555
        current = make_interaction()
        view.channel = current.channel
        current.channel.fetch_message.return_value = setup_msg
        view.interaction = current

        await view.on_timeout()
        self.assertEqual(view.state, "expired")
        self.assertTrue(view.finished)
        setup_msg.edit.assert_awaited_once()
        self.assertIsNone(setup_msg.edit.await_args.kwargs["view"])
        self.assertIn("expired", setup_msg.edit.await_args.kwargs["content"].lower())

        # HTTP failure on cleanup is logged and swallowed (never raises).
        view2 = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 50))
        view2.message = SimpleNamespace(id=7777, edit=AsyncMock(side_effect=http_error(403, 50001)))
        view2.message_id = 7777
        # No channel.fetch_message -> exercises fallback edit path and logging.
        with self.assertLogs("servitor.ui", level="INFO"):
            await view2.on_timeout()

        # Fallback bot-token fetch permission error falls back to message edit.
        view3 = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 50))
        msg3 = SimpleNamespace(id=8888, edit=AsyncMock())
        view3.message = msg3
        view3.message_id = 8888
        ch3 = make_interaction().channel
        ch3.fetch_message.side_effect = forbidden()
        view3.channel = ch3
        with self.assertNoLogs("servitor.ui", level="WARNING"):
            await view3.on_timeout()
        msg3.edit.assert_awaited_once()

    async def test_double_click_roll_publishes_exactly_once(self):
        view = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 60))
        entered_send = asyncio.Event()
        release_send = asyncio.Event()
        send_calls = []

        async def slow_send(self_rv, interaction):
            send_calls.append(interaction)
            entered_send.set()
            await release_send.wait()

        with patch.object(roll_ui.RollResultView, "send", new=slow_send):
            i1 = make_interaction(user_id=42)
            i2 = make_interaction(user_id=42)
            task1 = asyncio.create_task(view.submit_roll(i1))
            await asyncio.wait_for(entered_send.wait(), timeout=2)
            # Overlapping second click arrives while first is awaiting Discord.
            await view.submit_roll(i2)
            self.assertEqual(len(send_calls), 1)
            i2.response.send_message.assert_awaited_once()
            self.assertIn("Posting your roll", i2.response.send_message.await_args.args[0])
            self.assertTrue(i2.response.send_message.await_args.kwargs.get("ephemeral"))

            release_send.set()
            await task1
        self.assertEqual(view.state, "finished")
        self.assertTrue(view.is_finished())
        # Subsequent roll click after finish is refused cleanly and never re-posts.
        i3 = make_interaction(user_id=42)
        await view.submit_roll(i3)
        self.assertEqual(len(send_calls), 1)

        # If posting fails, state rolls back to open so user can retry.
        v2 = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 60))
        with (
            patch.object(roll_ui.RollResultView, "send", new_callable=AsyncMock, side_effect=http_error(500, 0)),
            self.assertRaises(discord.HTTPException),
        ):
            await v2.submit_roll(make_interaction(user_id=42))
        self.assertEqual(v2.state, "open")
        self.assertFalse(v2.finished)
        v2.close_open_modals(immediate=True)
        v2.stop()

    async def test_modal_draft_roundtrip_participant_and_advanced(self):
        view = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 65))

        # Invalid ParticipantModal saves draft and pre-fills a fresh modal.
        m1 = roll_ui.ParticipantModal(view)
        _set_input(m1.skill_input, "abc")
        _set_input(m1.modifier_input, "badmod")
        _set_input(m1.name_input, "Drafty")
        await m1.on_submit(make_interaction(user_id=42))
        self.assertIn("your", view.drafts)
        self.assertTrue(m1.is_finished(), "Submitted modal must stop itself")

        m2 = roll_ui.ParticipantModal(view)
        self.assertEqual(m2.skill_input.default, "abc")
        self.assertEqual(m2.modifier_input.default, "badmod")
        self.assertEqual(m2.name_input.default, "Drafty")

        # Fix valid values -> drafts cleared and participant updated.
        _set_input(m2.skill_input, "72")
        _set_input(m2.modifier_input, "-5")
        _set_input(m2.name_input, "Fixed Name")
        await m2.on_submit(make_interaction(user_id=42))
        self.assertNotIn("your", view.drafts)
        self.assertEqual(view.your.skill_rating, 72)
        self.assertEqual(view.your.modifier, -5)
        self.assertEqual(view.your.name, "Fixed Name")
        view.stop()

        # Invalid AdvancedModal (roll=0 and roll=101) -> draft round trip -> valid clears draft.
        v2 = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 60), roll_ui.Participant("Bob", 50))
        a1 = roll_ui.AdvancedModal(v2)
        _set_input(a1.your_roll_input, "0")
        _set_input(a1.opponent_roll_input, "101")
        _set_input(a1.comment_input, "Trying something risky")
        await a1.on_submit(make_interaction(user_id=42))
        self.assertIn("advanced", v2.drafts)
        self.assertTrue(a1.is_finished())

        a2 = roll_ui.AdvancedModal(v2)
        self.assertEqual(a2.your_roll_input.default, "0")
        self.assertEqual(a2.opponent_roll_input.default, "101")
        self.assertEqual(a2.comment_input.default, "Trying something risky")
        _set_input(a2.your_roll_input, "100")
        _set_input(a2.opponent_roll_input, "1")
        await a2.on_submit(make_interaction(user_id=42))
        self.assertNotIn("advanced", v2.drafts)
        self.assertEqual((v2.your.roll, v2.opponent.roll), (100, 1))
        self.assertEqual(v2.your.roll_source, RollSource.MANUAL)
        v2.close_open_modals(immediate=True)
        v2.stop()

    async def test_modal_limits_select_options_and_skill_parser_messages(self):
        view = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 60), roll_ui.Participant("Bob"))
        for modal in (
            roll_ui.ParticipantModal(view, opponent=False),
            roll_ui.ParticipantModal(view, opponent=True),
            roll_ui.AdvancedModal(view),
            roll_ui.SupportModal(view, opponent=False),
            roll_ui.SupportModal(view, opponent=True),
        ):
            payload = modal.to_dict()
            rows = payload["components"]
            self.assertLessEqual(len(rows), 5, type(modal).__name__)
            for row in rows:
                self.assertEqual(row["type"], 18)  # Label container
                self.assertLessEqual(len(row["label"]), 45)
                comp = row.get("component", {})
                if comp.get("type") == 3:  # Select
                    self.assertLessEqual(len(comp.get("options", [])), 25)
                    for opt in comp.get("options", []):
                        self.assertLessEqual(len(opt.get("description", "")), 100)
            modal.stop()
        view.close_open_modals(immediate=True)
        view.stop()

        with self.assertRaises(ValueError) as ctx:
            parse_skill_rating("-10", "Skill rating")
        self.assertIn("non-negative whole number", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx2:
            parse_skill_rating("sixty", "Skill rating")
        self.assertIn("non-negative whole number", str(ctx2.exception))


def _set_input(text_input: discord.ui.TextInput, value: str) -> None:
    text_input._value = value


class SyncCliTests(unittest.TestCase):
    def test_parse_args_requires_explicit_target(self):
        import contextlib
        import io

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            sync_commands.parse_args([])
        guild_args = sync_commands.parse_args(["--guild", "123", "--guild", "456"])
        self.assertEqual(guild_args.guilds, [123, 456])
        self.assertFalse(guild_args.global_sync)
        global_args = sync_commands.parse_args(["--global"])
        self.assertTrue(global_args.global_sync)
        self.assertIsNone(global_args.guilds)

    def test_payload_comparison_ignores_ids(self):
        local = [{"name": "tiered", "type": 1, "options": [{"name": "skill", "type": 4, "description": "x"}]}]
        remote = [
            {
                "id": "99",
                "application_id": "1",
                "version": "2",
                "name": "tiered",
                "type": 1,
                "options": [{"name": "skill", "type": 4, "description": "x", "nsfw": False}],
            }
        ]
        self.assertTrue(sync_commands.payloads_match(local, remote))
        remote2 = [{**remote[0], "name": "changed"}]
        self.assertFalse(sync_commands.payloads_match(local, remote2))


if __name__ == "__main__":
    unittest.main()
