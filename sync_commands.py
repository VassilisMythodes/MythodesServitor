"""Explicit CLI for synchronising application commands with Discord.

Examples:
    python -m sync_commands --guild 123456789012345678          # dev/staging guild (instant propagation)
    python -m sync_commands --guild 123... --guild 456...       # several guilds
    python -m sync_commands --global                            # global production commands
    python -m sync_commands --guild 123... --dry-run            # show planned changes without syncing

Command sync never runs during normal bot startup. Compare payloads first and skip `tree.sync`
when Discord already has an identical set of commands.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Sequence
from typing import Any

import discord

from bot import create_client

log = logging.getLogger("servitor.sync")

# Fields compared to decide whether a sync is needed (ignore local-only keys).
_IGNORED_DIFF_KEYS = frozenset({"id", "application_id", "version", "default_permission"})


def canonical_payloads(commands: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalise command payloads (excluding Discord-generated IDs) for comparison."""
    cleaned: list[dict[str, Any]] = []
    for command in commands:
        payload = {k: v for k, v in command.items() if k not in _IGNORED_DIFF_KEYS and v is not None}
        if "options" in payload and isinstance(payload["options"], list):
            opts = []
            for opt in payload["options"]:
                o = {k: v for k, v in opt.items() if k != "nsfw" and v is not None}
                opts.append(o)
            payload["options"] = opts
        cleaned.append(payload)
    return sorted(cleaned, key=lambda c: (c.get("type", 1), str(c.get("name", ""))))


def payloads_match(local: Sequence[dict[str, Any]], remote: Sequence[dict[str, Any]]) -> bool:
    return canonical_payloads(local) == canonical_payloads(remote)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Explicitly sync Mythodes Servitor slash commands.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--guild",
        type=int,
        action="append",
        dest="guilds",
        help="Guild ID to sync to (instant updates; recommended for dev/staging). May be repeated.",
    )
    target.add_argument(
        "--global",
        action="store_true",
        dest="global_sync",
        help="Sync global commands (production releases only; propagation can take up to an hour).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and compare payloads and report what would change without calling tree.sync().",
    )
    return parser.parse_args(argv)


async def run_sync(args: argparse.Namespace, token: str) -> int:
    client = create_client()
    try:
        # login() initialises HTTP + setup_hook (which never syncs) without opening a gateway websocket.
        await client.login(token)
        guild_targets: list[discord.Object | None] = (
            [None] if args.global_sync else [discord.Object(id=guild_id) for guild_id in args.guilds]
        )
        exit_code = 0
        for guild in guild_targets:
            label = "global" if guild is None else f"guild {guild.id}"
            try:
                local: list[dict[str, Any]] = [
                    cmd.to_dict(client.tree) for cmd in client.tree.get_commands(guild=guild)
                ]
                remote_objs: list[Any] = list(await client.tree.fetch_commands(guild=guild))
                remote: list[dict[str, Any]] = [cmd.to_dict() for cmd in remote_objs]
                matches = payloads_match(local, remote)
                log.info(
                    "%s: %s local command(s), %s remote command(s), already in sync: %s",
                    label,
                    len(local),
                    len(remote),
                    matches,
                )
                if args.dry_run:
                    local_names = sorted(c.get("name", "?") for c in canonical_payloads(local))
                    remote_names = sorted(c.get("name", "?") for c in canonical_payloads(remote))
                    print(
                        json.dumps({"target": label, "in_sync": matches, "local": local_names, "remote": remote_names})
                    )
                    continue
                if matches:
                    print(f"{label}: already up to date; skipped sync.")
                    continue
                synced = await client.tree.sync(guild=guild)
                print(f"{label}: synced {len(synced)} command(s).")
            except discord.HTTPException as error:
                # Never crash-loop an unrelated process; log and report failure with a non-zero exit code.
                log.error(
                    "Failed to sync commands for %s (status=%s, code=%s): %s",
                    label,
                    getattr(error, "status", "?"),
                    getattr(error, "code", "?"),
                    error,
                )
                exit_code = 1
        return exit_code
    finally:
        await client.close()


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = parse_args(argv)
    try:
        from constants import BOT_TOKEN
    except ImportError:
        print("Missing constants.py with BOT_TOKEN.", file=sys.stderr)
        return 2
    # Optional explicit env override for callers that already set it; constants.py stays supported.
    token = os.environ.get("DISCORD_BOT_TOKEN") or BOT_TOKEN
    return asyncio.run(run_sync(args, token))


if __name__ == "__main__":
    raise SystemExit(main())
