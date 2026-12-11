#!/usr/bin/env python3
"""#694 测试文件成本档：快（<5 s）、中、慢（>60 s 或浏览器旅程）、未知。

    python -B tools/tia/cost_tiers.py [--durations tools/fullpytest_durations.json] [--graph G.json.gz] [--json]

档位只从耗时数据算，不手写。两个数据源：依赖图里每条用例的实测秒数（插桩全量记的，覆盖全部用例），
和 fullpytest 的分片权重文件（`fullpytest_par.py --seed` 从全量日志生成）；同一个文件两边都有时取大。
两处都没有的文件是「未知」：不进 L0，L1 选中时按慢档估时、排分片。
浏览器旅程按单条用例的耗时算不准（一个文件里十几条旅程，选中时只跑其中几条），整文件归慢档。
"""
from __future__ import annotations

import argparse
import fnmatch
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DURATIONS = ROOT / "tools" / "fullpytest_durations.json"
FAST_SECONDS = 5.0
SLOW_SECONDS = 60.0
BROWSER_JOURNEYS = ("tests/test_browser_runner_journeys.py",)
UNKNOWN = "unknown"
TIERS = ("fast", "medium", "slow", UNKNOWN)
# 没有耗时数据的文件可能是新加的，也可能是权重种子漏了它（69c24247 的种子 473 个文件缺 240 个，
# 旅程文件实际约 370 s 却按 2.5 s 排）。不知道多慢就按慢档的下限估，宁可估多。
UNKNOWN_FILE_SECONDS = SLOW_SECONDS


def load(path: Path = DURATIONS) -> dict[str, float]:
    return {key: float(value) for key, value in json.loads(path.read_text(encoding="utf-8")).items()}


def from_graph(tests: dict[str, dict], fallback: dict[str, float] | None = None) -> dict[str, float]:
    """依赖图里每条用例的实测秒数按文件求和，和 fallback（分片权重表）逐文件取大。

    不能只用权重表：它按 --durations-min 0.5 记，每个阶段都快于 0.5 s 的文件根本不在里面，
    在的也少算（3107aee8 的表是图的 0.75 倍，中位数）。也不能只用图：图是某次全量的快照，
    表是更新、带负载的实测，个别文件更慢（531 7.3 s 对 3.9 s）。取大，宁可把文件分到更慢的档。
    """
    table = dict(fallback or {})
    sums: dict[str, float] = {}
    for nodeid, info in tests.items():
        if info.get("seconds") is not None:
            path = nodeid.split("::", 1)[0]
            sums[path] = sums.get(path, 0.0) + float(info["seconds"])
    for path, seconds in sums.items():
        table[path] = max(seconds, table.get(path, 0.0))
    return table


def tier(path: str, durations: dict[str, float]) -> str:
    if any(fnmatch.fnmatch(path, pattern) for pattern in BROWSER_JOURNEYS):
        return "slow"
    if path not in durations:
        return UNKNOWN
    seconds = durations[path]
    if seconds > SLOW_SECONDS:
        return "slow"
    return "fast" if seconds < FAST_SECONDS else "medium"


def tiers(files, durations: dict[str, float]) -> dict[str, str]:
    return {path: tier(path, durations) for path in files}


def _cost_tiers_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--durations", type=Path, default=DURATIONS)
    parser.add_argument("--graph", type=Path, help="用依赖图里的实测秒数覆盖权重文件")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    durations = load(args.durations)
    if args.graph:
        with gzip.open(args.graph, "rt", encoding="utf-8") as handle:
            durations = from_graph(json.load(handle)["tests"], durations)
    files = sorted({path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").rglob("test_*.py")})
    table = tiers(files, durations)
    if args.json:
        print(json.dumps(table, indent=1, sort_keys=True))
        return 0
    for name in TIERS:
        members = [path for path, value in table.items() if value == name]
        seconds = sum(durations.get(path, 0.0) for path in members)
        print(f"{name}\t{len(members)} 个文件\t{seconds:.0f} s")
    for path in sorted((path for path, value in table.items() if value == "slow"), key=lambda p: -durations.get(p, 0)):
        print(f"  slow\t{durations.get(path, 0):.0f} s\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(_cost_tiers_main())
