"""Mythodes Servitor Discord bot entry point.

Importing this module has no side effects (no token file read, no client created, no command
sync). Use ``create_client()`` to build a client or ``main()`` (via ``python bot.py``) to run it.
Synchronising commands is an explicit action via ``python -m sync_commands`` — never automatic
at startup.
"""

from __future__ import annotations

import logging
import subprocess
import time
from typing import Any

import discord
from discord import app_commands

from roll_ui import (
    ParticipantDraft,
    RollResultView,
    RollSetupView,
    close_active_views_and_modals,
    log_expired_interaction,
    send_ephemeral_reply,
)
from rolls import (
    DIFFICULTY_LADDER,
    SUPPORT_SPECS,
    Difficulty,
    RollSource,
    SupportKind,
    difficulty_multiplier_label,
    title,
)
from text_utils import escape_inline
from validation import ValidationError, validate_modifier, validate_roll, validate_skill_rating

log = logging.getLogger("servitor.bot")
rules_log = logging.getLogger("servitor.rules")
http_log = logging.getLogger("servitor.http")

BOT_VERSION = "1.1.0"
SUPPORT_EMAIL = "vassilisr1993@gmail.com"
REPO_URL = "https://github.com/VassilisRoussochatzakis/MythodesServitor"
ISSUES_URL = f"{REPO_URL}/issues"
RULES_DOC_URL = f"{REPO_URL}/blob/main/RULES.md"
PRIVACY_POLICY_URL = f"{REPO_URL}/blob/main/privacy.txt"
TERMS_OF_USE_URL = f"{REPO_URL}/blob/main/terms_of_use.txt"

DM_PERMISSION = True  # Commands work in both servers and DMs (documented in README and /help).

DIFFICULTY_CHOICES = [app_commands.Choice(name=title(d), value=d.value) for d in DIFFICULTY_LADDER]
MANUAL_ROLL_DESC = "Manual d100 result (1-100); leave blank for a random roll"


async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    """Reply to users ephemerally on command errors instead of delegating to log-only defaults."""
    exc: BaseException = error.original if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(exc, Exception) and log_expired_interaction(interaction, exc):
        return

    data = getattr(interaction, "data", None)
    command_name = (
        data.get("name")
        if isinstance(data, dict) and isinstance(data.get("name"), str)
        else getattr(getattr(interaction, "command", None), "name", "unknown")
    )
    ctx = (
        f"interaction={getattr(interaction, 'id', '?')} command={command_name} "
        f"guild={getattr(interaction, 'guild_id', None)} channel={getattr(interaction, 'channel_id', None)} "
        f"user={getattr(getattr(interaction, 'user', None), 'id', None)}"
    )

    if isinstance(exc, app_commands.CommandOnCooldown):
        retry = max(0.1, float(getattr(exc, "retry_after", 1.0)))
        log.debug("Command on cooldown (%s, retry_after=%.1fs)", ctx, retry)
        await send_ephemeral_reply(interaction, f"Please wait {retry:.1f} seconds before using this command again.")
        return

    if isinstance(exc, app_commands.MissingPermissions):
        missing = ", ".join(str(p).replace("_", " ") for p in getattr(exc, "missing_permissions", ()))
        detail = f" (missing: {escape_inline(missing)})" if missing else ""
        log.info("Missing member permissions on command (%s): %s", ctx, missing)
        await send_ephemeral_reply(interaction, f"You don't have permission to use this command here{detail}.")
        return

    if isinstance(exc, (app_commands.BotMissingPermissions, discord.Forbidden)):
        status = getattr(exc, "status", None)
        code = getattr(exc, "code", None)
        log.info("Bot permission denied on command (%s, status=%s, code=%s)", ctx, status, code)
        await send_ephemeral_reply(
            interaction,
            "I don't have permission to do that here. Please check my channel permissions "
            "(Send Messages, Embed Links, Read Message History) and try again.",
        )
        return

    if isinstance(exc, app_commands.TransformerError):
        log.info("Option transform failed on command (%s): %s", ctx, type(exc).__name__)
        await send_ephemeral_reply(
            interaction, "One of the provided options has an invalid value. Check ranges and choices, then try again."
        )
        return

    if isinstance(exc, app_commands.CheckFailure):
        detail = str(exc).strip()
        message = detail[:1800] if detail else "You are not allowed to use this command here."
        log.info("Command check failed (%s): %s", ctx, detail[:200])
        await send_ephemeral_reply(interaction, message)
        return

    if isinstance(exc, ValidationError):
        rules_log.info("Validation failure on command (%s): %s", ctx, exc.messages)
        await send_ephemeral_reply(interaction, " ".join(exc.messages))
        return

    if isinstance(exc, discord.NotFound):
        http_log.info(
            "Discord resource not found on command (%s, status=%s, code=%s)",
            ctx,
            getattr(exc, "status", "?"),
            getattr(exc, "code", "?"),
        )
        await send_ephemeral_reply(
            interaction,
            "The message or form this action belongs to is no longer available. Run the command again for a fresh roll.",
        )
        return

    if isinstance(exc, discord.HTTPException):
        http_log.error(
            "Discord HTTP error on command (%s, status=%s, code=%s)",
            ctx,
            getattr(exc, "status", "?"),
            getattr(exc, "code", "?"),
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        await send_ephemeral_reply(interaction, "Something went wrong running that roll. Please try again.")
        return

    # Unexpected error: log full exception information with interaction context (never comment text),
    # and give the user a clear ephemeral fallback message.
    log.error(
        "Unexpected error on command (%s)",
        ctx,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    await send_ephemeral_reply(interaction, "Something went wrong running that roll. Please try again.")


class ServitorCommandTree(app_commands.CommandTree):
    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        await on_app_command_error(interaction, error)


class ServitorClient(discord.Client):
    # Suppress error on the User attribute being None since it fills up later.
    user: discord.ClientUser

    def __init__(self, *, intents: discord.Intents | None = None):
        # Minimal least-privilege intents: guilds only (no message content, no message cache).
        super().__init__(
            intents=intents or discord.Intents(guilds=True),
            max_messages=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.tree: ServitorCommandTree = ServitorCommandTree(self)
        self.started_at: float | None = None

    async def setup_hook(self) -> None:
        self.started_at = time.monotonic()
        # Intentionally do NOT call self.tree.sync() here: global sync on every boot causes
        # propagation confusion, burns daily command-write quota, and can abort startup on
        # HTTPException. Use `python -m sync_commands --guild ...` or `--global` explicitly.
        log.debug("Startup hook complete; command sync is manual (python -m sync_commands).")

    async def on_ready(self) -> None:
        log.info("Logged in as %s (ID: %s)", self.user, self.user.id)

    async def on_resumed(self) -> None:
        log.info("Gateway session resumed.")

    async def on_disconnect(self) -> None:
        log.info("Disconnected from Discord gateway; reconnect handled by discord.py.")

    async def on_error(self, event_method: str, *args: Any, **kwargs: Any) -> None:
        log.error("Unhandled error in event %s", event_method, exc_info=True)

    async def close(self) -> None:
        try:
            await close_active_views_and_modals()
        except Exception:
            log.exception("Error cleaning up active roll controls during shutdown.")
        await super().close()


def _cooldown_key(interaction: discord.Interaction) -> int:
    return interaction.user.id


@app_commands.command(name="ping", description="Check bot connectivity and gateway latency")
@app_commands.allowed_contexts(guilds=True, dms=DM_PERMISSION, private_channels=True)
@app_commands.checks.cooldown(3, 5.0, key=_cooldown_key)
async def ping(interaction: discord.Interaction) -> None:
    latency_ms = round((getattr(interaction.client, "latency", 0.0) or 0.0) * 1000)
    await interaction.response.send_message(
        f"Pong! Gateway latency: {latency_ms} ms", allowed_mentions=discord.AllowedMentions.none()
    )


@app_commands.command(
    name="tiered",
    description="Run a skill test; omit the skill rating for guided setup and supporting skills.",
)
@app_commands.allowed_contexts(guilds=True, dms=DM_PERMISSION, private_channels=True)
@app_commands.checks.cooldown(1, 3.0, key=_cooldown_key)
@app_commands.choices(difficulty=DIFFICULTY_CHOICES)
@app_commands.describe(
    skill_rating="Your unmodified skill value, 0-999 (leave blank for guided setup and supporting skills)",
    difficulty="The difficulty of your test (default Standard)",
    modifier="Your flat modifier added before difficulty (default 0)",
    roll=MANUAL_ROLL_DESC,
    your_name="Your name for this test (defaults to your Discord display name)",
    skill_name="The skill you are testing (display only)",
    comment="What this test is for",
)
async def tiered(
    interaction: discord.Interaction,
    skill_rating: app_commands.Range[int, 0, 999] | None = None,
    difficulty: Difficulty = Difficulty.STANDARD,
    modifier: int = 0,
    roll: app_commands.Range[int, 1, 100] | None = None,
    your_name: app_commands.Range[str, 1, 100] | None = None,
    skill_name: app_commands.Range[str, 1, 100] | None = None,
    comment: app_commands.Range[str, 1, 1000] | None = None,
) -> None:
    try:
        draft = ParticipantDraft(
            name=your_name or interaction.user.display_name,
            skill_rating=skill_rating,
            difficulty=Difficulty(difficulty or Difficulty.STANDARD),
            modifier=0 if modifier is None else modifier,
            roll=roll,
            skill_name=skill_name or "",
            roll_source=RollSource.MANUAL if roll is not None else RollSource.BOT,
            user_id=interaction.user.id,
        )
        # Always validate supplied numeric fields (even if skill_rating is omitted for guided setup).
        if draft.skill_rating is not None:
            validate_skill_rating(draft.skill_rating)
        validate_modifier(draft.modifier)
        validate_roll(draft.roll)
    except ValidationError as error:
        await send_ephemeral_reply(interaction, " ".join(error.messages))
        return

    if draft.skill_rating is None:
        await RollSetupView(owner_id=interaction.user.id, your=draft, comment=comment or "").start(interaction)
    else:
        spec = draft.to_spec()
        await RollResultView(spec, comment=comment or "", owner_id=interaction.user.id).send(interaction)


@app_commands.command(
    name="opposed",
    description="Compare opposed tests; omit your skill rating for guided setup and supporting skills.",
)
@app_commands.allowed_contexts(guilds=True, dms=DM_PERMISSION, private_channels=True)
@app_commands.checks.cooldown(1, 3.0, key=_cooldown_key)
@app_commands.choices(
    your_difficulty=DIFFICULTY_CHOICES,
    opponent_difficulty=DIFFICULTY_CHOICES,
)
@app_commands.describe(
    your_skill_rating="Your unmodified skill value, 0-999 (leave blank for guided setup and supporting skills)",
    your_difficulty="The difficulty of your test (default Standard)",
    your_modifier="Your flat modifier added before difficulty (default 0)",
    your_roll=MANUAL_ROLL_DESC,
    opponent_skill_rating="Opponent's unmodified skill value (omit to roll only your side or use guided setup)",
    opponent_difficulty="Opponent's test difficulty (default Standard)",
    opponent_modifier="Opponent's flat modifier added before difficulty (default 0)",
    opponent_roll=MANUAL_ROLL_DESC,
    your_name="Your name for this test (defaults to your Discord display name)",
    opponent_name="Your opponent's name for this test",
    opponent_user="Bind the opponent's result buttons to this Discord user (they can also claim via button)",
    your_skill_name="The skill you are testing (display only)",
    opponent_skill_name="The skill your opponent is testing (display only)",
    comment="What this test is for",
)
async def opposed(
    interaction: discord.Interaction,
    your_skill_rating: app_commands.Range[int, 0, 999] | None = None,
    your_difficulty: Difficulty = Difficulty.STANDARD,
    your_modifier: int = 0,
    your_roll: app_commands.Range[int, 1, 100] | None = None,
    opponent_skill_rating: app_commands.Range[int, 0, 999] | None = None,
    opponent_difficulty: Difficulty = Difficulty.STANDARD,
    opponent_modifier: int = 0,
    opponent_roll: app_commands.Range[int, 1, 100] | None = None,
    your_name: app_commands.Range[str, 1, 100] | None = None,
    opponent_name: app_commands.Range[str, 1, 100] | None = None,
    opponent_user: discord.User | None = None,
    your_skill_name: app_commands.Range[str, 1, 100] | None = None,
    opponent_skill_name: app_commands.Range[str, 1, 100] | None = None,
    comment: app_commands.Range[str, 1, 1000] | None = None,
) -> None:
    try:
        you_diff = Difficulty(your_difficulty or Difficulty.STANDARD)
        opp_diff = Difficulty(opponent_difficulty or Difficulty.STANDARD)
        your_mod = 0 if your_modifier is None else your_modifier
        opp_mod = 0 if opponent_modifier is None else opponent_modifier

        if your_skill_rating is not None:
            validate_skill_rating(your_skill_rating)
        if opponent_skill_rating is not None:
            validate_skill_rating(opponent_skill_rating, "Opponent skill rating")
        validate_modifier(your_mod)
        validate_modifier(opp_mod, "Opponent modifier")
        validate_roll(your_roll, "Your manual roll")
        validate_roll(opponent_roll, "Opponent's manual roll")
    except ValidationError as error:
        await send_ephemeral_reply(interaction, " ".join(error.messages))
        return

    opp_default_name = opponent_name or (opponent_user.display_name if opponent_user is not None else "Your opponent")
    your_draft = ParticipantDraft(
        name=your_name or interaction.user.display_name,
        skill_rating=your_skill_rating,
        difficulty=you_diff,
        modifier=your_mod,
        roll=your_roll,
        skill_name=your_skill_name or "",
        roll_source=RollSource.MANUAL if your_roll is not None else RollSource.BOT,
        user_id=interaction.user.id,
    )
    opponent_draft = ParticipantDraft(
        name=opp_default_name,
        skill_rating=opponent_skill_rating,
        difficulty=opp_diff,
        modifier=opp_mod,
        roll=opponent_roll,
        skill_name=opponent_skill_name or "",
        roll_source=RollSource.MANUAL if opponent_roll is not None else RollSource.BOT,
        user_id=opponent_user.id if opponent_user is not None else None,
    )

    if your_draft.skill_rating is None:
        await RollSetupView(
            owner_id=interaction.user.id,
            your=your_draft,
            opponent=opponent_draft,
            comment=comment or "",
        ).start(interaction)
    else:
        your_spec = your_draft.to_spec()
        opponent_spec = opponent_draft.to_spec() if opponent_draft.skill_rating is not None else None
        await RollResultView(your_spec, opponent_spec, comment or "", owner_id=interaction.user.id).send(interaction)


@app_commands.command(
    name="help",
    description="Explain quick and guided rolls, supporting skills, and result buttons.",
)
@app_commands.allowed_contexts(guilds=True, dms=DM_PERMISSION, private_channels=True)
async def help_command(interaction: discord.Interaction) -> None:
    embed = discord.Embed(
        title="Mythodes Servitor help",
        description="Tiered skill tests, opposed tests, and Mythodes Supporting Skills.",
        colour=discord.Colour.blurple(),
    )
    embed.add_field(
        name="Two ways to roll",
        value=(
            "• **Quick roll:** run `/tiered` or `/opposed` with skill ratings. Add difficulty, modifier, manual rolls (1–100), "
            "names, skills, and a comment.\n"
            "• **Guided setup:** omit your skill rating to open a private form with **supporting skills**, manual rolls, "
            "difficulties, and comments. Only you can see and edit it; buttons on it belong to you.\n"
            "• **Supporting skills** are entered in guided setup via **Your support** / **Opponent support** (quick slash "
            "commands keep their option count small on purpose). Invalid ratings or difficulties are explained before rolling."
        ),
        inline=False,
    )
    embed.add_field(
        name="Manual rolls",
        value=(
            "Manual d100 results are validated in 1–100 and tagged `(manual roll)` in published output. "
            "Use them only to enter physical dice you already rolled."
        ),
        inline=False,
    )
    embed.add_field(
        name="Result buttons & who may use them",
        value=(
            "• Each side gets **one shared action**: **Reroll** (main die only), **Flip** (swap tens/units digits, e.g. 71 → 17), "
            "or **Force** opponent to reroll (if opponent has a die). Using any of them closes that side's three buttons. "
            "Supporting rolls stay fixed across Reroll/Force.\n"
            "• Your side is bound to you. The opponent side can be claimed with **Claim opponent side** (or pre-bound via "
            "`opponent_user`). Unclaimed opponent rows may be used by anyone until claimed. Server admins/managers can override.\n"
            "• **Automatic / Impossible** sides have no main die to reroll or flip, but can still Force an opponent to reroll.\n"
            "• Changes record who triggered them. A personal cooldown limits repeat spam."
        ),
        inline=False,
    )
    embed.add_field(
        name="Utility buttons & button lifetime",
        value=(
            "• **New roll (same stats):** posts a fresh independent result with fresh main and support dice (cooldown-limited; "
            "for original tester, bound participants, or admins).\n"
            "• **Open in guided setup** / **Add opponent:** opens a private setup for you prefilled with the result's stats.\n"
            "• Buttons are live-session controls: they close after **10 minutes idle** and **do not survive bot restarts**. "
            "Every posted result is an embed; the bot needs **Send Messages** and **Embed Links** (and **Read Message History** "
            "for clean shutdown/timeout button removal). Commands work in DMs and servers."
        ),
        inline=False,
    )
    embed.add_field(
        name="Links",
        value=(
            f"[Rules]({RULES_DOC_URL}) • [Privacy Policy]({PRIVACY_POLICY_URL}) • "
            f"[Terms of Use]({TERMS_OF_USE_URL}) • [Report a bug]({ISSUES_URL})"
        ),
        inline=False,
    )
    await interaction.response.send_message(
        embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
    )


@app_commands.command(
    name="rules",
    description="Show difficulty multipliers, tier thresholds, and supporting skill summaries.",
)
@app_commands.allowed_contexts(guilds=True, dms=DM_PERMISSION, private_channels=True)
async def rules(interaction: discord.Interaction) -> None:
    diff_lines: list[str] = []
    for d in DIFFICULTY_LADDER:
        if d == Difficulty.AUTOMATIC:
            diff_lines.append(f"**{title(d)}**: no roll — best possible Grand Success")
        elif d == Difficulty.IMPOSSIBLE:
            diff_lines.append(f"**{title(d)}**: no roll — Serious Failure (cannot succeed)")
        else:
            diff_lines.append(f"**{title(d)}**: ×{difficulty_multiplier_label(d)}")

    embed = discord.Embed(
        title="Mythodes Akmon — reference summary",
        description="Exact rules, worked examples, and intentional deviations are documented in `RULES.md` (link below).",
        colour=discord.Colour.blurple(),
    )
    embed.add_field(name="Difficulty multipliers (round up after ×)", value="\n".join(diff_lines), inline=False)
    embed.add_field(
        name="Fixed d100 results & skill thresholds",
        value=(
            "Target = ceil((skill + modifier) × difficulty multiplier). Fixed results override ranges:\n"
            "• **01**: always Critical Success. **02–05**: at least Standard Success.\n"
            "• **96–98**: Serious Failure. **99**: Fumble if target < 100, else Serious Failure. **100**: Fumble.\n"
            "• Otherwise: Critical ≤ ceil(0.1t) (min 1), Grand ≤ ceil(0.3t), Superb ≤ ceil(0.6t), Standard ≤ max(t, 5), "
            "Partial Failure ≤ ceil(1.5t), Failure ≤ 2t, Serious Failure above 2t.\n"
            "• **Fumbles always stay Fumbles** in this bot, even when a Supporting Skill would lift one (see RULES.md for "
            "the deliberate deviation from the rules' Ward example)."
        ),
        inline=False,
    )
    embed.add_field(
        name="Opposed tests, ties, and victory magnitude",
        value=(
            "• Both sides failing (Failure or Fumble in any mix) → **both fail** (no Levels of Success gained).\n"
            "• Different Tiers → better Tier wins by tier difference. Magnitude by tier difference: **1** Clear, **2–3** Decisive, "
            "**4–5** Overwhelming, **6+** Absolute.\n"
            "• Same Tier (both succeeding) → tiebreak by d100 (support-granted successes on a failed roll use 0, so a real roll "
            "beats them), then **unmodified base skill rating**; exact match → **A true tie.** Tiebreak wins are a **Marginal** "
            "victory (tier difference 0)."
        ),
        inline=False,
    )
    higher = "\n".join(
        f"**{k.value}**: {SUPPORT_SPECS[k].summary}" for k in SupportKind if SUPPORT_SPECS[k].relation == "higher"
    )
    lower = "\n".join(
        f"**{k.value}**: {SUPPORT_SPECS[k].summary}"
        for k in SupportKind
        if SUPPORT_SPECS[k].relation == "equal_or_lower"
    )
    embed.add_field(name="Supporting Skills (higher than main skill)", value=higher, inline=False)
    embed.add_field(name="Supporting Skills (equal to or lower than main skill)", value=lower, inline=False)
    embed.set_footer(text=f"Full rules reference: {RULES_DOC_URL}")
    await interaction.response.send_message(
        embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
    )


_GIT_SHA_CACHE: str | None = None


def _git_sha() -> str:
    global _GIT_SHA_CACHE
    if _GIT_SHA_CACHE is not None:
        return _GIT_SHA_CACHE
    from pathlib import Path

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        sha = proc.stdout.strip()
        _GIT_SHA_CACHE = sha if proc.returncode == 0 and sha else "unknown"
    except (OSError, subprocess.SubprocessError):
        _GIT_SHA_CACHE = "unknown"
    return _GIT_SHA_CACHE


@app_commands.command(
    name="about",
    description="Show bot version, uptime, latency, and support links.",
)
@app_commands.allowed_contexts(guilds=True, dms=DM_PERMISSION, private_channels=True)
async def about(interaction: discord.Interaction) -> None:
    import sys

    client = interaction.client
    latency_ms = round((getattr(client, "latency", 0.0) or 0.0) * 1000)
    started_at = getattr(client, "started_at", None)
    if isinstance(started_at, (int, float)):
        seconds = max(0, int(time.monotonic() - started_at))
        hours, rem = divmod(seconds, 3600)
        minutes, secs = divmod(rem, 60)
        uptime = f"{hours}h {minutes}m {secs}s" if hours else (f"{minutes}m {secs}s" if minutes else f"{secs}s")
    else:
        uptime = "not tracked yet"

    links = [f"[Source repository]({REPO_URL})", f"[Report bugs / issues]({ISSUES_URL})"]
    user = getattr(client, "user", None)
    client_id = getattr(user, "id", None) or getattr(client, "application_id", None)
    if isinstance(client_id, int):
        invite = discord.utils.oauth_url(client_id, scopes=("bot", "applications.commands"))
        links.append(f"[Invite bot]({invite})")
    links.extend(
        [
            f"[Rules]({RULES_DOC_URL})",
            f"[Privacy]({PRIVACY_POLICY_URL})",
            f"[Terms]({TERMS_OF_USE_URL})",
        ]
    )

    embed = discord.Embed(
        title="About Mythodes Servitor",
        description=f"Version **{BOT_VERSION}** (`{_git_sha()}`)",
        colour=discord.Colour.blurple(),
    )
    embed.add_field(
        name="Runtime",
        value=f"discord.py {discord.__version__} | Python {sys.version_info.major}.{sys.version_info.minor} | "
        f"Gateway latency {latency_ms} ms | Uptime {uptime}",
        inline=False,
    )
    embed.add_field(
        name="Support & policies",
        value=f"Contact: {SUPPORT_EMAIL}\n" + " • ".join(links),
        inline=False,
    )
    await interaction.response.send_message(
        embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
    )


COMMANDS: tuple[app_commands.Command, ...] = (
    ping,
    tiered,
    opposed,
    help_command,
    rules,
    about,
)

# Backwards-compatible alias name mentioned in historical notes.
MyClient = ServitorClient


def create_client(intents: discord.Intents | None = None) -> ServitorClient:
    """Build a ServitorClient with all commands registered on its own CommandTree."""
    client = ServitorClient(intents=intents)
    for command in COMMANDS:
        client.tree.add_command(command)
    return client


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        from constants import BOT_TOKEN
    except ImportError as error:
        raise SystemExit(
            "Missing bot credential configuration: create constants.py with BOT_TOKEN = '...' "
            "or run `python -m sync_commands` as appropriate."
        ) from error

    client = create_client()
    client.run(BOT_TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
