"""Private, guided Discord forms for preparing a roll, and buttons for changing a posted roll.

Buttons are session-only (in-memory, closing after 10 minutes idle) and do not survive a bot
restart; restarting the bot disables buttons on previously posted messages. State is never
written to disk or a database, keeping the bot's privacy policy unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import weakref
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Any

import discord

from rolls import (
    NO_ROLL,
    SUPPORT_SPECS,
    Difficulty,
    InvalidSupportError,
    OpposedOutcome,
    Rng,
    RollSource,
    SupportKind,
    SupportSpec,
    TestOutcome,
    format_opposed,
    format_test,
    modify_skill_rating,
    perform_test,
    resolve_opposed,
    support_problem,
    title,
)
from text_utils import button_label, clean_inline, escape_inline, format_comment

__all__ = [
    "EMBED_DESCRIPTION_LIMIT",
    "EMBED_FIELD_LIMIT",
    "Participant",
    "ParticipantDraft",
    "ParticipantModal",
    "ParticipantSpec",
    "RollResultView",
    "RollSetupView",
    "SETUP_TIMEOUT",
    "SetupModal",
    "Support",
    "SupportModal",
    "close_active_views_and_modals",
    "log_expired_interaction",
    "message_kwargs",
    "parse_integer",
    "parse_roll",
    "parse_support",
    "result_embed",
    "send_ephemeral_reply",
]
from validation import (
    ValidationError,
    parse_integer,
    parse_modifier,
    parse_roll,
    parse_skill_rating,
    validate_modifier,
    validate_roll,
    validate_skill_rating,
)

log = logging.getLogger("servitor.ui")
rules_log = logging.getLogger("servitor.rules")

SETUP_TIMEOUT = 600
MODAL_CLOSE_GRACE = 300
NEW_ROLL_COOLDOWN = 3.0
EMBED_DESCRIPTION_LIMIT = 4096
EMBED_FIELD_LIMIT = 1024
REFUSAL_COOLDOWN = 3.0
RESULT_CONTROLS_FOOTER = (
    "Each side: one action — Reroll (main die only), Flip, or Force opponent reroll. Support dice stay fixed. "
    "Bound players (anyone for unclaimed rows; admins override). 10 min idle; restart clears controls."
)
RESULT_ACTIONS_USED_FOOTER = (
    "One-time Reroll/Flip/Force controls used or closed. Utility buttons below still work until "
    "controls close after 10 min idle."
)
RESULT_EXPIRED_FOOTER = "Result controls have closed. Run /tiered or /opposed for a new test."
SETUP_FOOTER = (
    "Only you can see this setup. It closes after 10 minutes of inactivity, including time spent inside an open form."
)

# Session-only tracking so graceful shutdown can disable buttons on active messages.
_ACTIVE_VIEWS: weakref.WeakSet = weakref.WeakSet()
_LINGERING_MODALS: weakref.WeakSet = weakref.WeakSet()

# Public aliases for support types used by callers/tests.
Support = SupportSpec


def log_expired_interaction(interaction: discord.Interaction, error: Exception) -> bool:
    if not isinstance(error, discord.NotFound) or error.code != 10062:
        return False
    age = (discord.utils.utcnow() - interaction.created_at).total_seconds()
    log.warning(
        "Discord rejected interaction %s (10062; age %.2fs, gateway latency %.0fms). "
        "It may have expired or already been handled. If the form opened, check for "
        "another bot instance; otherwise retry the command or button.",
        interaction.id,
        age,
        interaction.client.latency * 1000,
    )
    # A rejected initial response cannot be repaired by replying to the same token.
    return True


async def send_ephemeral_reply(interaction: discord.Interaction, message: str) -> bool:
    """Send an ephemeral reply (response or followup) without ever raising a second error."""
    content = message[:2000]
    try:
        if not interaction.response.is_done():
            await interaction.response.send_message(
                content, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
        else:
            await interaction.followup.send(content, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.HTTPException as error:
        if not log_expired_interaction(interaction, error):
            log.info(
                "Could not send ephemeral error notice to interaction %s (status %s, code %s).",
                getattr(interaction, "id", "?"),
                getattr(error, "status", "?"),
                getattr(error, "code", "?"),
            )
        return False
    except discord.InteractionResponded:
        return False


def _command_label(interaction: discord.Interaction, default: str) -> str:
    data = getattr(interaction, "data", None)
    if isinstance(data, dict) and isinstance(data.get("name"), str):
        return data["name"]
    command = getattr(interaction, "command", None)
    name = getattr(command, "name", None)
    return name if isinstance(name, str) else default


async def report_action_error(
    interaction: discord.Interaction, error: Exception, *, default_command: str, context: str
) -> None:
    """Shared error reporting for RollSetupView and RollResultView (and view/modal on_error)."""
    if log_expired_interaction(interaction, error):
        return
    command_name = _command_label(interaction, default_command)
    if isinstance(error, ValidationError):
        rules_log.info(
            "Validation error in %s (interaction=%s command=%s guild=%s channel=%s): %s",
            context,
            getattr(interaction, "id", "?"),
            command_name,
            getattr(interaction, "guild_id", None),
            getattr(interaction, "channel_id", None),
            error.messages,
        )
        await send_ephemeral_reply(interaction, " ".join(error.messages))
        return
    log.error(
        "%s failed (interaction=%s command=%s guild=%s channel=%s)",
        context,
        getattr(interaction, "id", "?"),
        command_name,
        getattr(interaction, "guild_id", None),
        getattr(interaction, "channel_id", None),
        exc_info=(type(error), error, error.__traceback__),
    )
    message = f"I couldn't complete that action. Try again, or run `/{command_name}` for a new setup."
    await send_ephemeral_reply(interaction, message)


async def edit_message_bot_first(
    *,
    message_id: int | None = None,
    channel: object = None,
    message: object = None,
    interaction: discord.Interaction | None = None,
    **kwargs: Any,
) -> bool:
    """Edit a bot message via the bot token (channel.fetch_message + Message.edit) when possible.

    Interaction webhook tokens expire after 15 minutes and view timeouts refresh on button
    clicks, so cleanup prefers bot REST edits. Falls back to stored message or webhook edits
    when fetch is unavailable or disallowed (e.g. no Read Message History permission).
    Never raises on cleanup failure.
    """
    payload = dict(kwargs)
    payload.setdefault("allowed_mentions", discord.AllowedMentions.none())

    if message_id is not None and channel is not None and hasattr(channel, "fetch_message"):
        try:
            fetched = await channel.fetch_message(message_id)
            await fetched.edit(**payload)
            return True
        except discord.NotFound as error:
            if error.code in (10008, 10015, 10062):
                log.debug("Message %s already gone during cleanup (code %s).", message_id, error.code)
                return False
            log.info("Could not fetch message %s for cleanup (code %s); trying fallback edit.", message_id, error.code)
        except discord.Forbidden as error:
            log.debug(
                "Missing permission to fetch message %s for bot-token cleanup (status %s); trying fallback edit.",
                message_id,
                error.status,
            )
        except discord.HTTPException as error:
            log.info(
                "Bot-token fetch failed during cleanup of message %s (status %s, code %s); trying fallback edit.",
                message_id,
                getattr(error, "status", "?"),
                getattr(error, "code", "?"),
            )

    if message is not None and hasattr(message, "edit"):
        try:
            await message.edit(**payload)
            return True
        except discord.HTTPException as error:
            code = getattr(error, "code", None)
            level = logging.DEBUG if code in (10008, 10015, 10062) else logging.INFO
            log.log(
                level,
                "Fallback cleanup edit failed for message %s (status %s, code %s).",
                message_id or getattr(message, "id", "?"),
                getattr(error, "status", "?"),
                code,
            )
            return False
        except (AttributeError, TypeError):
            return False

    if interaction is not None and hasattr(interaction, "edit_original_response"):
        try:
            await interaction.edit_original_response(**payload)
            return True
        except discord.HTTPException as error:
            code = getattr(error, "code", None)
            log.log(
                logging.DEBUG if code in (10008, 10015, 10062) else logging.INFO,
                "Webhook cleanup edit failed (status %s, code %s).",
                getattr(error, "status", "?"),
                code,
            )
            return False
    return False


def _channel_of(interaction: discord.Interaction | None) -> object:
    if interaction is None:
        return None
    return getattr(interaction, "channel", None)


def _is_admin(user: discord.abc.User) -> bool:
    perms = getattr(user, "guild_permissions", None)
    return bool(perms and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)))


# ---------------------------------------------------------------------------
# Draft vs validated domain state
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParticipantSpec:
    """Validated, ready-to-roll participant configuration."""

    name: str
    skill_rating: int
    difficulty: Difficulty = Difficulty.STANDARD
    modifier: int = 0
    roll: int | None = None
    skill_name: str = ""
    support: SupportSpec | None = None
    roll_source: RollSource = RollSource.BOT
    user_id: int | None = None

    def __post_init__(self) -> None:
        validate_skill_rating(self.skill_rating)
        validate_modifier(self.modifier)
        validate_roll(self.roll)
        object.__setattr__(self, "difficulty", Difficulty(self.difficulty))
        object.__setattr__(self, "roll_source", RollSource(self.roll_source))
        object.__setattr__(self, "name", clean_inline(self.name) or "You")
        object.__setattr__(self, "skill_name", clean_inline(self.skill_name))
        if self.support is not None:
            spec = SupportSpec(self.support.kind, self.support.ratings, self.support.names)
            problem = support_problem(self.skill_rating, self.difficulty, spec)
            if problem:
                raise InvalidSupportError(problem)
            object.__setattr__(self, "support", spec)


@dataclass
class ParticipantDraft:
    """Mutable form draft; skill_rating and roll may still be unset while editing."""

    name: str = "You"
    skill_rating: int | None = None
    difficulty: Difficulty = Difficulty.STANDARD
    modifier: int = 0
    roll: int | None = None
    skill_name: str = ""
    support: SupportSpec | None = None
    roll_source: RollSource = RollSource.BOT
    user_id: int | None = None

    def to_spec(self, *, default_name: str = "You") -> ParticipantSpec:
        """Convert to a validated ParticipantSpec or raise ValidationError with all issues."""
        errors: list[str] = []
        skill: int = 0
        if self.skill_rating is None:
            errors.append("Skill rating must be a non-negative whole number between 0 and 999.")
        else:
            try:
                skill = validate_skill_rating(self.skill_rating)
            except ValidationError as error:
                errors.extend(error.messages)

        modifier: int = 0
        try:
            modifier = validate_modifier(0 if self.modifier is None else self.modifier)
        except ValidationError as error:
            errors.extend(error.messages)

        roll: int | None = None
        try:
            roll = validate_roll(self.roll)
        except ValidationError as error:
            errors.extend(error.messages)

        try:
            difficulty = Difficulty(self.difficulty or Difficulty.STANDARD)
        except ValueError:
            difficulty = Difficulty.STANDARD
            errors.append("Choose a valid test difficulty.")

        support: SupportSpec | None = None
        if self.support is not None:
            try:
                support = SupportSpec(self.support.kind, self.support.ratings, self.support.names)
            except ValidationError as error:
                errors.extend(error.messages)
        if not errors and support is not None:
            problem = support_problem(skill, difficulty, support)
            if problem:
                errors.append(problem)

        if errors:
            raise ValidationError(*errors)

        roll_source = self.roll_source
        if roll is None:
            roll_source = RollSource.BOT
        return ParticipantSpec(
            name=clean_inline(self.name) or default_name,
            skill_rating=skill,
            difficulty=difficulty,
            modifier=modifier,
            roll=roll,
            skill_name=clean_inline(self.skill_name),
            support=support,
            roll_source=roll_source,
            user_id=self.user_id,
        )

    @classmethod
    def from_spec(cls, spec: ParticipantSpec) -> ParticipantDraft:
        values = asdict(spec)
        values["support"] = spec.support
        return cls(**values)


# Backwards-compatible name used by form callers.
Participant = ParticipantDraft


def parse_support(kind: str, ratings: str, names: str) -> SupportSpec:
    try:
        support_kind = SupportKind(kind)
    except ValueError:
        raise ValidationError("Choose a valid supporting skill from the list.") from None
    meta = SUPPORT_SPECS[support_kind]
    raw_tokens = ratings.split(",") if ratings.strip() else []
    tokens = [part.strip() for part in raw_tokens]
    if not tokens or any(not token for token in tokens):
        raise ValidationError("Enter the supporting skill rating, such as 75.")
    values: list[int] = []
    for token in tokens:
        value = parse_skill_rating(token, "Supporting skill rating")
        assert value is not None
        values.append(value)
    if len(values) > meta.max_rolls:
        if support_kind == SupportKind.RALLY:
            raise ValidationError("Rally takes up to three supporting skills.")
        raise ValidationError(f"{support_kind.value} takes one supporting skill; only Rally takes several.")
    parsed_names = [name.strip() for name in names.split(",")] if support_kind == SupportKind.RALLY else [names.strip()]
    return SupportSpec(support_kind, tuple(values), tuple(parsed_names))


def _as_draft(participant: ParticipantDraft | ParticipantSpec, default_name: str) -> ParticipantDraft:
    if isinstance(participant, ParticipantSpec):
        return ParticipantDraft.from_spec(participant)
    return participant


# ---------------------------------------------------------------------------
# Guided setup modals
# ---------------------------------------------------------------------------


class SetupModal(discord.ui.Modal):
    """Modal bound to a RollSetupView, with explicit lifecycle cleanup."""

    def __init__(self, setup: RollSetupView, title_text: str):
        # timeout=None lets late submissions reach interaction_check for a friendly ephemeral
        # explanation instead of Discord's generic failure; closed modals get a bounded grace
        # timer so abandoned ones never linger in ViewStore forever.
        super().__init__(title=title_text, timeout=None)
        self.setup = setup
        self._grace_handle: asyncio.TimerHandle | None = None
        self.setup.open_modals.add(self)

    def field(self, label: str, component: Any, description: str | None = None):
        self.add_item(discord.ui.Label(text=label, description=description, component=component))
        return component

    def schedule_grace_stop(self) -> None:
        """Keep the modal reachable briefly after setup closes, then stop it automatically."""
        self.setup.open_modals.discard(self)
        if self.is_finished():
            return
        _LINGERING_MODALS.add(self)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.stop()
            return
        self._grace_handle = loop.call_later(MODAL_CLOSE_GRACE, self.stop)

    def stop(self) -> None:
        if self._grace_handle is not None:
            self._grace_handle.cancel()
            self._grace_handle = None
        _LINGERING_MODALS.discard(self)
        self.setup.open_modals.discard(self)
        super().stop()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        allowed = await self.setup.interaction_check(interaction)
        if not allowed:
            # discord.py returns early from Modal._scheduled_task on False without calling
            # stop(); always stop rejected modals here so they do not linger in memory.
            self.stop()
            return False
        # Extend the owning setup's inactivity window when the user works in a modal.
        self.setup._refresh_timeout()
        return True

    async def on_timeout(self) -> None:
        self.setup.open_modals.discard(self)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any = None, /) -> None:
        self.stop()
        await self.setup.on_error(interaction, error, item)


class ParticipantModal(SetupModal):
    def __init__(self, setup: RollSetupView, opponent: bool = False):
        super().__init__(setup, "Opponent details" if opponent else "Your test details")
        self.opponent = opponent
        participant = setup.opponent if opponent else setup.your
        assert participant is not None
        self.draft_key = "opponent" if opponent else "your"
        draft = setup.drafts.get(self.draft_key, {})
        self.name_input = self.field(
            "Character name",
            discord.ui.TextInput(
                default=draft.get("name", participant.name),
                required=False,
                max_length=100,
                placeholder="Leave blank to use the default name",
            ),
        )
        self.skill_input = self.field(
            "Skill rating",
            discord.ui.TextInput(
                default=draft.get("skill", "" if participant.skill_rating is None else str(participant.skill_rating)),
                required=not opponent,
                max_length=18,
                placeholder="e.g. 65",
            ),
            "Leave blank to roll only your side."
            if opponent
            else "Your skill before difficulty or modifiers (0 to 999).",
        )
        self.skill_name_input = self.field(
            "Skill name (optional)",
            discord.ui.TextInput(
                default=draft.get("skill_name", participant.skill_name),
                required=False,
                max_length=100,
                placeholder="e.g. Perception or Sword",
            ),
        )
        selected = draft.get("difficulty", participant.difficulty.name)
        self.difficulty_input = self.field(
            "Difficulty",
            discord.ui.Select(
                options=[
                    discord.SelectOption(
                        label=title(difficulty),
                        value=difficulty.name,
                        default=difficulty.name == selected,
                    )
                    for difficulty in Difficulty
                ]
            ),
            "Choose Standard unless the GM specifies another difficulty.",
        )
        self.modifier_input = self.field(
            "Modifier (optional)",
            discord.ui.TextInput(
                default=draft.get("modifier", str(participant.modifier)),
                required=False,
                max_length=18,
                placeholder="e.g. +10 or -20; blank means 0",
            ),
            "Added to your skill before difficulty is applied.",
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            if not await self.setup.interaction_check(interaction):
                return
            participant = self.setup.opponent if self.opponent else self.setup.your
            assert participant is not None
            selected = self.difficulty_input.values
            difficulty_name = (
                selected[0]
                if selected
                else next(option.value for option in self.difficulty_input.options if option.default)
            )
            draft = {
                "name": self.name_input.value.strip(),
                "skill": self.skill_input.value.strip(),
                "skill_name": self.skill_name_input.value.strip(),
                "difficulty": difficulty_name,
                "modifier": self.modifier_input.value.strip(),
            }
            self.setup.drafts[self.draft_key] = draft
            try:
                skill = parse_skill_rating(draft["skill"], "Skill rating", allow_blank=self.opponent)
                if skill is None and not self.opponent:
                    raise ValidationError("Enter your skill rating, such as 65.")
                modifier = parse_modifier(draft["modifier"], "Modifier", default=0)
            except ValidationError as error:
                button = "Opponent details" if self.opponent else "Your details"
                await self.setup.show_panel(
                    interaction,
                    error=f"{' '.join(error.messages)} Click **{button}** to correct it; your entries are saved.",
                )
                return

            participant.name = draft["name"] or self.setup.default_names[self.draft_key]
            participant.skill_rating = skill
            participant.skill_name = draft["skill_name"]
            try:
                participant.difficulty = Difficulty[difficulty_name]
            except KeyError:
                participant.difficulty = Difficulty.STANDARD
            participant.modifier = modifier
            self.setup.drafts.pop(self.draft_key, None)
            self.setup._refresh_timeout()
            await self.setup.show_panel(interaction)
        finally:
            self.stop()


class AdvancedModal(SetupModal):
    def __init__(self, setup: RollSetupView):
        super().__init__(setup, "Advanced options")
        draft = setup.drafts.get("advanced", {})
        self.comment_input = self.field(
            "What is this test for? (optional)",
            discord.ui.TextInput(
                default=draft.get("comment", setup.comment),
                required=False,
                max_length=1000,
                style=discord.TextStyle.paragraph,
                placeholder="e.g. Sneaking past the guards",
            ),
        )
        self.your_roll_input = self.field(
            "Your manual roll (optional)",
            discord.ui.TextInput(
                default=draft.get("your_roll", "" if setup.your.roll is None else str(setup.your.roll)),
                required=False,
                max_length=18,
                placeholder="1 to 100; blank means roll randomly",
            ),
            "Enter an already-rolled result (tagged as a manual roll).",
        )
        self.opponent_roll_input: discord.ui.TextInput | None = None
        if setup.opponent is not None:
            self.opponent_roll_input = self.field(
                "Opponent's manual roll (optional)",
                discord.ui.TextInput(
                    default=draft.get("opponent_roll", "" if setup.opponent.roll is None else str(setup.opponent.roll)),
                    required=False,
                    max_length=18,
                    placeholder="1 to 100; blank means roll randomly",
                ),
            )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            if not await self.setup.interaction_check(interaction):
                return
            draft = {
                "comment": self.comment_input.value.strip(),
                "your_roll": self.your_roll_input.value.strip(),
                "opponent_roll": self.opponent_roll_input.value.strip() if self.opponent_roll_input else "",
            }
            self.setup.drafts["advanced"] = draft
            your_roll = parse_roll(draft["your_roll"], "Your manual roll")
            opponent_roll = parse_roll(draft["opponent_roll"], "Opponent's manual roll")
        except ValidationError as error:
            await self.setup.show_panel(
                interaction,
                error=f"{' '.join(error.messages)} Click **Advanced options** to correct it; your entries are saved.",
            )
            return
        finally:
            self.stop()

        self.setup.comment = draft["comment"]
        self.setup.your.roll = your_roll
        self.setup.your.roll_source = RollSource.MANUAL if your_roll is not None else RollSource.BOT
        if self.setup.opponent is not None:
            self.setup.opponent.roll = opponent_roll
            self.setup.opponent.roll_source = RollSource.MANUAL if opponent_roll is not None else RollSource.BOT
        self.setup.drafts.pop("advanced", None)
        self.setup._refresh_timeout()
        await self.setup.show_panel(interaction)


class SupportModal(SetupModal):
    def __init__(self, setup: RollSetupView, opponent: bool = False):
        super().__init__(setup, "Opponent support" if opponent else "Your support")
        self.opponent = opponent
        self.draft_key = "opponent_support" if opponent else "your_support"
        participant = setup.opponent if (opponent and setup.opponent is not None) else setup.your
        support = participant.support
        draft = setup.drafts.get(self.draft_key, {})
        selected = draft.get("kind", support.kind.value if support else "None")
        # Options generated directly from SupportKind and its metadata so UI and rules cannot drift.
        self.kind_input = self.field(
            "Support",
            discord.ui.Select(
                options=[
                    discord.SelectOption(label="No support", value="None", default=selected == "None"),
                    *(
                        discord.SelectOption(
                            label=kind.value,
                            description=SUPPORT_SPECS[kind].summary,
                            value=kind.value,
                            default=kind.value == selected,
                        )
                        for kind in SupportKind
                    ),
                ]
            ),
            "How a supporting skill helps this test. Rules set its difficulty.",
        )
        self.ratings_input = self.field(
            "Supporting skill rating",
            discord.ui.TextInput(
                default=draft.get("ratings", ", ".join(map(str, support.ratings)) if support else ""),
                required=False,
                max_length=60,
                placeholder="e.g. 75; Rally takes up to three, e.g. 50, 75, 25",
            ),
            "Unmodified, like your skill rating.",
        )
        self.names_input = self.field(
            "Supporting skill name (optional)",
            discord.ui.TextInput(
                default=draft.get("names", ", ".join(support.names) if support else ""),
                required=False,
                max_length=100,
                placeholder="e.g. Acrobatics; for Rally, e.g. Climb, Swim, Jump",
            ),
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            if not await self.setup.interaction_check(interaction):
                return
            selected = self.kind_input.values
            kind = (
                selected[0] if selected else next(option.value for option in self.kind_input.options if option.default)
            )
            draft = {"kind": kind, "ratings": self.ratings_input.value.strip(), "names": self.names_input.value.strip()}
            self.setup.drafts[self.draft_key] = draft
            try:
                support = None if kind == "None" else parse_support(kind, draft["ratings"], draft["names"])
            except ValidationError as error:
                button = "Opponent support" if self.opponent else "Your support"
                await self.setup.show_panel(
                    interaction,
                    error=f"{' '.join(error.messages)} Click **{button}** to correct it; your entries are saved.",
                )
                return
            target_participant = (
                self.setup.opponent if (self.opponent and self.setup.opponent is not None) else self.setup.your
            )
            target_participant.support = support
            self.setup.drafts.pop(self.draft_key, None)
            self.setup._refresh_timeout()
            await self.setup.show_panel(interaction)
        finally:
            self.stop()


# ---------------------------------------------------------------------------
# Guided setup view
# ---------------------------------------------------------------------------


class RollSetupView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        your: ParticipantDraft | ParticipantSpec,
        opponent: ParticipantDraft | ParticipantSpec | None = None,
        comment: str = "",
    ):
        super().__init__(timeout=SETUP_TIMEOUT)
        self.owner_id = owner_id
        self.your = _as_draft(your, "You")
        self.your.user_id = owner_id
        self.opponent = _as_draft(opponent, "Your opponent") if opponent is not None else None
        self.comment = comment
        self.default_names = {
            "your": self.your.name,
            "opponent": self.opponent.name if self.opponent else "Your opponent",
        }
        self.drafts: dict[str, dict[str, str]] = {}
        self.open_modals: set[SetupModal] = set()
        self.message: Any = None
        self.message_id: int | None = None
        self.channel: object = None
        self.state = "open"  # "open", "rolling", "cancelled", "expired", "finished"
        self.interaction: discord.Interaction | None = None
        if opponent is None:
            self.remove_item(self.edit_opponent)
            self.remove_item(self.edit_opponent_support)
        self.roll_button.disabled = self.your.skill_rating is None
        _ACTIVE_VIEWS.add(self)

    @property
    def finished(self) -> bool:
        return self.state != "open"

    def stop(self) -> None:
        _ACTIVE_VIEWS.discard(self)
        super().stop()

    @property
    def command_name(self) -> str:
        return "opposed" if self.opponent is not None else "tiered"

    def closed_message(self) -> str:
        if self.state == "cancelled":
            return f"This setup was cancelled. Run `/{self.command_name}` to start another test."
        if self.state == "expired":
            return f"This setup expired. Run `/{self.command_name}` to start again."
        return f"This setup has closed. Run `/{self.command_name}` to start another test."

    def close_open_modals(self, *, immediate: bool = False) -> None:
        for modal in list(self.open_modals):
            self.open_modals.discard(modal)
            if immediate:
                modal.stop()
            else:
                modal.schedule_grace_stop()

    async def start(self, interaction: discord.Interaction) -> None:
        self.interaction = interaction
        self.channel = _channel_of(interaction)
        if self.opponent is None:
            modal = ParticipantModal(self)
            await interaction.response.send_modal(modal)
        else:
            await self.show_panel(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        can_reply = not interaction.response.is_done()
        if interaction.user.id != self.owner_id:
            if can_reply:
                await send_ephemeral_reply(interaction, "Start your own test to edit its details.")
            return False
        if self.state == "rolling":
            if can_reply:
                await send_ephemeral_reply(interaction, "Posting your roll… please wait a moment.")
            return False
        if self.finished or self.is_finished():
            if can_reply:
                await send_ephemeral_reply(interaction, self.closed_message())
            return False
        return True

    async def _guard_button(self, interaction: discord.Interaction) -> bool:
        if interaction.response.is_done():
            return not self.finished and self.state == "open" and not self.is_finished()
        return await self.interaction_check(interaction)

    def participant_summary(self, participant: ParticipantDraft, *, opponent: bool = False) -> str:
        if participant.skill_rating is None:
            return (
                "No opponent entered. Add their details, or leave blank to roll only your side."
                if opponent
                else "Click **Your details** to enter your skill rating."
            )
        lines = [f"**{escape_inline(participant.name)}**"]
        if participant.skill_name:
            lines.append(f"Skill: {escape_inline(participant.skill_name)}")
        difficulty = title(participant.difficulty)
        lines.append(f"Rating: **{participant.skill_rating}** | Modifier: **{participant.modifier:+d}**")
        if participant.difficulty in NO_ROLL:
            lines.append(f"Difficulty: **{difficulty}** — no die roll")
        else:
            target = modify_skill_rating(participant.skill_rating, participant.difficulty, participant.modifier)
            lines.append(f"Difficulty: **{difficulty}** | Target: **{target}**")
            if participant.roll is not None:
                lines.append(f"Manual roll: **{participant.roll}** (manual)")
            else:
                lines.append("Roll: random d100")
        if participant.support is not None:
            support = participant.support
            skills = ", ".join(
                f"{escape_inline(support.names[i])} (**{rating}**)"
                if i < len(support.names) and support.names[i]
                else f"**{rating}**"
                for i, rating in enumerate(support.ratings)
            )
            lines.append(f"Support: **{support.kind.value}** with {skills}")
        return "\n".join(lines)

    def summary(self) -> discord.Embed:
        embed = discord.Embed(
            title="Opposed test" if self.opponent is not None else "Tiered test",
            description="Check your details, then press **Roll** to share the result in this channel.",
            colour=discord.Colour.blurple(),
        )
        embed.add_field(
            name="Your details", value=self.participant_summary(self.your)[:EMBED_FIELD_LIMIT], inline=False
        )
        if self.opponent is not None:
            embed.add_field(
                name="Opponent details",
                value=self.participant_summary(self.opponent, opponent=True)[:EMBED_FIELD_LIMIT],
                inline=False,
            )
        comment_block = format_comment(self.comment)
        if comment_block:
            candidate = f"{embed.description}\n\n{comment_block}"
            embed.description = candidate[:4093] + "…" if len(candidate) > 4096 else candidate
        if self.drafts:
            labels = {
                "your": "Your details",
                "opponent": "Opponent details",
                "advanced": "Advanced options",
                "your_support": "Your support",
                "opponent_support": "Opponent support",
            }
            pending = ", ".join(labels.get(key, key) for key in self.drafts)
            candidate = f"{embed.description}\n\nCorrect the saved entries in **{pending}** before rolling."
            embed.description = candidate[:4093] + "…" if len(candidate) > 4096 else candidate
        embed.set_footer(text=SETUP_FOOTER)
        return embed

    async def show_panel(self, interaction: discord.Interaction, error: str | None = None) -> None:
        self.interaction = interaction
        self.channel = _channel_of(interaction)
        self.roll_button.disabled = self.your.skill_rating is None or bool(self.drafts)
        content = error[:2000] if error else None
        kwargs: dict[str, Any] = {
            "content": content,
            "embed": self.summary(),
            "view": self,
            "allowed_mentions": discord.AllowedMentions.none(),
        }
        if self.message is None:
            await interaction.response.send_message(ephemeral=True, **kwargs)
        else:
            await interaction.response.edit_message(**kwargs)
        try:
            self.message = await interaction.original_response()
            msg_id = getattr(self.message, "id", None)
            if isinstance(msg_id, int):
                self.message_id = msg_id
        except (discord.HTTPException, AttributeError, TypeError):
            pass

    @discord.ui.button(label="Your details", style=discord.ButtonStyle.primary, row=0)
    async def edit_your(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard_button(interaction):
            return
        await interaction.response.send_modal(ParticipantModal(self))

    @discord.ui.button(label="Opponent details", style=discord.ButtonStyle.primary, row=0)
    async def edit_opponent(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard_button(interaction):
            return
        if self.opponent is not None:
            await interaction.response.send_modal(ParticipantModal(self, opponent=True))

    @discord.ui.button(label="Advanced options", style=discord.ButtonStyle.secondary, row=0)
    async def edit_advanced(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard_button(interaction):
            return
        await interaction.response.send_modal(AdvancedModal(self))

    @discord.ui.button(label="Your support", style=discord.ButtonStyle.secondary, row=1)
    async def edit_your_support(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard_button(interaction):
            return
        await interaction.response.send_modal(SupportModal(self))

    @discord.ui.button(label="Opponent support", style=discord.ButtonStyle.secondary, row=1)
    async def edit_opponent_support(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard_button(interaction):
            return
        if self.opponent is not None:
            await interaction.response.send_modal(SupportModal(self, opponent=True))

    @discord.ui.button(label="Roll", style=discord.ButtonStyle.success, row=2)
    async def roll_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.submit_roll(interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=2)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard_button(interaction):
            return
        self.state = "cancelled"
        self.close_open_modals()
        self.stop()
        await interaction.response.edit_message(
            content="Test cancelled.", embed=None, view=None, allowed_mentions=discord.AllowedMentions.none()
        )

    async def submit_roll(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.your.skill_rating is None or self.drafts:
            await send_ephemeral_reply(interaction, "Complete or correct your details before rolling.")
            return
        try:
            your_spec = self.your.to_spec(default_name=self.default_names["your"])
            opponent_spec = None
            if self.opponent is not None and self.opponent.skill_rating is not None:
                opponent_spec = self.opponent.to_spec(default_name=self.default_names["opponent"])
        except InvalidSupportError as error:
            # Point the user to the specific support form that needs attention.
            offending = "Your support"
            for label, draft in (("Your support", self.your), ("Opponent support", self.opponent)):
                if (
                    draft is not None
                    and draft.skill_rating is not None
                    and draft.support is not None
                    and support_problem(draft.skill_rating, draft.difficulty, draft.support)
                ):
                    offending = label
                    break
            await self.show_panel(interaction, error=f"{' '.join(error.messages)} Click **{offending}** to correct it.")
            return
        except ValidationError as error:
            await self.show_panel(
                interaction,
                error=f"{' '.join(error.messages)} Check **Your details** or **Advanced options** to correct it.",
            )
            return

        # Set before the first await so double clicks cannot publish two rolls.
        self.state = "rolling"
        self.interaction = interaction
        self.channel = _channel_of(interaction)
        try:
            result_view = RollResultView(your_spec, opponent_spec, self.comment, owner_id=self.owner_id)
            await result_view.send(interaction)
        except Exception:
            self.state = "open"
            raise
        self.state = "finished"
        self.close_open_modals()
        self.stop()
        await edit_message_bot_first(
            message_id=self.message_id,
            channel=self.channel,
            message=self.message,
            interaction=interaction,
            content="Result posted to the channel.",
            embed=None,
            view=None,
        )

    async def on_timeout(self) -> None:
        if self.state == "open" or self.state == "rolling":
            self.state = "expired"
        self.close_open_modals()
        self.stop()
        await edit_message_bot_first(
            message_id=self.message_id,
            channel=self.channel,
            message=self.message,
            interaction=self.interaction,
            content=f"This setup expired. Run `/{self.command_name}` to start again.",
            embed=None,
            view=None,
        )

    async def shutdown_cleanup(self) -> None:
        if self.state == "open":
            self.state = "finished"
        self.close_open_modals(immediate=True)
        self.stop()
        await asyncio.wait_for(
            edit_message_bot_first(
                message_id=self.message_id,
                channel=self.channel,
                message=self.message,
                interaction=self.interaction,
                content="Bot is restarting; this setup has closed.",
                embed=None,
                view=None,
            ),
            timeout=3.0,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any) -> None:
        await report_action_error(interaction, error, default_command=self.command_name, context="Guided setup")


# ---------------------------------------------------------------------------
# Posted result rendering & controls
# ---------------------------------------------------------------------------


def result_colour(success: bool) -> discord.Colour:
    return discord.Colour.green() if success else discord.Colour.red()


def result_embed(
    text: str,
    *,
    colour: discord.Colour | None = None,
    footer: str = RESULT_CONTROLS_FOOTER,
    title_text: str | None = None,
) -> discord.Embed:
    if len(text) > EMBED_DESCRIPTION_LIMIT:
        log.warning(
            "Result text length %s exceeded embed limit %s; truncating defensively.", len(text), EMBED_DESCRIPTION_LIMIT
        )
        text = text[: EMBED_DESCRIPTION_LIMIT - 1] + "…"
    embed = discord.Embed(title=title_text, description=text, colour=colour or discord.Colour.blurple())
    embed.set_footer(text=footer[:2048])
    return embed


def message_kwargs(
    text: str,
    *,
    colour: discord.Colour | None = None,
    footer: str = RESULT_CONTROLS_FOOTER,
    title_text: str | None = "Skill test",
) -> dict[str, Any]:
    """One consistent public result container (embed) so permissions and look never switch mid-channel."""
    return {
        "content": None,
        "embed": result_embed(text, colour=colour, footer=footer, title_text=title_text),
        "allowed_mentions": discord.AllowedMentions.none(),
    }


class _FixedSupportDice:
    """Yields each supporting d100 lazily on first request, then returns the same value on rerolls."""

    def __init__(self, count: int, rng: Rng | None):
        self.count = count
        self.rng = rng
        self.cache: dict[int, int] = {}

    def __iter__(self):
        from rolls import roll_d100

        for i in range(self.count):
            if i not in self.cache:
                self.cache[i] = roll_d100(self.rng)
            yield self.cache[i]


def _coerce_spec(p: ParticipantDraft | ParticipantSpec, default_name: str) -> ParticipantSpec:
    return p if isinstance(p, ParticipantSpec) else p.to_spec(default_name=default_name)


class RollResultView(discord.ui.View):
    """Posted result with actor-bound, one-time Reroll/Flip/Force per side plus utility buttons.

    - Each participant side has one shared allowance: clicking Reroll, Flip, or its Force button
      consumes that side's Reroll, Flip, and Force buttons.
    - Reroll/Flip/Force act on the main d100 only; supporting dice stay fixed.
    - Sides on Automatic or Impossible have no main die of their own to Reroll or Flip, but can
      still Force an opponent with a roll to reroll.
    - Row controls are bound to ParticipantSpec.user_id (the invoker for `your`, or a user who
      claims `opponent` via button or the opponent_user slash option), with server admin override.
    """

    def __init__(
        self,
        your: ParticipantDraft | ParticipantSpec,
        opponent: ParticipantDraft | ParticipantSpec | None = None,
        comment: str = "",
        *,
        owner_id: int | None = None,
        rng: Rng | None = None,
    ):
        # Session-only non-persistent buttons; cleaned up on timeout and graceful shutdown.
        super().__init__(timeout=SETUP_TIMEOUT)
        your_spec = _coerce_spec(your, "You")
        opponent_spec = _coerce_spec(opponent, "Your opponent") if opponent is not None else None
        if your_spec.skill_rating is None or (opponent_spec is not None and opponent_spec.skill_rating is None):
            raise ValueError("RollResultView requires participants with a validated skill rating.")

        self.owner_id = owner_id if owner_id is not None else your_spec.user_id
        bound_your_user = your_spec.user_id if your_spec.user_id is not None else self.owner_id
        your_spec = replace(your_spec, user_id=bound_your_user)

        # Remember configured stats (without materialised dice) for "New roll (same stats)".
        self._stats_your = replace(your_spec, roll=None, roll_source=RollSource.BOT)
        self._stats_opp = (
            replace(opponent_spec, roll=None, roll_source=RollSource.BOT) if opponent_spec is not None else None
        )
        self.rng = rng
        self.your = self._materialise(your_spec)
        self.opponent = self._materialise(opponent_spec) if opponent_spec is not None else None

        self._support_dice = {
            "your": _FixedSupportDice(len(self.your.support.ratings), self.rng) if self.your.support else None,
            "opponent": _FixedSupportDice(len(self.opponent.support.ratings), self.rng)
            if self.opponent is not None and self.opponent.support
            else None,
        }
        self.comment = comment
        self.changes: list[str] = []
        self.interaction: discord.Interaction | None = None
        self.message: Any = None
        self.message_id: int | None = None
        self.channel: object = None
        self._new_roll_times: dict[int, float] = {}
        self._refusal_times: dict[int, float] = {}
        self._row_buttons: dict[int, list[discord.ui.Button]] = {}
        self._display_names = self._compute_display_names()
        self._claim_button: discord.ui.Button | None = None

        sides: list[tuple[int, str, ParticipantSpec]] = [(0, "your", self.your)]
        if self.opponent is not None:
            sides.append((1, "opponent", self.opponent))
        for row, side_key, actor in sides:
            row_buttons: list[discord.ui.Button] = []
            actions: list[tuple[str, str, bool]] = []  # (target_side, action_label, flipped)
            if actor.difficulty not in NO_ROLL:
                actions.append((side_key, "Reroll", False))
                actions.append((side_key, "Flip", True))
            other_key = "opponent" if side_key == "your" else "your"
            other = self.opponent if other_key == "opponent" else self.your
            if other is not None and other.difficulty not in NO_ROLL:
                actions.append((other_key, f"Force {self._display_names[other_key][:20]} to reroll", False))
            for target_side, action_label, flipped in actions:
                label = button_label(f"{self._display_names[side_key][:24]}: {action_label}", limit=80)
                callback = _bind_action(self, row=row, actor_side=side_key, target_side=target_side, flipped=flipped)
                btn = _make_button(label, discord.ButtonStyle.secondary, row, callback)
                self.add_item(btn)
                row_buttons.append(btn)
            if row_buttons:
                self._row_buttons[row] = row_buttons

        # Utility row (always row=2 so Discord row capacity <= 5 is respected).
        if self.opponent is not None and self.opponent.user_id is None:
            claim = _make_button("Claim opponent side", discord.ButtonStyle.success, 2, self.claim_opponent)
            self.add_item(claim)
            self._claim_button = claim

        fresh_btn = _make_button("New roll (same stats)", discord.ButtonStyle.primary, 2, self.roll_new_same_stats)
        self.add_item(fresh_btn)

        setup_btn = _make_button("Open in guided setup", discord.ButtonStyle.secondary, 2, self.open_in_setup)
        self.add_item(setup_btn)

        if self.opponent is None:
            add_opp_btn = _make_button("Add opponent", discord.ButtonStyle.secondary, 2, self.add_opponent)
            self.add_item(add_opp_btn)

        _ACTIVE_VIEWS.add(self)

    def _materialise(self, spec: ParticipantSpec) -> ParticipantSpec:
        from rolls import roll_d100

        if spec.roll is None:
            return replace(spec, roll=roll_d100(self.rng), roll_source=RollSource.BOT)
        return spec

    def _compute_display_names(self) -> dict[str, str]:
        your_name = self.your.name
        opp_name = self.opponent.name if self.opponent is not None else ""
        if self.opponent is not None and your_name.casefold() == opp_name.casefold():
            base = your_name[:20]
            return {"your": f"{base} (you)", "opponent": f"{base} (2)"}
        return {
            "your": your_name[:28],
            "opponent": opp_name[:28] if self.opponent is not None else "Your opponent",
        }

    async def _send_refusal(self, interaction: discord.Interaction, message: str) -> None:
        """Rate-limit ephemeral refusals per user so scripted clicks cannot spam error replies."""
        now = time.monotonic()
        last = self._refusal_times.get(interaction.user.id, 0.0)
        if now - last < REFUSAL_COOLDOWN:
            return
        self._refusal_times[interaction.user.id] = now
        await send_ephemeral_reply(interaction, message)

    def _side_spec(self, side_key: str) -> ParticipantSpec:
        if side_key == "your":
            return self.your
        if side_key == "opponent" and self.opponent is not None:
            return self.opponent
        raise ValueError(f"Unknown side {side_key!r}.")

    def _set_side_spec(self, side_key: str, spec: ParticipantSpec) -> None:
        if side_key == "your":
            self.your = spec
        elif side_key == "opponent":
            self.opponent = spec
        else:
            raise ValueError(f"Unknown side {side_key!r}.")

    def _support_iter(self, side_key: str):
        dice = self._support_dice.get(side_key)
        return iter(dice) if dice is not None else None

    def _can_use_side(self, user: discord.abc.User, side_key: str) -> bool:
        if _is_admin(user):
            return True
        spec = self._side_spec(side_key)
        return spec.user_id is None or user.id == spec.user_id

    def _can_roll_again(self, user: discord.abc.User) -> bool:
        if _is_admin(user):
            return True
        allowed_ids = {
            uid
            for uid in (self.owner_id, self.your.user_id, self.opponent.user_id if self.opponent else None)
            if uid is not None
        }
        return not allowed_ids or user.id in allowed_ids

    def _colour_and_text(self) -> tuple[discord.Colour, str]:
        if self.opponent is None:
            outcome = self._run_single(self.your, "your")
            return result_colour(outcome.success), format_test(outcome)
        out = self._run_opposed()
        if out.winner is None:
            return discord.Colour.blurple(), format_opposed(out)
        colour = discord.Colour.gold() if out.winner.value in ("your", "opponent") else discord.Colour.blurple()
        return colour, format_opposed(out)

    def _run_single(self, spec: ParticipantSpec, side_key: str) -> TestOutcome:
        return perform_test(
            spec.name,
            spec.skill_rating,
            spec.difficulty,
            spec.modifier,
            spec.roll,
            spec.skill_name,
            spec.support,
            self._support_iter(side_key),
            self.rng,
            spec.roll_source,
        )

    def _run_opposed(self) -> OpposedOutcome:
        assert self.opponent is not None
        y, o = self.your, self.opponent
        return resolve_opposed(
            your_skill_rating=y.skill_rating,
            your_difficulty=y.difficulty,
            your_modifier=y.modifier,
            your_roll=y.roll,
            opponent_skill_rating=o.skill_rating,
            opponent_difficulty=o.difficulty,
            opponent_modifier=o.modifier,
            opponent_roll=o.roll,
            your_name=y.name,
            opponent_name=o.name,
            your_skill_name=y.skill_name or None,
            opponent_skill_name=o.skill_name or None,
            your_support=y.support,
            opponent_support=o.support,
            your_support_rolls=self._support_iter("your"),
            opponent_support_rolls=self._support_iter("opponent"),
            your_roll_source=y.roll_source,
            opponent_roll_source=o.roll_source,
            rng=self.rng,
        )

    def result(self) -> str:
        return self._colour_and_text()[1]

    def text(self) -> str:
        result = self.result().rstrip()
        if self.changes:
            return result + "\n\n" + "\n".join(self.changes)
        return result

    def _footer(self) -> str:
        return RESULT_CONTROLS_FOOTER if self._row_buttons else RESULT_ACTIONS_USED_FOOTER

    def _message_kwargs(self) -> dict:
        colour, text = self._colour_and_text()
        full_text = text.rstrip()
        if self.changes:
            full_text += "\n\n" + "\n".join(self.changes)
        title_text = "Tiered test" if self.opponent is None else "Opposed test"
        return message_kwargs(full_text, colour=colour, footer=self._footer(), title_text=title_text)

    async def send(self, interaction: discord.Interaction) -> None:
        self.interaction = interaction
        self.channel = _channel_of(interaction)
        # send_message rejects view=None, so omit the view argument when nothing remains.
        kwargs = self._message_kwargs()
        view_arg: Any = self if self.children else discord.utils.MISSING
        await interaction.response.send_message(**kwargs, view=view_arg)
        try:
            self.message = await interaction.original_response()
            msg_id = getattr(self.message, "id", None)
            if isinstance(msg_id, int):
                self.message_id = msg_id
        except (discord.HTTPException, AttributeError, TypeError):
            pass

    async def change(
        self,
        interaction: discord.Interaction,
        *,
        row: int,
        actor_side: str,
        target_side: str,
        flipped: bool,
    ) -> None:
        if self.is_finished() or not self._row_buttons.get(row):
            # A quick second click can arrive before Discord hides the used buttons.
            label = self._display_names.get(actor_side, "Participant")
            await self._send_refusal(interaction, f"{escape_inline(label)} has already changed this roll.")
            return
        if not self._can_use_side(interaction.user, actor_side):
            label = self._display_names.get(actor_side, "Participant")
            await self._send_refusal(
                interaction,
                f"Only the player bound to {escape_inline(label)} (or a server admin) can use that side's buttons. "
                "An unclaimed opponent side can be claimed with its button first.",
            )
            return

        actor_spec = self._side_spec(actor_side)
        target_spec = self._side_spec(target_side)
        old_spec = target_spec
        old = target_spec.roll
        assert old is not None

        from rolls import flip_roll, roll_d100

        new_roll = flip_roll(old) if flipped else roll_d100(self.rng)
        self._set_side_spec(target_side, replace(target_spec, roll=new_roll, roll_source=RollSource.BOT))

        label = escape_inline(self._display_names.get(actor_side, actor_spec.name))
        if flipped:
            verb = "flipped"
        elif target_side == actor_side:
            verb = "rerolled"
        else:
            verb = f"forced {escape_inline(self._display_names.get(target_side, target_spec.name))} to reroll"
        change_line = f"{label} {verb}: **{old}** → **{new_roll}** (<@{interaction.user.id}>)"
        self.changes.append(change_line)

        buttons = self._row_buttons.pop(row, [])
        for item in buttons:
            self.remove_item(item)
        self.interaction = interaction
        self.channel = _channel_of(interaction) or self.channel
        try:
            kwargs = self._message_kwargs()
            await interaction.response.edit_message(**kwargs, view=self if self.children else None)
        except Exception:
            # Roll back state and buttons so a rejected click can be retried.
            self._set_side_spec(target_side, old_spec)
            self.changes.remove(change_line)
            self._row_buttons[row] = buttons
            for item in buttons:
                self.add_item(item)
            raise

    def _replace_claim_button(self) -> None:
        if self._claim_button is not None:
            self.remove_item(self._claim_button)
            self._claim_button = None

    async def claim_opponent(self, interaction: discord.Interaction) -> None:
        if self.opponent is None:
            await self._send_refusal(interaction, "This result has no opponent side to claim.")
            return
        if (
            self.opponent.user_id is not None
            and self.opponent.user_id != interaction.user.id
            and not _is_admin(interaction.user)
        ):
            await self._send_refusal(interaction, "The opponent side is already claimed by another player.")
            return
        if interaction.response.is_done():
            return
        old_opponent = self.opponent
        old_button = self._claim_button
        self.opponent = replace(self.opponent, user_id=interaction.user.id)
        self._replace_claim_button()
        try:
            await interaction.response.edit_message(**self._message_kwargs(), view=self if self.children else None)
        except Exception:
            self.opponent = old_opponent
            if old_button is not None:
                self.add_item(old_button)
                self._claim_button = old_button
            raise
        self.interaction = interaction
        self.channel = _channel_of(interaction) or self.channel
        with contextlib.suppress(discord.HTTPException):
            await interaction.followup.send("You now control the opponent side's roll buttons.", ephemeral=True)

    async def roll_new_same_stats(self, interaction: discord.Interaction) -> None:
        if not self._can_roll_again(interaction.user):
            await send_ephemeral_reply(
                interaction, "Only the original tester, bound participants, or a server admin can start a repeat roll."
            )
            return
        now = time.monotonic()
        last = self._new_roll_times.get(interaction.user.id, 0.0)
        if now - last < NEW_ROLL_COOLDOWN:
            await send_ephemeral_reply(
                interaction, f"Please wait {NEW_ROLL_COOLDOWN - (now - last):.1f}s before rolling again."
            )
            return
        self._new_roll_times[interaction.user.id] = now

        # Keep an explicitly bound opponent's binding; leave unclaimed opponents open to be claimed.
        opp = self._stats_opp
        fresh = RollResultView(self._stats_your, opp, self.comment, owner_id=self.owner_id, rng=self.rng)
        await fresh.send(interaction)

    async def open_in_setup(self, interaction: discord.Interaction) -> None:
        if interaction.response.is_done():
            return
        your_draft = ParticipantDraft.from_spec(self.your)
        your_draft.user_id = interaction.user.id
        opp_draft = ParticipantDraft.from_spec(self.opponent) if self.opponent is not None else None
        if opp_draft is not None:
            opp_draft.user_id = None
        setup = RollSetupView(owner_id=interaction.user.id, your=your_draft, opponent=opp_draft, comment=self.comment)
        await setup.show_panel(interaction)

    async def add_opponent(self, interaction: discord.Interaction) -> None:
        if self.opponent is not None or interaction.response.is_done():
            return
        your_draft = ParticipantDraft.from_spec(self.your)
        your_draft.user_id = interaction.user.id
        opponent_draft = ParticipantDraft(name="Your opponent")
        setup = RollSetupView(
            owner_id=interaction.user.id, your=your_draft, opponent=opponent_draft, comment=self.comment
        )
        await setup.show_panel(interaction)

    async def on_timeout(self) -> None:
        self.close_controls()
        colour, _text = self._colour_and_text()
        full_text = self.text()
        kwargs = message_kwargs(
            full_text,
            colour=colour,
            footer=RESULT_EXPIRED_FOOTER,
            title_text="Tiered test" if self.opponent is None else "Opposed test",
        )
        edit_kwargs: dict[str, Any] = {**kwargs, "content": None, "view": None}
        await edit_message_bot_first(
            message_id=self.message_id,
            channel=self.channel,
            message=self.message,
            interaction=self.interaction,
            **edit_kwargs,
        )

    def close_controls(self) -> None:
        # stop() first so ViewStore.remove_view sees items in self._children and unregisters them.
        self.stop()
        for item in list(self.children):
            self.remove_item(item)
        self._row_buttons.clear()
        self._claim_button = None

    async def shutdown_cleanup(self) -> None:
        colour, _ = self._colour_and_text()
        full_text = self.text()
        self.close_controls()
        kwargs = message_kwargs(
            full_text, colour=colour, footer="Controls closed (bot restarted). Run /tiered or /opposed for a new test."
        )
        edit_kwargs = {**kwargs, "content": None, "view": None}
        await asyncio.wait_for(
            edit_message_bot_first(
                message_id=self.message_id,
                channel=self.channel,
                message=self.message,
                interaction=self.interaction,
                **edit_kwargs,
            ),
            timeout=3.0,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any) -> None:
        await report_action_error(interaction, error, default_command="tiered", context="Roll result view")


async def close_active_views_and_modals() -> None:
    """Best-effort cleanup on graceful shutdown: stop modals and disable active buttons."""
    for modal in list(_LINGERING_MODALS):
        with contextlib.suppress(Exception):
            modal.stop()

    async def cleanup_view(view: Any) -> None:
        try:
            if hasattr(view, "close_open_modals"):
                view.close_open_modals(immediate=True)
            for modal in list(getattr(view, "open_modals", ())):
                with contextlib.suppress(Exception):
                    modal.stop()
            if hasattr(view, "shutdown_cleanup"):
                await view.shutdown_cleanup()
            else:
                view.stop()
        except Exception as error:
            log.debug("Error cleaning up view on shutdown: %s", error)

    pending = [asyncio.create_task(cleanup_view(v)) for v in list(_ACTIVE_VIEWS)]
    for modal in list(_LINGERING_MODALS):
        with contextlib.suppress(Exception):
            modal.stop()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    _ACTIVE_VIEWS.clear()
    _LINGERING_MODALS.clear()


def _make_button(
    label: str,
    style: discord.ButtonStyle,
    row: int,
    callback: Callable[[discord.Interaction], Any],
) -> discord.ui.Button:
    btn: Any = discord.ui.Button(label=label, style=style, row=row)
    btn.callback = callback
    return btn


def _bind_action(view: RollResultView, *, row: int, actor_side: str, target_side: str, flipped: bool) -> Callable:
    async def callback(interaction: discord.Interaction) -> None:
        await view.change(
            interaction,
            row=row,
            actor_side=actor_side,
            target_side=target_side,
            flipped=flipped,
        )

    return callback
