"""Public game endpoints and MCP share committed-action and final judge accounting."""
import asyncio
from functools import wraps
import logging
import os
from pathlib import Path
import sqlite3
import sys
import time

import database
from room_access import verified_account

# The independent soup process starts with its backend directory on sys.path.
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))
import game_activity
from cedar_backend.statistics_games import judge_sample


async def activity(player, action):
    try:
        sessions = os.getenv("SESSIONS_DB")
        if not sessions:
            if Path(database.DB_PATH).resolve() != ROOT/"turtle-soup/backend/turtle_soup.db":
                return
            sessions = ROOT/"data/sessions.db"
        account = await verified_account(player)
        if account:
            await asyncio.to_thread(game_activity.record, sessions,
                                    "turtle_soup",action,account,{"ok":True})
    except (sqlite3.Error,OSError):
        logging.getLogger(__name__).warning("Soup activity could not be recorded")


def measure_judge(fn):
    @wraps(fn)
    async def measured(*args,**kwargs):
        started = time.monotonic()
        ok = False
        remote = True
        try:
            result = await fn(*args,**kwargs)
            # Short question-like guesses are rejected locally before inference.
            remote = not ("raw_response" in result and result["raw_response"] is None
                          and result.get("request_messages") is None and not result.get("error"))
            ok = not result.get("error") and not result.get("content_override")
            return result
        except asyncio.CancelledError:
            remote = False
            raise
        finally:
            path = getattr(database, "DB_PATH", None)
            if remote and path is not None:
                elapsed = round((time.monotonic()-started)*1000)
                try:
                    await asyncio.to_thread(judge_sample,path,ok,elapsed)
                except (OSError,sqlite3.Error):
                    logging.getLogger(__name__).warning("Soup judge accounting unavailable")
    return measured
