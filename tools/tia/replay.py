#!/usr/bin/env python3
"""#694 回放：对一串历史改动做选择和分层规划，可选在回放工作树里真跑 L0/L1。

    python -B tools/tia/replay.py --graph G --out DIR (--commits N --from SHA | --cases CASES.json)
                                  [--execute L0,L1] [--tree REPLAY_WORKTREE] [--l1-budget SECONDS]

CASES.json：[{"id": "...", "base": "...", "head": "...", "expect": ["nodeid", ...]}]，expect 是已知会红的用例。
依赖图是 main 上某一个提交的；对更早的提交按 --replay 用（不查过期、不查环境），这是近似：历史提交上的测试和依赖可能和图里记的不同，回放结论只作选择器的证据，不代替全量。
--execute 会把 --tree 检出到每个 head（detached）；只用专门的回放工作树。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE.parents[1]))

import cost_tiers  # noqa: E402
import firefly_json_io  # noqa: E402
import plan as planner  # noqa: E402
import run_selected  # noqa: E402
import select_tests as st  # noqa: E402


def first_parent_commits(start: str, count: int) -> list[dict]:
    rows = st.tia_git("log", "--first-parent", f"-{count}", "--format=%H%x09%P%x09%s", start).splitlines()
    cases = []
    for row in rows:
        sha, parents, subject = row.split("\t", 2)
        cases.append({"id": sha[:8], "base": parents.split()[0], "head": sha, "subject": subject})
    return cases


def checkout(tree: Path, head: str) -> None:
    subprocess.run(["git", "-c", "core.autocrlf=false", "checkout", "--quiet", "--detach", head], cwd=tree,
                   check=True)


def _replay_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--commits", type=int)
    parser.add_argument("--from", dest="start", default="HEAD")
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--execute", default="")
    parser.add_argument("--tree", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--l1-budget", type=float, default=900.0, help="L1 估算超过这个秒数就不真跑，只记估算")
    parser.add_argument("--only", default="", help="逗号分隔的 case id，只跑这些")
    args = parser.parse_args(argv)
    cases = (json.loads(args.cases.read_text(encoding="utf-8")) if args.cases
             else first_parent_commits(args.start, args.commits))
    if args.only:
        wanted = set(args.only.split(","))
        cases = [case for case in cases if case["id"] in wanted]
    layers = [layer for layer in args.execute.split(",") if layer]
    if layers and not args.tree:
        parser.error("--execute 需要 --tree")
    args.out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    graph = st.Graph(args.graph)
    durations = cost_tiers.from_graph(graph.tests, cost_tiers.load())
    rows = []
    store = run_selected.common_dir()
    print(json.dumps({"graph_load_seconds": round(time.monotonic() - started, 2)}), flush=True)
    for case in cases:
        began = time.monotonic()
        result = planner.plan(graph, case["base"], case["head"], case.get("raise"), True, durations)
        select_seconds = round(time.monotonic() - began, 2)
        l1 = result["L1"]
        selected = set(l1["tests"]) if l1 and not l1["full"] else set()
        expect = case.get("expect", [])
        row = {
            "id": case["id"], "base": case["base"], "head": case["head"], "subject": case.get("subject", ""),
            "level": result["level"], "docs_only": result["docs_only"], "full": result["full"],
            "alarms": result["alarms"], "forced_suites": result["forced_suites"],
            "files": {path: info["rule"] for path, info in result["files"].items()},
            "graph_selected": result["selected"], "select_seconds": select_seconds,
            "L0_tests": len(result["L0"]["tests"]), "L0_estimated": result["L0"]["estimated_seconds"],
            "L0_checks": [check["id"] for check in result["L0"]["checks"]],
            "L1_tests": None if l1 is None else len(l1["tests"]),
            "L1_estimated": None if l1 is None else l1["estimated_seconds"],
            "L1_tiers": None if l1 is None else l1["tiers"],
            "deferred_to_L2": len(result["deferred_to_L2"]),
            "expect": expect,
            "expect_in_L0": [nodeid for nodeid in expect if nodeid in set(result["L0"]["tests"])],
            "expect_in_L1": [nodeid for nodeid in expect if nodeid in selected or (l1 and l1["full"])],
            "expect_files": case.get("expect_files", []),
            "expect_files_in_L1": [path for path in case.get("expect_files", [])
                                    if (l1 and l1["full"]) or any(nodeid.startswith(path + "::") for nodeid in selected)],
            "L0_fast_selected": result["L0"].get("fast_selected"),
        }
        firefly_json_io.write_json_atomic(args.out / f"plan-{case['id']}.json", result, indent=1)
        for layer in layers:
            if layer == "L1" and (l1 is None or l1["full"] or (l1["estimated_seconds"] or 0) > args.l1_budget):
                row["L1_run"] = None
                continue
            checkout(args.tree, case["head"])
            run = run_selected.execute_layer(layer, result, graph, args.tree.resolve(), args.out / f"{case['id']}-{layer}",
                                       args.workers, store / "pycache")
            row[f"{layer}_run"] = {"ok": run["ok"], "wall_seconds": run["wall_seconds"],
                                   "pytest_seconds": run["tests"]["seconds"], "failed": run["tests"]["failed"],
                                   "counts": run["tests"]["counts"], "broken": run["tests"].get("broken", []),
                                   "checks": [(check["id"], check["ok"], check["seconds"]) for check in run["checks"]],
                                   "commands": [(item["command"], item["rc"], item["seconds"]) for item in run["commands"]]}
        rows.append(row)
        print(json.dumps({key: row[key] for key in ("id", "level", "full", "graph_selected", "L0_tests", "L0_estimated",
                                                    "L1_tests", "L1_estimated", "select_seconds", "expect_in_L1",
                                                    "expect_files_in_L1")}
                         | {key: row[key] for key in ("L0_run", "L1_run") if key in row and row[key]},
                         ensure_ascii=False), flush=True)
        with (args.out / "replay.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(_replay_main())
