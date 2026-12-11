#!/usr/bin/env python3
"""#694 跑一次改动的 L0（提交时）或 L1（合入前）。

    python -B tools/tia/run_selected.py --layer L0|L1 [--graph G] [--base SHA] [--head SHA|TREE]
                                        [--tree DIR] [--raise LEVEL] [--workers 2] [--out DIR] [--replay] [--json]
                                        [--no-instrument]

依赖图默认在 `git rev-parse --git-common-dir`/tia/graph.json.gz（裁定 3），.pyc 缓存在同目录的 pycache（裁定 5）。
--head 可以是提交，也可以是 `git write-tree` 得到的暂存区树（提交前用）。--tree 是 head 检出所在的工作树。
退出码：0 通过；1 有失败；3 本工具不选测，调用方退回旧门禁：pre-commit 跑 fast 档，合入前跑两套全量。
退出码 3 的情形：缺图、图读不出、图过期（裁定 2）、构图环境不符、命中回退规则、风险等级 release。
pytest 走 fullpytest_par 的 worker：同一套网络守卫、子进程守卫、浏览器拒绝代理。
L1 默认装探针跑（开销约 2%），输出目录里的 tia/ 和 tia-run.json 合入后交给 merge_graph.py 并图。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import py_compile
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE.parents[1]))

import cost_tiers  # noqa: E402
import firefly_json_io  # noqa: E402
import fullpytest_par as fpp  # noqa: E402
import instrument  # noqa: E402
import plan as planner  # noqa: E402
import select_tests as st  # noqa: E402

EXIT_FULL = 3


def common_dir() -> Path:
    raw = st.tia_git("rev-parse", "--git-common-dir").strip()
    path = Path(raw)
    return (path if path.is_absolute() else st.ROOT / path).resolve() / "tia"


def run_checks(checks: list[dict], tree: Path, env: dict[str, str]) -> list[dict]:
    """L0 的逐文件检查。读工作树里的文件：pre-commit 传入的 head 是工作树（含未暂存改动）写出的树。"""
    node = fpp.gate.trusted_node_executable() if checks else ""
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
    # 图里没有秒数的（新测试文件、图之后新增的用例）按慢档排，免得和旅程一类的大文件装进同一个箱子。
    weight = {path: sum(seconds[nodeid] for nodeid in members if nodeid in seconds)
              if any(nodeid in seconds for nodeid in members) else cost_tiers.UNKNOWN_FILE_SECONDS
              for path, members in by_file.items()}
    bins, _ = fpp.pack(sorted(by_file), max(1, min(workers, len(by_file))), weight)
    return [[nodeid for path in group for nodeid in by_file[path]] for group in bins if group]


def run_pytest(tree: Path, out: Path, nodeids: list[str], seconds: dict[str, float], workers: int,
               bytecode: Path, limit: float, instrument_run: bool = False) -> dict:
    if not nodeids:
        return {"workers": 0, "rc": 0, "failed": [], "counts": {}, "seconds": 0.0}
    original = fpp.gate.isolated_environment

    def with_selector(run_root, repo_root, proxy_url):
        environment = original(run_root, repo_root, proxy_url)
        instrument.install_selector(Path(run_root) / "guard")
        if instrument_run:
            instrument.install_probe(Path(run_root) / "guard")
        return environment

    out.mkdir(parents=True, exist_ok=True)
    groups = {}
    for index, members in enumerate(groups_for(nodeids, seconds, workers)):
        listed = out / f"select-w{index}.txt"
        listed.write_text("".join(nodeid + "\n" for nodeid in members), encoding="utf-8", newline="\n")
        probe = ["-p", "tia_pytest"] if instrument_run else []
        groups[f"w{index}"] = [*probe, "-p", "tia_select", f"--tia-select={listed}", "tests"]
    started = time.monotonic()
    fpp.gate.isolated_environment = with_selector
    try:
        with tempfile.TemporaryDirectory(prefix="work-", dir=out, ignore_cleanup_errors=True) as temporary:
            scratch = Path(temporary).resolve()
            with fpp.gate.BrowserDenyProxy(scratch / "proxy-events.jsonl") as proxy:
                executions = fpp.run_workers(tree, out, scratch, proxy.url, groups, limit, bytecode=bytecode)
            results = {name: fpp.worker_result(name, out, scratch, executions[name]) for name in groups}
            # 探针写在 worker 的临时目录里，删之前拷出来给 merge_graph.py。
            for name in groups:
                if instrument_run and (scratch / name / "tia").is_dir():
                    shutil.copytree(scratch / name / "tia", out / "tia" / name, dirs_exist_ok=True)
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


def run_commands(commands: list[list[str] | str], tree: Path, out: Path) -> list[dict]:
    results = []
    for index, command in enumerate(commands):
        started = time.monotonic()
        argv = command.split() if isinstance(command, str) else list(command)
        if argv and argv[0] in ("python", "python3"):
            argv = [sys.executable, "-B", *argv[1:]]
        elif argv and argv[0] == "node":
            argv = [fpp.gate.trusted_node_executable() or "node", *argv[1:]]
        done = subprocess.run(argv, cwd=tree, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=600)
        output = done.stdout + done.stderr
        log = out / f"command-{index}.log"
        log.write_text(output, encoding="utf-8")
        # node --test 的断言堆栈很长，末尾几百字看不出是哪条用例红：摘要只列失败用例行，全文留在日志。
        failed = [line.strip() for line in output.splitlines()
                  if line.lstrip().startswith(("✖", "not ok", "FAILED "))][:20]
        results.append({"command": command, "rc": done.returncode, "seconds": round(time.monotonic() - started, 2),
                        "log": str(log), "failed": failed if done.returncode else [],
                        "tail": output.strip()[-400:] if done.returncode else ""})
    return results


def execute_layer(layer: str, result: dict, graph: st.Graph, tree: Path, out: Path, workers: int, bytecode: Path,
                  limit: float = 1800.0, instrument: bool = False) -> dict:
    started = time.monotonic()
    out.mkdir(parents=True, exist_ok=True)
    seconds = {nodeid: float(info["seconds"]) for nodeid, info in graph.tests.items() if info.get("seconds") is not None}
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    checks = run_checks(result["L0"]["checks"], tree, env)
    layer_plan = result["L0"] if layer == "L0" else result["L1"]
    nodeids, commands = layer_plan["tests"], layer_plan.get("commands", [])
    tests = run_pytest(tree, out, nodeids, seconds, workers, bytecode, limit, instrument)
    ran = run_commands(commands, tree, out)
    ok = all(check["ok"] for check in checks) and tests["rc"] == 0 and all(item["rc"] == 0 for item in ran)
    return {"layer": layer, "ok": ok, "checks": checks, "tests": tests, "commands": ran, "selected": len(nodeids),
            "wall_seconds": round(time.monotonic() - started, 1)}


def write_merge_record(out: Path, graph: st.Graph, result: dict, head: str, ok: bool) -> None:
    """merge_graph.py 并图前要核对的事实：按哪张图、从哪个 base 选的，测的是哪棵树，环境是什么。"""
    node = fpp.gate.trusted_node_executable()
    node_version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip() if node else ""
    record = {"layer": "L1", "instrumented": True, "ok": ok, "full": result["full"], "graph_commit": graph.commit,
              "base": result["base"], "head": head,
              "head_tree": st.tia_git("rev-parse", f"{head}^{{tree}}").strip(),
              "selected": result["L1"]["tests"],
              "meta": {"python": platform.python_version(), "node": node_version}}
    firefly_json_io.write_json_atomic(out / "tia-run.json", record, indent=1)


def _run_selected_main(argv: list[str] | None = None) -> int:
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
    parser.add_argument("--no-instrument", action="store_true", help="L1 不装探针（跑完不能并图）")
    args = parser.parse_args(argv)
    store = common_dir()
    graph_path = args.graph or store / "graph.json.gz"
    try:
        graph = st.Graph(graph_path)
    except (OSError, EOFError, ValueError, KeyError, TypeError, IndexError) as error:
        print(json.dumps({"exit": EXIT_FULL, "full": [f"依赖图 {graph_path} 读不出：{type(error).__name__}: {error}"]},
                         ensure_ascii=False))
        return EXIT_FULL
    head = st.tia_git("rev-parse", args.head).strip()
    result = planner.plan(graph, args.base, head, args.raise_to, args.replay)
    summary = {"level": result["level"], "full": result["full"], "alarms": result["alarms"],
               "docs_only": result["docs_only"], "forced_suites": result["forced_suites"]}
    # L0 回退时不用图里记下的 fast 门禁测试凑数：图过期时那份清单本身就旧了，交给调用方跑真正的 fast 档。
    if result["full"] and (args.layer == "L0" or result["L1"] is not None):
        print(json.dumps({**summary, "exit": EXIT_FULL}, ensure_ascii=False))
        return EXIT_FULL
    if args.layer == "L1" and result["L1"] is None:
        summary["skipped"] = "只改文档或注释：L1 不跑"
    else:
        out = (args.out or Path(tempfile.mkdtemp(prefix="tia-run-"))).resolve()
        summary["out"] = str(out)
        instrumented = args.layer == "L1" and not args.no_instrument
        summary["run"] = execute_layer(args.layer, result, graph, args.tree.resolve(), out,
                                       args.workers, store / "pycache", instrument=instrumented)
        if instrumented:
            write_merge_record(out, graph, result, head, summary["run"]["ok"])
    print(json.dumps(summary, ensure_ascii=False, indent=1 if args.json else None))
    run = summary.get("run")
    return 0 if run is None or run["ok"] else 1


if __name__ == "__main__":
    sys.exit(_run_selected_main())
