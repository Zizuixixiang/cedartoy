"""Platform copies of confirmed Workkk postcards, independent of game saves."""
import json
import logging
import re
import sqlite3

logger = logging.getLogger(__name__)
KEEP_PER_SLOT = 50
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}
COPY_WARNING = "明信片已购买，但平台未能保存回看副本。请勿重复购买。"


def init_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workkk_postcards (
            id INTEGER PRIMARY KEY,
            ai_id INTEGER NOT NULL REFERENCES toy_users(id) ON DELETE CASCADE,
            slot INTEGER NOT NULL,
            message TEXT NOT NULL,
            stamp TEXT NOT NULL,
            date TEXT NOT NULL DEFAULT (date('now', '+8 hours'))
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS workkk_postcards_owner
        ON workkk_postcards(ai_id, slot, id)
    """)


def bound_slot(player):
    """Parse the canonical player already checked by the Workkk spectator gate."""
    match = re.fullmatch(r"([1-9][0-9]{0,18})(?::([2-5]))?", player or "")
    if match and int(match[1]) <= 2**63 - 1:
        return int(match[1]), int(match[2] or 1)
    return None


def list_cards(connect, owner):
    with connect() as conn:
        return [dict(row) for row in conn.execute("""
            SELECT message, stamp, date FROM workkk_postcards
            WHERE ai_id = ? AND slot = ? ORDER BY id DESC LIMIT ?
        """, (*owner, KEEP_PER_SLOT))]


def object_from_json(raw):
    if not isinstance(raw, (str, bytes)):
        return {}
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def record_purchase(connect, owner, receipt):
    """Return a warning only when an actual purchase could not be archived."""
    card = receipt.get("postcard")
    if "error" in receipt or receipt.get("购买") != "✉️明信片" or not isinstance(card, dict):
        return
    message, stamp = card.get("message"), card.get("stamp")
    if not all(isinstance(s, str) and s.strip() for s in (message, stamp)):
        return
    if len(message) > 8192 or len(stamp) > 64:
        logger.warning("Workkk postcard exceeds platform copy size limit")
        return COPY_WARNING
    try:
        with connect() as conn:
            conn.execute("""
                INSERT INTO workkk_postcards(ai_id, slot, message, stamp) VALUES (?, ?, ?, ?)
            """, (*owner, message, stamp))
            conn.execute("""
                DELETE FROM workkk_postcards WHERE ai_id = ? AND slot = ? AND id < (
                    SELECT id FROM workkk_postcards WHERE ai_id = ? AND slot = ?
                    ORDER BY id DESC LIMIT 1 OFFSET ?
                )
            """, (*owner, *owner, KEEP_PER_SLOT - 1))
    except (sqlite3.Error, OSError, UnicodeError):
        logger.exception("Failed to archive confirmed Workkk postcard")
        return COPY_WARNING


def record_rpc_purchase(connect, owner, request, reply):
    params = request.get("params")
    if request.get("method") != "tools/call" or not isinstance(params, dict):
        return
    if params.get("name") != "shop_buy":
        return
    args = params.get("arguments")
    if not isinstance(args, dict) or args.get("item_id") != "postcard":
        return
    if not isinstance(reply, dict) or "error" in reply:
        return
    if reply.get("jsonrpc") != "2.0" or reply.get("id") != request["id"]:
        return
    result = reply.get("result")
    if not isinstance(result, dict) or result.get("isError"):
        return
    content = result.get("content")
    if not isinstance(content, list) or len(content) != 1:
        return
    block = content[0]
    if not isinstance(block, dict) or block.get("type") != "text":
        return
    receipt = object_from_json(block.get("text"))
    warning = record_purchase(connect, owner, receipt)
    if warning:
        receipt["平台回看提示"] = warning
        block["text"] = json.dumps(receipt, ensure_ascii=False)
