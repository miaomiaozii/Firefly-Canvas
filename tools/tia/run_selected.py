#!/usr/bin/env python3
"""#694 跑一次改动的 L0（提交时）或 L1（合入前）。

    python -B tools/tia/run_selected.py --layer L0|L1 [--graph G] [--base SHA] [--head SHA|TREE]
                                        [--tree DIR] [--raise LEVEL] [--workers 2] [--out DIR] [--replay] [--json]

依赖图默认在 `git rev-parse --git-common-dir`/tia/graph.json.gz（裁定 3），.pyc 缓存在同目录的 pycache（裁定 5）。
--head 可以是提交，也可以是 `git write-tree` 得到的暂存区树（提交前用）。--tree 是 head 检出所在的工作树。
退出码：0 通过；1 有失败；3 这次改动要跑全量（命中回退规则或风险等级 release），本工具不代跑。
pytest 走 fullpytest_par 的 worker：同一套网络守卫、子进程守卫、浏览器拒绝代理。
"""
from __future__ import annotations

import argparse
import json
import os
import py_compile
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import cost_tiers  # noqa: E402
import fullpytest_par as fpp  # noqa: E402
import instrument  # noqa: E402
import plan as planner  # noqa: E402
import select_tests as st  # noqa: E402

EXIT_FULL = 3


def common_dir() -> Path:
    raw = st.git("rev-parse", "--git-common-dir").strip()
    path = Path(raw)
    return (path if path.is_absolute() else st.ROOT / path).resolve() / "tia"


def run_checks(checks: list[dict], tree: Path, env: dict[str, str]) -> list[dict]:
    """L0 的逐文件检查。读工作树里的文件：提交前暂存区和工作树一致是 pre-commit 的前提。"""
    node = fpp.gate.trusted_node_executable()
    results = []
    for check in checks:
        started = time.monotonic()
        problems: list[str] = []
        files = [tree / path for path in check["files"]]
        if check["id"] == "node-check":
            for path in files:
                done = subprocess.run([node, "--check", str(path)], cwd=tree, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=60)
                if done.returncode:
                    problems.append(f"{path.relative_to(tree).as_posix()}: {done.stderr.strip()[:300]}")
        elif check["id"] == "py-compile":
            for path in files:
                try:
                    compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
                except (SyntaxError, ValueError) as error:
                    problems.append(f"{path.relative_to(tree).as_posix()}: {error}")
        elif check["id"] == "json-parse":
            for path in files:
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                except (ValueError, UnicodeError) as error:
                    problems.append(f"{path.relative_to(tree).as_posix()}: {error}")
        elif check["id"] == "utf8-lf":
            for path in files:
                data = path.read_bytes()
                try:
                    data.decode("utf-8")
                except UnicodeError as error:
                    problems.append(f"{path.relative_to(tree).as_posix()}: 不是 UTF-8（{error}）")
                if b"\r\n" in data:
                    problems.append(f"{path.relative_to(tree).as_posix()}: CRLF 换行")
        elif check["id"] == "i18n-validate":
            done = subprocess.run([node, "static/js/i18n/validate-i18n.js"], cwd=tree, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=120)
            if done.returncode:
                problems.append((done.stdout + done.stderr).strip()[-600:])
        elif check["id"] == "doc-link-check":
            done = subprocess.run([sys.executable, "-B", "tools/doc_link_check.py", "--advisory"], cwd=tree, env=env,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            if done.returncode:
                problems.append((done.stdout + done.stderr).strip()[-600:])
        results.append({"id": check["id"], "files": len(check["files"]), "ok": not problems, "problems": problems,
                        "seconds": round(time.monotonic() - started, 2)})
    return results


# 每个旅程自己起服务和浏览器，按条拆开没有重复开销；整文件 385 s 放一个 worker 会把 L1 墙钟撑到 6 分钟以上。
SPLIT_PER_CASE = ("tests/test_browser_runner_journeys.py",)


def groups_for(nodeids: list[str], seconds: dict[str, float], workers: int) -> list[list[str]]:
    """按文件装箱：同一文件的用例共用 setUpClass 和模块导入，拆开会重复付这笔钱。"""
    by_file: dict[str, list[str]] = {}
    for nodeid in nodeids:
        file = nodeid.split("::", 1)[0]
        by_file.setdefault(nodeid if file in SPLIT_PER_CASE else file, []).append(nodeid)
    weight = {path: sum(seconds.get(nodeid, 0.0) for nodeid in members) for path, members in by_file.items()}
    bins, _ = fpp.pack(sorted(by_file), max(1, min(workers, len(by_file))), weight)
    return [[nodeid for path in group for nodeid in by_file[path]] for group in bins if group]


def run_pytest(tree: Path, out: Path, nodeids: list[str], seconds: dict[str, float], workers: int,
               bytecode: Path, limit: float) -> dict:
    if not nodeids:
        return {"workers": 0, "rc": 0, "failed": [], "counts": {}, "seconds": 0.0}
    original = fpp.gate.isolated_environment

    def with_selector(run_root, repo_root, proxy_url):
        environment = original(run_root, repo_root, proxy_url)
        instrument.install_selector(Path(run_root) / "guard")
        return environment

    out.mkdir(parents=True, exist_ok=True)
    groups = {}
    for index, members in enumerate(groups_for(nodeids, seconds, workers)):
        listed = out / f"select-w{index}.txt"
        listed.write_text("".join(nodeid + "\n" for nodeid in members), encoding="utf-8", newline="\n")
        groups[f"w{index}"] = ["-p", "tia_select", f"--tia-select={listed}", "tests"]
    started = time.monotonic()
    fpp.gate.isolated_environment = with_selector
    try:
        with tempfile.TemporaryDirectory(prefix="work-", dir=out, ignore_cleanup_errors=True) as temporary:
            scratch = Path(temporary).resolve()
            with fpp.gate.BrowserDenyProxy(scratch / "proxy-events.jsonl") as proxy:
                executions = fpp.run_workers(tree, out, scratch, proxy.url, groups, limit, bytecode=bytecode)
            results = {name: fpp.worker_result(name, out, scratch, executions[name]) for name in groups}
    finally:
        fpp.gate.isolated_environment = original
    failed = sorted({nodeid for result in results.values() for nodeid in result["failed"]})
    counts: dict[str, int] = {}
    for result in results.values():
        for key, value in result["counts"].items():
            counts[key] = counts.get(key, 0) + value
    broken = [name for name, result in results.items()
              if result["rc"] not in (0, 1) or result.get("blocking_guard_events") or result.get("retry_events")]
    return {"workers": len(groups), "rc": 1 if failed or broken else 0, "failed": failed, "counts": counts,
            "broken": broken, "seconds": round(time.monotonic() - started, 1),
            "worker_seconds": {name: executions[name]["seconds"] for name in groups}}


def run_commands(commands: list[str], tree: Path) -> list[dict]:
    results = []
    for command in commands:
        started = time.monotonic()
        argv = command.split()
        if argv and argv[0] in ("python", "python3"):
            argv = [sys.executable, "-B", *argv[1:]]
        done = subprocess.run(argv, cwd=tree, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=600)
        results.append({"command": command, "rc": done.returncode, "seconds": round(time.monotonic() - started, 2),
                        "tail": (done.stdout + done.stderr).strip()[-400:] if done.returncode else ""})
    return results


def execute(layer: str, result: dict, graph: st.Graph, tree: Path, out: Path, workers: int, bytecode: Path,
            limit: float = 1800.0) -> dict:
    started = time.monotonic()
    out.mkdir(parents=True, exist_ok=True)
    seconds = {nodeid: float(info.get("seconds") or 0.0) for nodeid, info in graph.tests.items()}
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    checks = run_checks(result["L0"]["checks"], tree, env)
    if layer == "L0":
        nodeids, commands = result["L0"]["tests"], []
    else:
        nodeids, commands = result["L1"]["tests"], result["L1"]["commands"]
    tests = run_pytest(tree, out, nodeids, seconds, workers, bytecode, limit)
    ran = run_commands(commands, tree)
    ok = all(check["ok"] for check in checks) and tests["rc"] == 0 and all(item["rc"] == 0 for item in ran)
    return {"layer": layer, "ok": ok, "checks": checks, "tests": tests, "commands": ran, "selected": len(nodeids),
            "wall_seconds": round(time.monotonic() - started, 1)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--layer", choices=("L0", "L1"), required=True)
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--tree", type=Path, default=Path.cwd())
    parser.add_argument("--raise", dest="raise_to", choices=("low", "medium", "high", "release"))
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    store = common_dir()
    graph = st.Graph(args.graph or store / "graph.json.gz")
    head = st.git("rev-parse", args.head).strip()
    result = planner.plan(graph, args.base, head, args.raise_to, args.replay)
    summary = {"level": result["level"], "full": result["full"], "alarms": result["alarms"],
               "docs_only": result["docs_only"], "forced_suites": result["forced_suites"]}
    if args.layer == "L1" and result["L1"] is None:
        summary["skipped"] = "只改文档或注释：L1 不跑"
    elif args.layer == "L1" and result["L1"]["full"]:
        print(json.dumps({**summary, "exit": EXIT_FULL}, ensure_ascii=False))
        return EXIT_FULL
    else:
        out = (args.out or Path(tempfile.mkdtemp(prefix="tia-run-"))).resolve()
        summary["run"] = execute(args.layer, result, graph, args.tree.resolve(), out,
                                 args.workers, store / "pycache")
    print(json.dumps(summary, ensure_ascii=False, indent=1 if args.json else None))
    run = summary.get("run")
    return 0 if run is None or run["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
