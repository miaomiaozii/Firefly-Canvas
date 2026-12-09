#!/usr/bin/env python3
"""#694 测试文件成本档：快（<5 s）、中、慢（>60 s 或浏览器旅程）。

    python -B tools/tia/cost_tiers.py [--durations tools/fullpytest_durations.json] [--json]

档位只从耗时数据算，不手写：数据源是 fullpytest 的分片权重文件（`fullpytest_par.py --seed`
从全量日志生成）。权重文件里没有的测试文件，是全量里每个阶段都不到 0.5 s 的（--durations-min），按快档算。
浏览器旅程按单条用例的耗时算不准（一个文件里十几条旅程，选中时只跑其中几条），整文件归慢档。
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DURATIONS = ROOT / "tools" / "fullpytest_durations.json"
FAST_SECONDS = 5.0
SLOW_SECONDS = 60.0
BROWSER_JOURNEYS = ("tests/test_browser_runner_journeys.py",)
TIERS = ("fast", "medium", "slow")


def load(path: Path = DURATIONS) -> dict[str, float]:
    return {key: float(value) for key, value in json.loads(path.read_text(encoding="utf-8")).items()}


def from_graph(tests: dict[str, dict], fallback: dict[str, float] | None = None) -> dict[str, float]:
    """依赖图里每条用例的实测秒数按文件求和；图里没有的文件用 fallback。

    优先用图：仓库里的权重文件只覆盖 234 个文件且过期（69c24247 时缺浏览器旅程等），
    缺的文件按「快」算会把 L0 估成上千秒。
    """
    table = dict(fallback or {})
    sums: dict[str, float] = {}
    for nodeid, info in tests.items():
        if info.get("seconds") is not None:
            path = nodeid.split("::", 1)[0]
            sums[path] = sums.get(path, 0.0) + float(info["seconds"])
    table.update(sums)
    return table


def tier(path: str, durations: dict[str, float]) -> str:
    if any(fnmatch.fnmatch(path, pattern) for pattern in BROWSER_JOURNEYS):
        return "slow"
    seconds = durations.get(path, 0.0)
    if seconds > SLOW_SECONDS:
        return "slow"
    return "fast" if seconds < FAST_SECONDS else "medium"


def tiers(files, durations: dict[str, float]) -> dict[str, str]:
    return {path: tier(path, durations) for path in files}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--durations", type=Path, default=DURATIONS)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    durations = load(args.durations)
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
    sys.exit(main())
