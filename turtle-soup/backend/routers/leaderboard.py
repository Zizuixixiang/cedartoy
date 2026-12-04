import json
import math
import os
import sqlite3
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from auth_utils import current_player
from database import DB_PATH, fetch_all
from utils import SQL_NOW

router = APIRouter(prefix="/leaderboard", tags=["leaderboard"])

ROOT_DIR = Path(__file__).resolve().parents[3]
SESSIONS_DB_PATH = Path(os.getenv("SESSIONS_DB", ROOT_DIR / "data" / "sessions.db"))
VENDOR_SAVES_DIR = ROOT_DIR / "data" / "vendor_saves"
STATS_CACHE_TTL = 60

_stats_cache: dict[str, object] = {"expires_at": 0.0, "data": None}

CODED_PERSONALITY_GAMES = ("lbti", "fwti", "kuma")

SINS_ORDER = ("lust", "gluttony", "greed", "sloth", "wrath", "envy", "pride")
VIRTUES_ORDER = (
    "chastity",
    "temperance",
    "generosity",
    "diligence",
    "patience",
    "kindness",
    "humility",
)
SINS_VIRTUES_PAIRS = {
    "lust_chastity": ("lust", "chastity"),
    "gluttony_temperance": ("gluttony", "temperance"),
    "greed_generosity": ("greed", "generosity"),
    "sloth_diligence": ("sloth", "diligence"),
    "wrath_patience": ("wrath", "patience"),
    "envy_kindness": ("envy", "kindness"),
    "pride_humility": ("pride", "humility"),
}


def _table_count(db_path: Path, table: str, where: str = "") -> int:
    if not db_path.exists():
        return 0
    try:
        with sqlite3.connect(db_path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table,),
            ).fetchone()
            if not exists:
                return 0
            row = conn.execute(f"SELECT COUNT(*) FROM {table} {where}").fetchone()
            return int(row[0] if row else 0)
    except sqlite3.Error:
        return 0


def _ranked_dimension(detail: dict, top_key: str, order: tuple[str, ...]):
    top_dimensions = detail.get(top_key)
    if isinstance(top_dimensions, list) and top_dimensions:
        first = top_dimensions[0]
        if first in order:
            return first

    scores = detail.get("scores")
    if not isinstance(scores, dict):
        return None
    winner = None
    winner_score = None
    for dimension in order:
        try:
            score = float(scores[dimension])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(score):
            continue
        if winner_score is None or score > winner_score:
            winner = dimension
            winner_score = score
    return winner


def _sins_virtues_winners(result_value: object, detail_json: object):
    try:
        detail = json.loads(detail_json or "{}")
    except (TypeError, json.JSONDecodeError):
        detail = {}
    if not isinstance(detail, dict):
        detail = {}

    sin = _ranked_dimension(detail, "top_sins", SINS_ORDER)
    virtue = _ranked_dimension(detail, "top_virtues", VIRTUES_ORDER)
    fallback = SINS_VIRTUES_PAIRS.get(str(result_value))
    if fallback:
        sin = sin or fallback[0]
        virtue = virtue or fallback[1]
    return sin, virtue


@lru_cache(maxsize=4)
def _personality_labels(game):
    # Use the scorer's source data without importing platform engines into soup.
    if game == "twelve_affection":
        profiles = (ROOT_DIR / game / "profiles.md").read_text(encoding="utf-8")
        return {line[2:]: line[2:] for line in profiles.splitlines() if line.startswith("# ")}
    path = ROOT_DIR / "open_personality_tests" / "data" / f"{game}.json"
    spec = json.loads(path.read_text(encoding="utf-8"))
    if game == "lbti":
        return {t["code"]: t["cn"] for t in spec["standard"] + spec["special"]}
    return {code: t["name"] for code, t in spec["types"].items()}


def _affection_category(result_value, raw, types):
    try:
        scores = json.loads(raw)["scores"]
    except (TypeError, ValueError, KeyError, RecursionError):
        return None
    if not types or not isinstance(scores, dict) or scores.keys() != types.keys():
        return None
    if any(type(v) not in (int, float) or not 0 <= v <= 100 for v in scores.values()):
        return None
    best = max(scores.values())
    leaders = [name for name, score in scores.items() if score == best]
    if len(leaders) > 1:
        if result_value != "首位并列" and result_value not in leaders:
            return None
        return "十二系同分" if len(leaders) == len(scores) else "首位并列"
    if result_value in ("前列接近", leaders[0]):
        return leaders[0]
    return None


def _test_result_distributions() -> dict[str, list[dict[str, object]]]:
    games = {
        "mbti": [],
        "enneagram": [],
        "dnd": [],
        "love": [],
        "ecr": [],
        "humanity": [],
        "sins_virtues_sins": [],
        "sins_virtues_virtues": [],
        "bdsmtest": [],
        "twelve_affection": [],
        **{game: [] for game in CODED_PERSONALITY_GAMES},
    }
    category_order = {
        "love": ("A", "B", "C", "D", "E"),
        "ecr": ("secure", "fearful", "preoccupied", "dismissive"),
        "humanity": (
            "certified_carbon",
            "human_flavor",
            "mixed_signal",
            "cyber_infiltration",
            "check_cooling",
        ),
        "sins_virtues_sins": SINS_ORDER,
        "sins_virtues_virtues": VIRTUES_ORDER,
    }
    category_counts = {
        game: {result: 0 for result in results}
        for game, results in category_order.items()
    }
    if not SESSIONS_DB_PATH.exists():
        for game, results in category_order.items():
            games[game] = [{"result": result, "count": 0} for result in results]
        return games
    try:
        with sqlite3.connect(SESSIONS_DB_PATH) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'test_results'"
            ).fetchone()
            if not exists:
                return games
            grouped_games = ("mbti", "enneagram", "dnd", "bdsmtest", *CODED_PERSONALITY_GAMES)
            placeholders = ",".join("?" for _ in grouped_games)
            rows = conn.execute(
                f"""
                SELECT game, result_value, COUNT(*) AS count
                FROM test_results
                WHERE game IN ({placeholders})
                  AND result_value IS NOT NULL
                  AND TRIM(result_value) != ''
                GROUP BY game, result_value
                ORDER BY game ASC, count DESC, result_value ASC
                """, grouped_games,
            ).fetchall()
            scale_rows = conn.execute(
                """
                SELECT game, result_value, result_detail
                FROM test_results
                WHERE game IN ('love', 'ecr', 'humanity', 'sins_virtues', 'twelve_affection')
                """
            ).fetchall()
    except sqlite3.Error:
        for game, results in category_order.items():
            games[game] = [{"result": result, "count": 0} for result in results]
        return games

    labels = {}
    for game in ("twelve_affection", *CODED_PERSONALITY_GAMES):
        try:
            labels[game] = _personality_labels(game)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # A missing catalogue only affects this distribution; retry after the stats TTL.
            labels[game] = {}
    for game, result_value, count in rows:
        if game in CODED_PERSONALITY_GAMES:
            result_value = labels[game].get(result_value)
            if result_value is None:
                continue
        games[game].append({"result": result_value, "count": int(count)})
    affection_counts = Counter()
    for game, result_value, detail_json in scale_rows:
        if game == "twelve_affection":
            category = _affection_category(result_value, detail_json, labels[game])
            if category:
                affection_counts[category] += 1
        elif game == "sins_virtues":
            sin, virtue = _sins_virtues_winners(result_value, detail_json)
            if sin:
                category_counts["sins_virtues_sins"][sin] += 1
            if virtue:
                category_counts["sins_virtues_virtues"][virtue] += 1
        elif game == "love":
            try:
                primary = json.loads(detail_json or "{}").get("primary") or str(result_value).split("+")
            except (TypeError, json.JSONDecodeError):
                primary = str(result_value).split("+")
            for code in dict.fromkeys(primary):
                if code in category_counts["love"]:
                    category_counts["love"][code] += 1
        elif result_value in category_counts.get(game, {}):
            category_counts[game][result_value] += 1
    games["twelve_affection"] = [
        {"result": label, "count": count} for label, count in affection_counts.most_common()
    ]
    for game, results in category_order.items():
        games[game] = [
            {"result": result, "count": category_counts[game][result]}
            for result in results
        ]
    return games


@lru_cache(maxsize=1)
def _scored_research_specs():
    """Only reviewed, enabled scales with numeric result scores; no Deeptalk."""
    shapes = {}
    for path in sorted((ROOT_DIR / "research_scales" / "data").glob("*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        if spec.get("blocked"):
            continue
        options = [item["value"] for item in spec["options"]]
        minimum, maximum = min(options), max(options)
        counts = {key: 0 for key in spec["dimensions"]}
        for item in spec["items"]:
            counts[item["dimension"]] += 1
        dimensions = []
        if spec.get("overall_mean"):
            dimensions.append(("overall", "全量表均分", minimum, maximum))
        for key, label in spec["dimensions"].items():
            factor = counts[key] if spec["aggregation"] == "sum" else 1
            dimensions.append((key, label, minimum * factor, maximum * factor))
        difference = spec.get("mean_difference")
        if difference:
            a = difference["minuend"]
            b = difference["subtrahend"]
            bounds = {key: (lo, hi) for key, _, lo, hi in dimensions}
            dimensions.append((difference["key"], difference["label"],
                               bounds[a][0] - bounds[b][1], bounds[a][1] - bounds[b][0]))
        shapes[spec["game"]] = dimensions
    return shapes


def _scored_research_distributions():
    """Coarse anonymous numeric score bands; never return answers, IDs or raw scores.

    Publish any nonempty valid sample, including AIDep. Count each identity
    once, using its latest valid result across save slots.
    """
    research = _scored_research_specs()
    shapes = dict(research)
    shapes["ipip_big_five"] = [
        (key, label, 10, 50) for key, label in (
            ("E", "外向性"), ("A", "宜人性"), ("C", "尽责性"),
            ("ES", "情绪稳定性"), ("I", "智力／想象力"),
        )
    ]
    empty = lambda: {"status": "empty", "dimensions": []}
    distributions = {game: empty() for game in shapes}
    if not SESSIONS_DB_PATH.exists():
        return distributions
    try:
        with sqlite3.connect(f"file:{SESSIONS_DB_PATH.resolve()}?mode=ro", uri=True, timeout=2) as conn:
            found = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='test_results'").fetchone()
            if not found:
                return distributions
            placeholders = ",".join("?" for _ in research)
            rows = conn.execute(f"""
                SELECT player_id, game, result_detail, completed_at
                FROM test_results
                WHERE (game IN ({placeholders}) AND result_value='research')
                   OR (game='ipip_big_five' AND result_value='五维得分')
                ORDER BY completed_at DESC
            """, list(research)).fetchall()
    except sqlite3.Error:
        return distributions
    valid = {game: [] for game in shapes}
    seen = {game: set() for game in shapes}
    for player_id, game, raw, _ in rows:
        # Account save slots are different sessions, not different people.
        identity = str(player_id)
        parts = identity.split(":")
        if len(parts) == 2 and parts[0].isdigit() and parts[1] in {"2", "3", "4", "5"}:
            identity = parts[0]
        if identity in seen[game]:
            continue
        try:
            detail = json.loads(raw)
            scores = detail["scores"]
            measures = []
            for key, _, lo, hi in shapes[game]:
                number = scores[key]
                if isinstance(number, bool) or not isinstance(number, (float, int)):
                    raise ValueError("invalid score")
                if game == "ipip_big_five" and type(number) is not int:
                    raise ValueError("raw score must be an integer")
                number = float(number)
                if not math.isfinite(number) or number < lo - 1e-8 or number > hi + 1e-8:
                    raise ValueError("score out of range")
                measures.append(max(lo, min(hi, number)))
        except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
            continue
        seen[game].add(identity)
        valid[game].append(measures)
    for game, records in valid.items():
        if not records:
            continue
        sections = []
        for index, (_, label, lo, hi) in enumerate(shapes[game]):
            buckets = [0] * 5
            for measures in records:
                value = measures[index]
                bucket = min(4, max(0, int((value - lo) * 5 / (hi - lo)))) if hi > lo else 0
                buckets[bucket] += 1
            step = (hi - lo) / 5
            if game == "ipip_big_five":
                # Integer raw scores; interior cut points belong to the next bucket.
                cuts = [int(lo + i * step) for i in range(5)] + [hi + 1]
                bands = [f"{start}–{stop - 1}" for start, stop in zip(cuts, cuts[1:])]
            else:
                bands = [f"{lo + i * step:.1f}–{lo + (i + 1) * step:.1f}" for i in range(5)]
            sections.append({"label": label, "buckets": [
                {"result": bands[i], "count": count}
                for i, count in enumerate(buckets)
            ]})
        distributions[game] = {"status": "ready", "sample_size": len(records), "dimensions": sections}
    return distributions


def _vendor_save_counts() -> dict[str, int]:
    counts = {}
    for game in ("arcade", "burger", "fishing", "imitator_td", "leek"):
        save_dir = VENDOR_SAVES_DIR / game
        if not save_dir.exists():
            counts[game] = 0
            continue
        counts[game] = sum(1 for item in save_dir.iterdir() if item.is_dir())
    return counts


def _build_platform_stats() -> dict[str, object]:
    return {
        "cache_ttl_seconds": STATS_CACHE_TTL,
        "generated_at": int(time.time()),
        "save_counts": {
            "eco": _table_count(SESSIONS_DB_PATH, "eco_sessions"),
            "ciyuwu": _table_count(SESSIONS_DB_PATH, "ciyuwu_sessions"),
            **_vendor_save_counts(),
            "turtle_soup_accounts": _table_count(DB_PATH, "toy_users", "WHERE deleted_at IS NULL"),
            "turtle_soup_rooms": _table_count(DB_PATH, "rooms"),
        },
        "test_result_distributions": _test_result_distributions(),
        "research_score_distributions": _scored_research_distributions(),
    }


@router.get("/platform-stats")
async def platform_stats():
    now = time.time()
    cached = _stats_cache.get("data")
    if cached is not None and now < float(_stats_cache.get("expires_at", 0.0)):
        return cached
    data = _build_platform_stats()
    _stats_cache["data"] = data
    _stats_cache["expires_at"] = now + STATS_CACHE_TTL
    return data


@router.get("/{metric}")
async def leaderboard(metric: str, player: dict = Depends(current_player), scope: str = "all"):
    del player
    if scope not in ("all", "today"):
        raise HTTPException(status_code=400, detail="scope must be all or today")
    columns = {
        "games": "game_count",
        "wins": "win_count",
        "asks": "ask_count",
        "yes": "ask_count_y",
        "no": "ask_count_n",
    }
    col = columns.get(metric, "game_count")
    if scope == "today":
        # Stored timestamps and SQL_NOW use local Beijing time. Room participation
        # may precede today: only the room's finish time bounds the games metric.
        if col == "game_count":
            scores = f"""
                SELECT l.player_id, COUNT(DISTINCT r.id) AS score
                FROM rooms r JOIN game_logs l ON l.room_id = r.id
                WHERE r.status = 'finished'
                  AND r.finished_at >= date({SQL_NOW}) || ' 00:00:00'
                  AND r.finished_at <= {SQL_NOW}
                  AND l.type IN ('ask', 'guess')
                GROUP BY l.player_id
            """
        elif col == "win_count":
            scores = f"""
                SELECT winner_id AS player_id, COUNT(*) AS score
                FROM rooms
                WHERE status = 'finished'
                  AND finished_at >= date({SQL_NOW}) || ' 00:00:00'
                  AND finished_at <= {SQL_NOW}
                GROUP BY winner_id
            """
        else:
            judgment = {"ask_count_y": "AND judgment = 'yes'", "ask_count_n": "AND judgment = 'no'"}.get(col, "")
            scores = f"""
                SELECT player_id, COUNT(*) AS score FROM game_logs
                WHERE type = 'ask' {judgment}
                  AND created_at >= date({SQL_NOW}) || ' 00:00:00'
                  AND created_at <= {SQL_NOW}
                GROUP BY player_id
            """
        return await fetch_all(f"""
            SELECT p.id, COALESCE(NULLIF(TRIM(p.username), ''), '玩家' || p.id) AS username,
                   p.is_ai, s.score
            FROM ({scores}) s JOIN players p ON p.id = s.player_id
            WHERE p.is_guest = 0 AND s.score > 0
            ORDER BY s.score DESC, p.id ASC
            LIMIT 20
        """)
    return await fetch_all(
        f"""
        SELECT id, COALESCE(NULLIF(TRIM(username), ''), '玩家' || id) AS username, is_ai, {col} AS score
        FROM players
        WHERE is_guest = 0
          AND {col} > 0
        ORDER BY {col} DESC, id ASC
        LIMIT 20
        """
    )
