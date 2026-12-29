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
            mcp = stats.read(None, params)
        tables = web["tables"][5:]
        summaries = [t.pop("summary") for t in tables]
        assert web == mcp
        data = list(csv.reader(io.StringIO(stats.csv_bytes(mcp).decode("utf-8-sig"))))
        assert data[0][1:3] == [start, end]
        counts = Counter()
        for table in tables:
            for cmd, count, *values in table["rows"]:
                counts[cmd] += count
                assert [cmd, str(count), *[stats.SMALL if x is None else str(x) for x in values]] in data
                if mode == "independent":
                    # One browser, known mode, no round. Bytes masked, per-round undefined.
                    assert values == [stats.SMALL, stats.SMALL, None]
        assert sum(counts.values()) == sum(s["calls"] for s in summaries)
        total = web["communication"]
        web_calls = sum(n for cmd, n in counts.items() if cmd.startswith("web."))
        assert total["calls"] == sum(counts.values())
        assert (total["web"], total["tools"]) == (web_calls, total["calls"] - web_calls)
        assert [str(total[k]) for k in ("calls", "web", "tools")] in data
        assert stats.SMALL == "—"
        for secret in ("测试正文不能出现在统计中", "explicit fixture feedback", "test-family", "test-profile"):
            assert secret not in str(web) and secret not in str(data)
        return summaries, counts

    summary, counts = report()
    assert summary == [dict(calls=4, rounds=2, per_round=1.5), dict(calls=20)], summary
    assert counts == {"web.tea-social": 13, "tea_social": 1, "game_review": 1,
                      "web.review-thread": 1, "web.feedback": 2, "tea_board.feedback": 2,
                      "player_profiles": 2, "web.notes": 1, "web.gallery": 1}, counts
    # A web call and an MCP call share one round. The other round is archived.
    assert report("sync") == ([dict(calls=3, rounds=2, per_round=1.5)],
                              {"web.tea-social": 1, "tea_social": 1, "game_review": 1})
    assert report("independent") == ([dict(calls=1, rounds=0, per_round=None)], {"web.review-thread": 1})
    for mode in ("human_solo", "agent_solo"):
        assert report(mode) == ([dict(calls=0, rounds=0, per_round=None)], {})
    day = "2026-01-04"
    assert report("agent_solo", day, day) == ([dict(calls=2, rounds=1, per_round=stats.SMALL)], {"web.review": 2})
    assert report("human_solo", day, day)[1] == {"web.tea-social": 1}
    assert report("sync", end=day)[0] == [dict(calls=5, rounds=2, per_round=2)]
    assert report(start=day, end=day)[0] == [dict(calls=5, rounds=3, per_round=1), dict(calls=8)]
    print("PASS isolated usage, deduplication, attribution, Beijing dates, Web/MCP and CSV")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
