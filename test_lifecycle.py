"""Lifecycle tests exercising real discord.ui.View/Modal objects through discord.py's ViewStore."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

import bot
import roll_ui


def make_component_interaction(client, user_id: int, message_id: int, custom_id: str):
    return SimpleNamespace(
        id=7000 + user_id,
        type=discord.InteractionType.component,
        message=SimpleNamespace(id=message_id, interaction_metadata=None),
        user=SimpleNamespace(
            id=user_id,
            display_name=f"U{user_id}",
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False),
        ),
        data={"custom_id": custom_id, "component_type": 2, "id": 1},
        guild_id=10,
        guild=None,
        _state=client._connection,
        client=client,
        created_at=discord.utils.utcnow(),
        response=SimpleNamespace(
            is_done=Mock(return_value=False),
            edit_message=AsyncMock(),
            send_message=AsyncMock(),
            send_modal=AsyncMock(),
        ),
        followup=SimpleNamespace(send=AsyncMock()),
        original_response=AsyncMock(return_value=SimpleNamespace(id=message_id, edit=AsyncMock())),
        edit_original_response=AsyncMock(),
    )


def make_modal_interaction(client, user_id: int):
    return SimpleNamespace(
        id=8000 + user_id,
        type=discord.InteractionType.modal_submit,
        user=SimpleNamespace(id=user_id, display_name=f"U{user_id}"),
        guild_id=None,
        guild=None,
        _state=client._connection,
        client=client,
        data={"custom_id": "modal"},
        created_at=discord.utils.utcnow(),
        response=SimpleNamespace(
            is_done=Mock(return_value=False),
            edit_message=AsyncMock(),
            send_message=AsyncMock(),
            send_modal=AsyncMock(),
        ),
        followup=SimpleNamespace(send=AsyncMock()),
        original_response=AsyncMock(),
        edit_original_response=AsyncMock(),
    )


async def drain_store_tasks(store) -> None:
    tasks = list(getattr(store, "_ViewStore__tasks", ()))
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.sleep(0)


class ViewStoreLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await roll_ui.close_active_views_and_modals()
        self.client = bot.create_client()
        self.store = self.client._connection._view_store

    async def asyncTearDown(self):
        await roll_ui.close_active_views_and_modals()
        await self.client.close()

    def _channel(self, message_id: int = 4242):
        bot_msg = SimpleNamespace(id=message_id, edit=AsyncMock())
        channel = SimpleNamespace(id=99, fetch_message=AsyncMock(return_value=bot_msg))
        return channel, bot_msg

    def _check_view_components(self, view: discord.ui.View) -> None:
        components = view.to_components()
        self.assertLessEqual(len(components), 5, "At most 5 action rows per message")
        for row in components:
            items = row["components"]
            self.assertLessEqual(len(items), 5)
            for item in items:
                if item["type"] == 2:  # button
                    self.assertTrue(1 <= len(item.get("label", "")) <= 80, item)

    async def test_result_view_registered_dispatched_and_timed_out_in_viewstore(self):
        view = roll_ui.RollResultView(
            roll_ui.Participant("Ann", 50, roll=71),
            roll_ui.Participant("Bob", 40, roll=20),
            owner_id=42,
            rng=lambda: 5,
        )
        self.assertFalse(view.is_persistent(), "Session-only buttons are intentionally non-persistent")
        self.assertEqual(view.timeout, roll_ui.SETUP_TIMEOUT)
        self._check_view_components(view)

        message_id = 4242
        self.client._connection.store_view(view, message_id)
        registered = self.store._views.get(message_id, {})
        self.assertEqual(len(registered), len(view.children))

        flip_button = next(b for b in view.children if isinstance(b, discord.ui.Button) and b.label == "Ann: Flip")
        # Unauthorized user via real ViewStore dispatch is refused and cannot mutate.
        intruder_inter = make_component_interaction(self.client, 999, message_id, flip_button.custom_id)
        self.store.dispatch_view(2, flip_button.custom_id, intruder_inter)
        await drain_store_tasks(self.store)
        self.assertEqual(view.your.roll, 71)
        intruder_inter.response.send_message.assert_awaited_once()
        self.assertTrue(intruder_inter.response.send_message.await_args.kwargs["ephemeral"])

        # Owner flips through real ViewStore dispatch.
        owner_inter = make_component_interaction(self.client, 42, message_id, flip_button.custom_id)
        owner_inter.channel, bot_msg = self._channel(message_id)

        async def _simulate_edit(**kwargs):
            # Mirror discord.py: on message edit with view, ViewStore re-syncs from view.children
            # (and Discord's subsequent MESSAGE_UPDATE event refreshes view._children from components).
            self.store.remove_message_tracking(message_id)
            for key in list(self.store._views.get(message_id, {})):
                self.store._views[message_id].pop(key, None)
            if kwargs.get("view") is not None:
                self.client._connection.store_view(kwargs["view"], message_id)

        owner_inter.response.edit_message.side_effect = _simulate_edit
        self.store.dispatch_view(2, flip_button.custom_id, owner_inter)
        await drain_store_tasks(self.store)
        self.assertEqual(view.your.roll, 17)
        owner_inter.response.edit_message.assert_awaited_once()
        edit_kwargs = owner_inter.response.edit_message.await_args.kwargs
        self.assertIn("embed", edit_kwargs)
        self.assertIsNone(edit_kwargs["content"])

        # Timeout removes all components from Discord and unregisters from store.
        view.interaction = owner_inter
        view.channel = owner_inter.channel
        view.message = bot_msg
        view.message_id = message_id
        await view.on_timeout()
        self.assertTrue(view.is_finished())
        self.assertEqual(view.children, [])
        bot_msg.edit.assert_awaited()
        self.assertIsNone(bot_msg.edit.await_args.kwargs["view"])
        remaining = self.store._views.get(message_id, {})
        self.assertEqual(len(remaining), 0)

    async def test_modal_roundtrip_through_real_viewstore(self):
        setup = roll_ui.RollSetupView(42, roll_ui.Participant("Ann"))
        modal = roll_ui.ParticipantModal(setup)
        self.client._connection.store_view(modal)
        self.assertIn(modal.custom_id, self.store._modals)

        # Build a real Discord modal-submit components payload for the skill input.
        custom_id = modal.skill_input.custom_id
        components = [
            {"type": 4, "custom_id": custom_id, "value": "75"},
        ]
        sub = make_modal_interaction(self.client, 42)
        self.store.dispatch_modal(modal.custom_id, sub, components, {})
        await drain_store_tasks(self.store)

        self.assertEqual(setup.your.skill_rating, 75)
        self.assertNotIn("your", setup.drafts)
        self.assertTrue(modal.is_finished(), "Modal stops itself after a submission")
        self.assertNotIn(modal.custom_id, self.store._modals)
        self.assertNotIn(modal, setup.open_modals)
        setup.stop()

    async def test_late_modal_submission_in_grace_gets_friendly_message_and_stops(self):
        setup = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 50))
        setup_msg = SimpleNamespace(id=4243, edit=AsyncMock())
        setup.message = setup_msg
        setup.message_id = 4243
        ch, _ = self._channel(4243)
        setup.channel = ch

        modal = roll_ui.ParticipantModal(setup)
        self.client._connection.store_view(modal)
        self.assertIn(modal.custom_id, self.store._modals)

        # Setup expires while modal is open: modal stays reachable for grace window so late submit is friendly.
        await setup.on_timeout()
        self.assertIn(modal.custom_id, self.store._modals)
        self.assertNotIn(modal, setup.open_modals)

        late = make_modal_interaction(self.client, 42)
        self.store.dispatch_modal(modal.custom_id, late, [], {})
        await drain_store_tasks(self.store)

        late.response.send_message.assert_awaited_once()
        self.assertTrue(late.response.send_message.await_args.kwargs.get("ephemeral"))
        self.assertIn("expired", late.response.send_message.await_args.args[0].lower())
        # Rejected modal was stopped (discord.py's default early return would not stop it) and unregistered.
        self.assertTrue(modal.is_finished())
        self.assertNotIn(modal.custom_id, self.store._modals)

    async def test_abandoned_modal_is_stopped_after_grace_window(self):
        setup = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 50))
        modal = roll_ui.ParticipantModal(setup)
        self.client._connection.store_view(modal)

        with patch("roll_ui.MODAL_CLOSE_GRACE", 0.05):
            setup.state = "cancelled"
            setup.close_open_modals()
            self.assertIn(modal.custom_id, self.store._modals, "Still reachable during grace period")
            await asyncio.sleep(0.15)

        self.assertTrue(modal.is_finished(), "Abandoned modal must auto-stop after grace period")
        self.assertNotIn(modal.custom_id, self.store._modals, "No memory leak in ViewStore._modals")
        setup.stop()

    async def test_rejected_modal_scheduled_task_stops_itself(self):
        setup = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 50))
        modal = roll_ui.ParticipantModal(setup)
        self.client._connection.store_view(modal)

        # Call discord.py's real _scheduled_task directly (non-owner -> interaction_check False).
        intruder = make_modal_interaction(self.client, 999)
        await modal._scheduled_task(intruder, [], {})
        intruder.response.send_message.assert_awaited_once()
        self.assertTrue(intruder.response.send_message.await_args.kwargs["ephemeral"])
        self.assertTrue(modal.is_finished())
        self.assertNotIn(modal.custom_id, self.store._modals)
        setup.stop()

    async def test_graceful_shutdown_disables_active_views_and_stops_modals(self):
        setup = roll_ui.RollSetupView(42, roll_ui.Participant("Ann", 50))
        setup_msg = SimpleNamespace(id=5001, edit=AsyncMock())
        setup.message = setup_msg
        setup.message_id = 5001
        ch, _ = self._channel(5001)
        setup.channel = ch
        modal = roll_ui.ParticipantModal(setup)
        self.client._connection.store_view(modal)

        result = roll_ui.RollResultView(roll_ui.Participant("Bob", 60, roll=30), owner_id=7)
        res_msg = SimpleNamespace(id=5002, edit=AsyncMock())
        result.message = res_msg
        result.message_id = 5002
        rch, _ = self._channel(5002)
        result.channel = rch

        await self.client.close()
        self.assertTrue(setup.is_finished())
        self.assertTrue(result.is_finished())
        self.assertTrue(modal.is_finished())
        self.assertNotIn(modal.custom_id, self.store._modals)
        self.assertEqual(len(roll_ui._ACTIVE_VIEWS), 0)
        fetched_res = rch.fetch_message.return_value
        self.assertIsNone(fetched_res.edit.await_args.kwargs["view"])
        # Recreate client for tearDown safety.
        self.client = bot.create_client()


if __name__ == "__main__":
    unittest.main()
