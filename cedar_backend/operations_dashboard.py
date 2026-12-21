"""Range and aggregate-only CSV formats used by the administrator's dashboard."""

import csv
import io
import re
import sqlite3
from datetime import date, datetime, time, timedelta

import admin_dashboard as legacy
from . import operations_statistics

SECTIONS = {"overview": "总站概览", "games": "游戏统计", "tech": "技术监控"}
RANGES = {**legacy.RANGE_LABELS, "7d": "近7天", "30d": "近30天", "month": "本月",
          "all": "全部", "custom": "自定义日期"}


def _calendar_date(raw):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        raise ValueError("请选择完整的开始与结束日期")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValueError("日期无效") from None


def report_window(params, now=None):
    """Return a half-open UTC epoch interval with Beijing calendar boundaries."""
    now = (now or datetime.now(legacy.SHANGHAI)).astimezone(legacy.SHANGHAI)
    end = now.replace(second=0, microsecond=0)
    key = params.get("range", ["7d"])[0]
    if key not in RANGES:
        raise ValueError("统计范围无效")
    if key in legacy.RANGE_DURATIONS:
        start = end - legacy.RANGE_DURATIONS[key]
    elif key == "all":
        return 0, int(end.timestamp()), RANGES[key]
    else:
        first = end.date()
        if key == "month":
            first = first.replace(day=1)
        elif key == "custom":
            first = _calendar_date(params.get("start", [""])[0])
            last = _calendar_date(params.get("end", [""])[0])
            if first > last or last > now.date() or first.year < 1970:
                raise ValueError("开始日期应早于或等于结束日期，结束日期不可晚于今天")
            if last < now.date():
                end = datetime.combine(last + timedelta(days=1), time.min, legacy.SHANGHAI)
        else:
            first -= timedelta(days=int(key[:-1]) - 1)
        start = datetime.combine(first, time.min, legacy.SHANGHAI)
    return int(start.timestamp()), int(end.timestamp()), RANGES[key]


def read_report(path, params, catalog_provider):
    section = params.get("section", ["overview"])[0]
    game = params.get("game", [None])[0]
    if section not in SECTIONS:
        raise ValueError("运营子页无效")
    if game is not None and (section != "games" or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", game)):
        raise ValueError("游戏参数无效")
    grain = params.get("grain", [None])[0]
    if grain not in (None, "day", "month"):
        raise ValueError("汇总粒度无效")
    start, end, label = report_window(params)
    try:
        data = operations_statistics.report(path, section, start, end, game=game, granularity=grain)
    except ValueError as exc:
        # Parameters have already been validated. A version mismatch or invalid
        # persisted value is a report availability failure.
        raise sqlite3.DatabaseError("统计库暂不可用") from exc
    data.update(section=section, game=game, range={"label": label, "start": start, "end": end},
                generated_at=datetime.now(legacy.UTC).isoformat(timespec="seconds"))
    if section == "games" and not game:
        names = {row["game"]: row["name"] for row in catalog_provider() if row["game"] != "attribute"}
        if not any(row["game"] == "deeptalk" for row in data["games"]):
            names.pop("deeptalk", None)
        for row in data["games"]:
            row["name"] = names.get(row["game"], row["game"])
        data["catalog"] = names
    return data


def _safe_cell(value):
    if value is None:
        return "暂无数据"
    if not isinstance(value, str):
        return value
    # Protect spreadsheet clients that trim controls, whitespace or a BOM
    # before recognizing a formula, including full-width variants.
    stripped = re.sub(r"^[\s\x00-\x1f\ufeff]+", "", value)
    if value.startswith(("\t", "\n", "\r")) or stripped.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def report_csv(data):
    output = io.StringIO(newline="")
    writer = csv.writer(output)

    def row(*cells):
        writer.writerow([_safe_cell(cell) for cell in cells])

    row("区段", "日期或游戏", "指标", "数值", "口径")
    period = data["range"]
    for key, title in (("start", "范围起点（含）"), ("end", "范围终点（不含）")):
        stamp = datetime.fromtimestamp(period[key], legacy.SHANGHAI).isoformat(timespec="minutes")
        row("范围", "", title, "全部历史" if key == "start" and period[key] == 0 else stamp, "北京时间")
    row("覆盖", "", "数据来源与覆盖", data.get("coverage"), "")
    for item in data["rows"]:
        row(SECTIONS[data["section"]], data.get("game") or "", item["label"], item.get("value"), item.get("detail", ""))
    for item in data["trend"]:
        for key, title in (("human", "活跃人类"), ("ai", "活跃小机"), ("operations", "有效操作"), ("registrations", "新增注册")):
            if key in item:
                row("趋势", item["date"], title, item[key], "")
    for item in data["games"]:
        for key, title in (("human", "活跃人类"), ("ai", "活跃小机"), ("operations", "有效操作")):
            row("游戏", item.get("name") or item["game"], title, item.get(key), "")
    return output.getvalue().encode("utf-8-sig")
