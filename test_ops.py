"""Operational tests: sync CLI runtime, subprocess import safety, docs consistency, row independence."""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import roll_ui
import sync_commands
from rolls import RollSource, SupportSpec, build_opposed_result, build_tiered_result
from test_interactions import find_button, make_interaction

ROOT = Path(__file__).resolve().parent


class SubprocessAndDocsTests(unittest.TestCase):
    def test_version_matches_pyproject(self):
        import tomllib

        import bot

        with (ROOT / "pyproject.toml").open("rb") as f:
            project = tomllib.load(f)["project"]
        self.assertEqual(bot.BOT_VERSION, project["version"])

    def test_bot_imports_cleanly_without_constants_module(self):
        # Block 'constants' on meta_path so any accidental import-time token read would fail loudly.
        script = (
            "import sys\n"
            "class Blocker:\n"
            "    def find_spec(self, name, path, target=None):\n"
            "        if name == 'constants' or name.startswith('constants.'):\n"
            "            raise ImportError('blocked constants import at runtime')\n"
            "        return None\n"
            "sys.meta_path.insert(0, Blocker())\n"
            "import bot\n"
            "assert 'constants' not in sys.modules\n"
            "c = bot.create_client()\n"
            "assert len(c.tree.get_commands()) == 6\n"
            "print('OK')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("OK", proc.stdout)

    def test_readme_sample_outputs_match_formatter_verbatim(self):
        readme = (ROOT / "README.md").read_text()
        expected_samples = [
            # Sample 1: /tiered skill_rating:50 modifier:10 roll:40 your_name:Alice
            build_tiered_result(50, modifier=10, roll=40, your_name="Alice"),
            # Sample 2: supported manual input with Redeem
            build_tiered_result(
                50,
                modifier=10,
                roll=80,
                your_name="Alice",
                skill_name="Stealth",
                support=SupportSpec("Redeem", (40,), ("Empathy",)),
                support_rolls=(30,),
            ),
            # Sample 3: opposed bot-rolled output
            build_opposed_result(
                60,
                your_roll=52,
                opponent_skill_rating=50,
                opponent_roll=64,
                your_name="Alice",
                opponent_name="Bob",
                your_skill_name="Sword",
                opponent_skill_name="Dodge",
                your_roll_source=RollSource.BOT,
                opponent_roll_source=RollSource.BOT,
            ),
        ]
        # Extract top-level and bullet-indented blockquote blocks from README.
        blocks: list[str] = []
        current: list[str] = []
        for line in readme.split("\n"):
            stripped = line.strip()
            if stripped.startswith(">"):
                content = stripped[1:]
                if content.startswith(" "):
                    content = content[1:]
                current.append(content.rstrip())
            else:
                if current:
                    blocks.append("\n".join(current))
                    current = []
        if current:
            blocks.append("\n".join(current))

        for sample in expected_samples:
            self.assertIn(sample, blocks, f"README sample not verbatim from formatter:\n{sample}")

    def test_no_codename_ponytail_or_log_only_view_delegation(self):
        ui_source = (ROOT / "roll_ui.py").read_text()
        self.assertNotIn("ponytail", ui_source.lower())
        self.assertNotIn("super().on_error(interaction, error, item)", ui_source)
        bot_source = (ROOT / "bot.py").read_text()
        self.assertNotIn("CommandTree.on_error", bot_source)
        self.assertNotIn("from constants import", bot_source.split("def main(")[0])


class SyncCliRunTests(unittest.IsolatedAsyncioTestCase):
    def _mock_command(self, name: str) -> MagicMock:
        cmd = MagicMock()
        cmd.name = name
        cmd.to_dict.side_effect = lambda tree=None: {"name": name, "type": 1, "description": "d"}
        return cmd

    def _make_fake_client(self, local_cmds, remote_dicts, sync_side_effect=None) -> MagicMock:
        client = MagicMock()
        client.login = AsyncMock(return_value=None)
        client.close = AsyncMock(return_value=None)
        client.tree = MagicMock()
        client.tree.get_commands.return_value = local_cmds
        remote_objs = []
        for d in remote_dicts:
            obj = MagicMock()
            obj.to_dict.return_value = d
            remote_objs.append(obj)
        client.tree.fetch_commands = AsyncMock(return_value=remote_objs)
        synced_objs = [MagicMock() for _ in local_cmds]
        client.tree.sync = AsyncMock(return_value=synced_objs, side_effect=sync_side_effect)
        return client

    async def test_guild_sync_skips_when_already_in_sync(self):
        local = [self._mock_command("tiered"), self._mock_command("ping")]
        remote = [
            {"name": "tiered", "type": 1, "description": "d", "id": "123"},
            {"name": "ping", "type": 1, "description": "d", "id": "456"},
        ]
        fake_client = self._make_fake_client(local, remote)
        args = sync_commands.parse_args(["--guild", "555"])

        with (
            patch("sync_commands.create_client", return_value=fake_client),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = await sync_commands.run_sync(args, "fake-token")

        self.assertEqual(code, 0)
        fake_client.login.assert_awaited_once_with("fake-token")
        fake_client.tree.sync.assert_not_awaited()
        fake_client.close.assert_awaited_once()
        # Verify guild-scoped fetch/sync targets were guild objects, not global.
        self.assertIsNotNone(fake_client.tree.fetch_commands.await_args.kwargs["guild"])
        self.assertEqual(fake_client.tree.fetch_commands.await_args.kwargs["guild"].id, 555)

    async def test_global_sync_calls_sync_when_different_and_closes(self):
        local = [self._mock_command("tiered")]
        remote = [{"name": "old_command", "type": 1, "description": "old"}]
        fake_client = self._make_fake_client(local, remote)
        args = sync_commands.parse_args(["--global"])

        with (
            patch("sync_commands.create_client", return_value=fake_client),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = await sync_commands.run_sync(args, "fake-token")

        self.assertEqual(code, 0)
        fake_client.tree.sync.assert_awaited_once()
        self.assertIsNone(fake_client.tree.sync.await_args.kwargs["guild"])
        fake_client.close.assert_awaited_once()

    async def test_dry_run_never_calls_sync(self):
        local = [self._mock_command("tiered")]
        fake_client = self._make_fake_client(local, [])
        args = sync_commands.parse_args(["--guild", "123", "--dry-run"])

        with (
            patch("sync_commands.create_client", return_value=fake_client),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = await sync_commands.run_sync(args, "fake-token")

        self.assertEqual(code, 0)
        fake_client.tree.sync.assert_not_awaited()
        fake_client.close.assert_awaited_once()

    async def test_http_exception_on_sync_is_logged_and_returns_nonzero(self):
        local = [self._mock_command("tiered")]
        err = discord.HTTPException(
            SimpleNamespace(status=429, reason="Too Many Requests"), {"code": 0, "message": "rate limited"}
        )
        fake_client = self._make_fake_client(local, [], sync_side_effect=err)
        args = sync_commands.parse_args(["--global"])

        with (
            patch("sync_commands.create_client", return_value=fake_client),
            self.assertLogs("servitor.sync", level="ERROR"),
        ):
            code = await sync_commands.run_sync(args, "fake-token")

        self.assertEqual(code, 1)
        fake_client.close.assert_awaited_once()


class IndependentRowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await roll_ui.close_active_views_and_modals()

    async def test_row_0_reroll_leaves_row_1_reroll_and_flip_usable(self):
        view = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 50, roll=60),
            roll_ui.Participant("Bob", 40, roll=30),
            owner_id=42,
            rng=lambda: 25,
        )
        with patch("rolls.roll_d100", return_value=25):
            await find_button(view, "Ann: Reroll").callback(make_interaction(user_id=42))
        self.assertEqual(view.your.roll, 25)
        self.assertFalse(view._row_buttons.get(0))

        # Row 1 Reroll and Flip are both still present and work for Bob (unclaimed side).
        with patch("rolls.roll_d100", return_value=11):
            await find_button(view, "Bob: Reroll").callback(make_interaction(user_id=777))
        self.assertEqual(view.opponent.roll, 11)
        self.assertFalse(view._row_buttons.get(1))
        self.assertEqual(len(view.changes), 2)


if __name__ == "__main__":
    unittest.main()
