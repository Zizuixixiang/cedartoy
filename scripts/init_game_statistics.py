"""Install each game's local aggregate source in its verified, existing database."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from cedar_backend.statistics_games import disable, install


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("soup","sessions","duel"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--disable", action="store_true", help="同事务解除本版本触发器并关闭采集时段，保留既有数据")
    args = p.parse_args()
    paths = {"turtle_soup":args.soup,"eco":args.sessions,"duel":args.duel}
    if not any(paths.values()):
        p.error("至少指定一个已核实的数据库")
    for game,path in paths.items():
        if path:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True)) as db, db:
                (disable if args.disable else install)(db,game)
            print(game, "统计来源已停采" if args.disable else "统计来源已就绪")


if __name__=="__main__":
    main()
