"""Read the disposable collector fixture from check_kline_tea_usage.mjs."""
from collections import Counter
from contextlib import closing
import csv
import io
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kline_tea import stats


def check(file):
    def open_fixture(_):
        return closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True))

    def report(mode="all", start="2026-01-03", end="2026-01-03"):
        params = dict(start_date=start, end_date=end, mode=mode)
        with patch.object(stats, "report_db", open_fixture):
            web = stats.read(None, params, web=True)
            raw = stats.read(None, params)
            mcp = stats.mcp_report(raw)["小机 MCP 通信（UTF-8）"]
        tables = web["tables"][5:]
        summaries = [t.pop("summary") for t in tables]
        assert web == raw
        data = list(csv.reader(io.StringIO(stats.csv_bytes(raw).decode("utf-8-sig"))))
        assert data[0][1:3] == [start, end]
        counts = Counter()
        for table in tables:
            for cmd, count, average, size, per_round in table["rows"]:
                values = [table["rounds_by_tool"][cmd], per_round, average, size]
                assert [cmd, count, *[stats.SMALL if x is None else x for x in values]] in mcp[2:]
                assert average == round(size/count, 1)
                counts[cmd] += count
                assert [cmd, str(count), *[stats.SMALL if x is None else str(x) for x in values]] in data
        assert len(tables) == 1 and not any(cmd.startswith("web.") for cmd in counts)
        total = web["communication"]
        assert total["calls"] == sum(counts.values()) == summaries[0]["calls"]
        assert set(total) == {"calls", "rounds", "addressed", "per_round", "bytes_per_call", "bytes"}
        assert ["合计", *[str(total[k]) if total[k] is not None else stats.SMALL
                         for k in ("calls", "rounds", "per_round", "bytes_per_call", "bytes")]] in data
        assert mcp[1] == ["合计", *[total[k] if total[k] is not None else stats.SMALL
                                  for k in ("calls", "rounds", "per_round", "bytes_per_call", "bytes")]]
        assert stats.SMALL == "—"
        for secret in ("测试正文不能出现在统计中", "explicit fixture feedback", "test-family", "test-profile"):
            assert secret not in str(web) and secret not in str(data)
        return summaries, counts

    summary, counts = report()
    assert summary == [dict(calls=6, rounds=2, per_round=stats.SMALL)], summary
    assert counts == {"tea_social": 1, "game_review": 1, "tea_board.feedback": 2, "player_profiles": 2}, counts
    assert report("sync") == ([dict(calls=2, rounds=2, per_round=stats.SMALL)],
                              {"tea_social": 1, "game_review": 1})
    for mode in ("human_solo", "agent_solo", "independent"):
        assert report(mode) == ([dict(calls=0, rounds=0, per_round=None)], {})
    day = "2026-01-04"
    assert report("agent_solo", day, day)[1] == {}
    assert report("human_solo", day, day)[1] == {}
    assert report("sync", end=day)[0] == [dict(calls=4, rounds=2, per_round=stats.SMALL)]
    assert report(start=day, end=day) == ([dict(calls=6, rounds=1, per_round=stats.SMALL)],
                                         {"tea_social": 3, "tea_board": 1, "tea_notes": 1, "tea_gallery": 1})
    print("PASS isolated usage, deduplication, attribution, Beijing dates, Web/MCP and CSV")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
