#!/usr/bin/env python3
"""#694 跑一次改动的 L0（提交时）或 L1（合入前）。

    python -B tools/tia/run_selected.py --layer L0|L1 [--graph G] [--base SHA] [--head SHA|TREE]
                                        [--tree DIR] [--raise LEVEL] [--workers N] [--out DIR] [--replay] [--json]
                                        [--no-instrument]

依赖图默认在 `git rev-parse --git-common-dir`/tia/graph.json.gz（裁定 3），.pyc 缓存在同目录的 pycache（裁定 5）。
它不是 head 的祖先时改用同目录 graphs/ 里最新的祖先图（#768）。
--head 可以是提交，也可以是 `git write-tree` 得到的暂存区树（提交前用）。--tree 是 head 检出所在的工作树。
退出码：0 通过；1 有失败；3 本工具不选测，调用方退回旧门禁：pre-commit 跑 fast 档，合入前跑两套全量；
75 磁盘余量不足，分片全量没有运行（#746），腾出空间后重跑。
退出码 3 的情形：缺图、图读不出、图过期（裁定 2）、构图环境不符、命中回退规则、风险等级 release、
L0 规划超过预算（先做完逐文件检查，有坏文件则直接返回 1）。
L0 返回 3 之前先跑命中的整仓扫描守卫（risk_rules.json 的 repo_scan，fast 档不含它们），红了返回 1。
pytest 走 fullpytest_par 的 worker：同一套网络守卫、子进程守卫、浏览器拒绝代理。
选中的用例里标了 solo 的（断言绝对墙钟预算，#764），并行时由 worker 让出，所有 worker 结束后单开一个进程跑。
--workers 默认 L0 为 3，L1 为全量分片数（8）。
L1 默认装探针跑（开销约 2%），输出目录里的 tia/ 和 tia-run.json 合入后交给 merge_graph.py 并图。
L1 选中的串行估计超过全量一半时，改跑 `l2_full.py <tree> --output-dir <out>/full --no-install`（两套插桩全量），
合入后用 `merge_graph.py --commit <合入提交> --from <out>/full` 换上整图；它的退出码 2（前置条件不满足）按 3 交回，
75 原样交回。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import platform
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE.parents[1]))

import cost_tiers  # noqa: E402
import firefly_json_io  # noqa: E402
import fullpytest_par as fpp  # noqa: E402
import instrument  # noqa: E402
import known_red  # noqa: E402
import plan as planner  # noqa: E402
import select_tests as st  # noqa: E402

EXIT_FULL = 3
# #746：fullpytest_par 磁盘余量不足时拒绝启动的退出码，不写 .done。
# 这是「没有运行」：不算红、不算绿；也不能按 3 交回，两套全量会被同一块盘拒掉。
EXIT_LOW_DISK = fpp.EXIT_LOW_DISK
# 提交时等规划的上限（#694 裁定 2）。规划中位数不到 1 s，但满载机器上大改动测到过 80 s；
# 超过就只做逐文件检查再交给 fast 档，提交最多比今天的 fast 门禁慢 5 s，不会升到全量。
PLAN_BUDGET_SECONDS = 5.0
# #745：L0 墙钟取决于最慢的那个进程。r18 的 30 个提交估算，2 进程完全均衡中位 15.6 s，3 进程 12.8 s；
# 每多一个进程要多付约 4 s 启动和收集，到 3 为止。
L0_WORKERS = 3
L1_WORKERS = fpp.DEFAULT_SHARDS


def common_dir() -> Path:
    raw = st.tia_git("rev-parse", "--git-common-dir").strip()
    path = Path(raw)
    return (path if path.is_absolute() else st.ROOT / path).resolve() / "tia"


# Tabbit 任务脚本（tests/tabbit_quiet_exit.js）由 Tabbit 当异步函数体执行，顶层 await 和 return 都合法，
# node --check 按脚本或模块解析都会报错（b08b8668 上 292 个 js 只有它一个）。AsyncFunction 构造器只编译不执行，
# 真的语法错照样报。static/ 下的由浏览器载入，不放宽。
ASYNC_BODY_CHECK = ("const body = require('fs').readFileSync(process.argv[1], 'utf8');"
                    "new (Object.getPrototypeOf(async function () {}).constructor)(body);")


def _parses_as_async_body(node: str, path: Path, tree: Path) -> bool:
    done = subprocess.run([node, "-e", ASYNC_BODY_CHECK, str(path)], cwd=tree, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60)
    return done.returncode == 0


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
                relative = path.relative_to(tree).as_posix()
                if done.returncode and not relative.startswith("static/") and _parses_as_async_body(node, path, tree):
                    continue
                if done.returncode:
                    problems.append(f"{relative}: {done.stderr.strip()[:300]}")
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
            kept = set(check.get("crlf_kept", ()))
            for path in files:
                data = path.read_bytes()
                try:
                    data.decode("utf-8")
                except UnicodeError as error:
                    problems.append(f"{path.relative_to(tree).as_posix()}: 不是 UTF-8（{error}）")
                if b"\r\n" in data and path.relative_to(tree).as_posix() not in kept:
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


# 新起一个 fullpytest worker 跑一个文件的额外代价（单条测试新进程实测 1.5–2.5 s，含测试本身）。
FRESH_PROCESS_SECONDS = 1.5


def _entry_seconds(entry: str, seconds: dict[str, float], by_file: dict[str, list[tuple[str, float]]]) -> float | None:
    if entry in seconds:
        return seconds[entry]
    cases = [value for nodeid, value in by_file.get(entry.split("::", 1)[0], ())
             if "::" not in entry or nodeid.startswith((entry + "::", entry + "["))]
    return sum(cases) if cases else None


def _packed_keys(nodeids: list[str], seconds: dict[str, float], workers: int,
                 isolate: set[str]) -> tuple[list[list[str]], dict[str, list[str]]]:
    by_key: dict[str, list[str]] = {}
    for nodeid in nodeids:
        file = nodeid.split("::", 1)[0]
        by_key.setdefault(nodeid if file in SPLIT_PER_CASE else file, []).append(nodeid)
    # 整文件条目（整仓扫描守卫）按图里该文件各用例之和算：b08b8668 的 L0 把三个守卫当慢档，两槽 3.7 s 对 16.8 s。
    # 图里没有秒数的（新测试文件、图之后新增的用例）按慢档排，免得和旅程一类的大文件装进同一个箱子。
    by_file: dict[str, list[tuple[str, float]]] = {}
    for nodeid, value in seconds.items():
        by_file.setdefault(nodeid.split("::", 1)[0], []).append((nodeid, value))
    weight = {}
    for key, members in by_key.items():
        known = [cost for cost in (_entry_seconds(member, seconds, by_file) for member in members) if cost is not None]
        weight[key] = sum(known) if known else cost_tiers.UNKNOWN_FILE_SECONDS
    for key in weight:
        if key.split("::", 1)[0] in isolate:
            weight[key] += FRESH_PROCESS_SECONDS
    bins, _ = fpp.pack(sorted(by_key), max(1, min(workers, len(by_key))), weight)
    return [group for group in bins if group], by_key


def groups_for(nodeids: list[str], seconds: dict[str, float], workers: int) -> list[list[str]]:
    """按文件装箱：同一文件的用例共用 setUpClass 和模块导入，拆开会重复付这笔钱。"""
    bins, by_key = _packed_keys(nodeids, seconds, workers, set())
    return [[nodeid for key in group for nodeid in by_key[key]] for group in bins]


def slots_for(nodeids: list[str], seconds: dict[str, float], workers: int,
              isolate: set[str]) -> list[list[list[str]]]:
    """workers 个并发槽，每槽依次跑几个进程：先是共享的一箱，再是 isolate 里的文件各一个进程。

    #699 防范 2：同进程里先跑的文件能把被测代码预热（wire_583 的共享 TLS context），
    直接执行到改动的文件单独起进程才看得到它自己的红。没选「这些文件倒序或随机顺序再跑一遍」：
    回放 30 个提交估算，单独进程额外墙钟中位数 0 s、P90 58.5 s，再跑一遍是 3.7 s / 666 s；
    #699 上倒序仍排在预热文件后面，随机顺序 200 个种子只抓到 12 次。
    """
    if not isolate:
        return [[group] for group in groups_for(nodeids, seconds, workers)]
    bins, by_key = _packed_keys(nodeids, seconds, workers, isolate)
    slots = []
    for keys in bins:
        shared = [nodeid for key in keys if key.split("::", 1)[0] not in isolate for nodeid in by_key[key]]
        alone = [by_key[key] for key in keys if key.split("::", 1)[0] in isolate]
        slots.append(([shared] if shared else []) + alone)
    return slots


SOLO_DECORATOR = re.compile(r"(?:\w+\.)*mark\.solo")


def _marks_solo(node: ast.expr) -> bool:
    if isinstance(node, (ast.List, ast.Tuple)):
        return any(_marks_solo(item) for item in node.elts)
    return bool(SOLO_DECORATOR.fullmatch(ast.unparse(node.func if isinstance(node, ast.Call) else node)))


def solo_marked(tree: Path, nodeids: list[str]) -> list[str]:
    """源码里标了 solo 的用例前缀（文件、文件::类、文件::类::方法、文件::函数）。

    只用来装箱和估算：串行跑哪些，以 worker 里 pytest 解析出的标记为准（fullpytest_par 的 solo.txt）。
    """
    found = []
    for file in sorted({nodeid.split("::", 1)[0] for nodeid in nodeids}):
        try:
            source = (tree / file).read_bytes()
        except OSError:
            continue
        if b"solo" not in source:
            continue
        try:
            module = ast.parse(source)
        except (SyntaxError, ValueError):
            continue
        if any(isinstance(node, ast.Assign) and _marks_solo(node.value)
               and any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets)
               for node in module.body):
            found.append(file)
            continue
        for node in module.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if any(_marks_solo(decorator) for decorator in node.decorator_list):
                found.append(f"{file}::{node.name}")
            elif isinstance(node, ast.ClassDef):
                found += [f"{file}::{node.name}::{member.name}" for member in node.body
                          if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                          and any(_marks_solo(decorator) for decorator in member.decorator_list)]
    return found


def _under(nodeid: str, prefixes: list[str]) -> bool:
    return any(nodeid == prefix or nodeid.startswith((prefix + "::", prefix + "[")) for prefix in prefixes)


def _worker_parent(tree: Path, out: Path) -> Path:
    # #769：fullpytest 从 scratch 派生 --basetemp 和 TEMP。轨迹评测拒绝 Users 和仓库内的路径，
    # 但日志、选单、并图记录必须留在调用方指定的 --out。
    tree = tree.resolve()
    for parent in (out.resolve(), Path(tempfile.gettempdir()).resolve(), tree.parent, st.ROOT.parent):
        if any(part.lower() == "users" for part in parent.parts) or parent.is_relative_to(tree):
            continue
        if not any((path / ".git").exists() for path in (parent, *parent.parents)):
            return parent
    raise ValueError("请用 --out 指定仓库外且不含 Users 的目录")


def run_pytest(tree: Path, out: Path, nodeids: list[str], seconds: dict[str, float], workers: int,
               bytecode: Path, limit: float, instrument_run: bool = False, isolate=frozenset(), exclude=()) -> dict:
    if not nodeids:
        return {"workers": 0, "rc": 0, "failed": [], "counts": {}, "seconds": 0.0, "solo": None}
    # #764：标了 solo 的用例不占并行 worker 的时间，装箱时按 0 秒算；它们在所有 worker 结束后单独跑。
    hinted = solo_marked(tree, nodeids)
    if hinted:
        seconds = {nodeid: 0.0 if _under(nodeid, hinted) else value for nodeid, value in seconds.items()}
    original = fpp.gate.isolated_environment

    def with_selector(run_root, repo_root, proxy_url):
        environment = original(run_root, repo_root, proxy_url)
        instrument.install_selector(Path(run_root) / "guard")
        if instrument_run:
            instrument.install_probe(Path(run_root) / "guard")
        return environment

    out.mkdir(parents=True, exist_ok=True)
    groups, slot_names = {}, []
    for index, slot in enumerate(slots_for(nodeids, seconds, workers, set(isolate))):
        slot_names.append([])
        for position, members in enumerate(slot):
            name = f"w{index}" if position == 0 else f"w{index}-{position}"
            listed = out / f"select-{name}.txt"
            listed.write_text("".join(nodeid + "\n" for nodeid in members)
                              + "".join(f"-{nodeid}\n" for nodeid in exclude), encoding="utf-8", newline="\n")
            probe = ["-p", "tia_pytest"] if instrument_run else []
            groups[name] = [*probe, "-p", "tia_select", f"--tia-select={listed}", "tests"]
            slot_names[-1].append(name)
    started = time.monotonic()
    # 只有一个并发槽时没有自己人抢核，solo 用例就地跑，省一个进程的启动。
    # 插桩时不行：就地跑的 worker 带着探针的审计钩子，500 节点用例 apply 慢一倍（#764）。
    leave_solo = len(slot_names) > 1 or instrument_run
    solo: list[str] = []
    fpp.gate.isolated_environment = with_selector
    try:
        parent = _worker_parent(tree, out)
        with tempfile.TemporaryDirectory(prefix="work-", dir=parent, ignore_cleanup_errors=True) as temporary:
            scratch = Path(temporary).resolve()
            with fpp.gate.BrowserDenyProxy(scratch / "proxy-events.jsonl") as proxy:
                if all(len(names) == 1 for names in slot_names):
                    executions = fpp.run_workers(tree, out, scratch, proxy.url, groups, limit, bytecode=bytecode,
                                                 leave_solo=leave_solo)
                else:
                    def run_slot(names: list[str]) -> dict[str, dict]:
                        done: dict[str, dict] = {}
                        for name in names:
                            done.update(fpp.run_workers(tree, out, scratch, proxy.url, {name: groups[name]}, limit,
                                                        bytecode=bytecode, leave_solo=leave_solo))
                        return done
                    executions = {}
                    with ThreadPoolExecutor(max_workers=len(slot_names), thread_name_prefix="tia-slot") as pool:
                        for done in pool.map(run_slot, slot_names):
                            executions.update(done)
                solo = sorted({nodeid for name in groups for nodeid in fpp.read_solo(scratch / name / fpp.SOLO_LIST)})
                if solo:
                    listed = out / "select-solo.txt"
                    listed.write_text("".join(nodeid + "\n" for nodeid in solo), encoding="utf-8", newline="\n")
                    probe = ["-p", "tia_pytest"] if instrument_run else []
                    groups["solo"] = [*probe, "-p", "tia_select", f"--tia-select={listed}", "tests"]
                    executions.update(fpp.run_workers(tree, out, scratch, proxy.url, {"solo": groups["solo"]}, limit,
                                                      bytecode=bytecode, solo=True))
            results = {name: fpp.worker_result(name, out, scratch, executions[name]) for name in groups}
            # tia_select 会 deselect，worker_result 的 incomplete 在这里总是有值，不能拿来判断。
            # 精确 node id 逐条选中：收集数不等于清单长度，就是有 solo 用例丢了或重复了。
            missing = None
            if solo and results["solo"]["collected"] != len(solo):
                missing = f"collected {results['solo']['collected']} of {len(solo)} solo tests"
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
              if result["rc"] not in (0, 1) or result.get("blocking_guard_events") or result.get("retry_events")
              or (name == "solo" and missing)]
    solo_run = None if not solo else {
        "nodeids": solo, "rc": results["solo"]["rc"], "failed": results["solo"]["failed"],
        "seconds": executions["solo"]["seconds"], "missing": missing}
    return {"workers": len(groups), "rc": 1 if failed or broken else 0, "failed": failed, "counts": counts,
            "broken": broken, "seconds": round(time.monotonic() - started, 1),
            "worker_seconds": {name: executions[name]["seconds"] for name in groups}, "solo": solo_run}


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


def apply_known_red(tests: dict, nodeids: list[str], tree: Path, graph_ids: set[str] | None = None,
                    ticket_state=None) -> dict:
    """已知红清单（tools/tia/known_red.py）：清单里的红单列、不算失败；转绿或清单本身有问题都算失败。

    清单按被测的树读：清单跟代码一起评审，删条目和修复应该在同一个提交里。
    """
    entries, problems = known_red.read_known_red(tree / known_red.LIST_RELATIVE)
    valid, more = known_red.check_known_red(entries, graph_ids, ticket_state)
    problems = problems + more
    split = known_red.split_known_red(tests["failed"], nodeids, valid)
    # worker 崩了就不知道哪些真跑过，不判转绿；崩溃本身已经判红。
    went_green = [] if tests.get("broken") else split["went_green"]
    ok = not split["others"] and not tests.get("broken") and not went_green and not problems
    return {"ok": ok, "failed": split["failed"], "went_green": went_green, "problems": problems,
            "listed": len(valid)}


def repo_scan_seconds() -> dict[str, float]:
    return {entry["nodeid"]: float(entry["seconds"]) for entry in planner.load_rules().get("repo_scan", ())}


def execute_layer(layer: str, result: dict, graph: st.Graph, tree: Path, out: Path, workers: int, bytecode: Path,
                  limit: float = 1800.0, instrument: bool = False, ticket_state=None) -> dict:
    started = time.monotonic()
    out.mkdir(parents=True, exist_ok=True)
    seconds = {nodeid: float(info["seconds"]) for nodeid, info in graph.tests.items() if info.get("seconds") is not None}
    # #745：整仓扫描守卫按 risk_rules.json 的秒数装箱。图里的是建图时无缓存、满载测的（重名守卫 8.2 s，
    # 热缓存约 2 s），照它装箱会让守卫各占一箱，其余测试挤进剩下的箱子。
    seconds.update(repo_scan_seconds())
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    checks = run_checks(result["L0"]["checks"], tree, env)
    layer_plan = result["L0"] if layer == "L0" else result["L1"]
    nodeids, commands = layer_plan["tests"], layer_plan.get("commands", [])
    # L0 有 10 秒预算，不为隔离多开进程；顺序掩盖的红留给 L1。
    isolate = set(layer_plan.get("isolate", ())) if layer == "L1" else set()
    tests = run_pytest(tree, out, nodeids, seconds, workers, bytecode, limit, instrument, isolate=isolate,
                       exclude=layer_plan.get("exclude", ()))
    listed = apply_known_red(tests, nodeids, tree, set(graph.tests) | set(graph.not_passed), ticket_state)
    ran = run_commands(commands, tree, out)
    ok = all(check["ok"] for check in checks) and listed["ok"] and all(item["rc"] == 0 for item in ran)
    return {"layer": layer, "ok": ok, "checks": checks, "tests": tests, "known_red": listed, "commands": ran,
            "selected": len(nodeids), "wall_seconds": round(time.monotonic() - started, 1)}


def plan_within(budget: float, *args) -> dict | None:
    """超时返回 None。用线程而不是子进程：图已经载入，子进程要再载一次；没跑完的守护线程随进程退出。"""
    box: dict = {}

    def work() -> None:
        try:
            box["result"] = planner.plan(*args)
        except BaseException as error:  # noqa: BLE001 - 原样交回主线程抛出
            box["error"] = error
    thread = threading.Thread(target=work, name="tia-plan", daemon=True)
    thread.start()
    thread.join(budget)
    if thread.is_alive():
        return None
    if "error" in box:
        raise box["error"]
    return box["result"]


def changed_paths(rows) -> list[str]:
    return sorted({path for row in rows for path in row[1:] if path})


def scan_then_fall_back(summary: dict, scans: list[str], tree: Path, out: Path | None, workers: int,
                        bytecode: Path) -> int:
    """L0 交给 fast 档前先跑命中的整仓扫描守卫：它们不依赖图，fast 档也不含（#730 eb525322 就这样漏了 #471 守卫）。

    fast 档自己会跑的不重复跑。红了返回 1，不再跑 fast；绿了返回 3。
    """
    pending = [nodeid for nodeid in scans if not planner._entry_matches(nodeid, planner.FAST_GATE_TESTS)]
    if pending:
        target = (out or Path(tempfile.mkdtemp(prefix="tia-scan-"))).resolve()
        tests = run_pytest(tree, target, pending, repo_scan_seconds(), workers, bytecode, 600.0)
        listed = apply_known_red(tests, pending, tree)
        summary["repo_scan"] = {"tests": pending, "out": str(target), "failed": tests["failed"],
                                "seconds": tests["seconds"], "known_red": listed}
        if not listed["ok"]:
            print(json.dumps(summary, ensure_ascii=False))
            return 1
    print(json.dumps({**summary, "exit": EXIT_FULL}, ensure_ascii=False))
    return EXIT_FULL


def checks_only(graph: st.Graph, base: str | None, head: str, tree: Path, budget: float) -> tuple[int, dict, list]:
    rows = st.changed_files(base or graph.commit, head)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    checks = run_checks(planner.per_file_checks(rows, base or graph.commit), tree, env)
    summary = {"level": None, "full": [f"依赖图规划超过 L0 预算 {budget:g} s：只做了逐文件检查，测试交给 fast 档"],
               "alarms": [], "docs_only": False, "forced_suites": [], "checks": checks}
    scans = planner.repo_scan_tests(planner.load_rules(), changed_paths(rows))["L0"]
    if not all(check["ok"] for check in checks):
        return 1, summary, []
    return EXIT_FULL, summary, scans


def run_sharded_full(tree: Path, out: Path) -> dict:
    """L1 选中过半时的两套插桩全量。只建图不安装：这棵树还没合入，合入后再换图。"""
    target = out / "full"
    log = out / "l2_full.log"
    out.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-B", str(HERE / "l2_full.py"), str(tree), "--output-dir", str(target), "--no-install"]
    started = time.monotonic()
    with log.open("w", encoding="utf-8") as handle:
        rc = subprocess.run(command, cwd=tree, stdout=handle, stderr=subprocess.STDOUT).returncode
    return {"rc": rc, "output": str(target), "log": str(log), "seconds": round(time.monotonic() - started, 1),
            "merge": f"python -B tools/tia/merge_graph.py --commit <合入提交> --from {target}"}


def write_merge_record(out: Path, graph: st.Graph, result: dict, head: str, ok: bool,
                       known_red_failed: list[str] = ()) -> None:
    """merge_graph.py 并图前要核对的事实：按哪张图、从哪个 base 选的，测的是哪棵树，环境是什么。"""
    node = fpp.gate.trusted_node_executable()
    node_version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip() if node else ""
    record = {"layer": "L1", "instrumented": True, "ok": ok, "full": result["full"], "graph_commit": graph.commit,
              "base": result["base"], "head": head,
              "head_tree": st.tia_git("rev-parse", f"{head}^{{tree}}").strip(),
              "selected": result["L1"]["tests"], "known_red": sorted(known_red_failed),
              "l2_only_deferred": result.get("l2_only_deferred", []),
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
    parser.add_argument("--workers", type=int, help=f"默认 L0 {L0_WORKERS}、L1 {L1_WORKERS}")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-instrument", action="store_true", help="L1 不装探针（跑完不能并图）")
    args = parser.parse_args(argv)
    workers = args.workers or (L0_WORKERS if args.layer == "L0" else L1_WORKERS)
    store = common_dir()
    tree = args.tree.resolve()
    graph_path = args.graph or store / "graph.json.gz"
    head = st.tia_git("rev-parse", args.head).strip()
    try:
        # 显式 --graph 和回放都是「就用这张图」，不换祖先图。
        graph = st.Graph(graph_path) if args.graph or args.replay else st.load_graph(store, head)
    except st.GRAPH_READ_ERRORS as error:
        summary = {"full": [f"依赖图 {graph_path} 读不出：{type(error).__name__}: {error}"]}
        if args.layer == "L1":
            print(json.dumps({"exit": EXIT_FULL, **summary}, ensure_ascii=False))
            return EXIT_FULL
        # 没有图就没有图的提交：扫描守卫只看这次提交本身的改动。
        changed = changed_paths(st.changed_files(args.base or "HEAD", head))
        scans = planner.repo_scan_tests(planner.load_rules(), changed)["L0"]
        return scan_then_fall_back(summary, scans, tree, args.out, workers, store / "pycache")
    plan_args = (graph, args.base, head, args.raise_to, args.replay)
    # L1 本身要跑几分钟，等规划不设上限。
    result = plan_within(PLAN_BUDGET_SECONDS, *plan_args) if args.layer == "L0" else planner.plan(*plan_args)
    if result is None:
        code, summary, scans = checks_only(graph, args.base, head, tree, PLAN_BUDGET_SECONDS)
        if code != EXIT_FULL:
            print(json.dumps(summary, ensure_ascii=False, indent=1 if args.json else None))
            return code
        return scan_then_fall_back(summary, scans, tree, args.out, workers, store / "pycache")
    summary = {"level": result["level"], "full": result["full"], "alarms": result["alarms"],
               "docs_only": result["docs_only"], "forced_suites": result["forced_suites"],
               "l2_only_deferred": result.get("l2_only_deferred", []),
               "graph_commit": graph.commit, "graph": str(graph.path)}
    # L0 回退时不用图里记下的 fast 门禁测试凑数：图过期时那份清单本身就旧了，交给调用方跑真正的 fast 档。
    if result["full"] and args.layer == "L0":
        return scan_then_fall_back(summary, result["L0"]["repo_scan"], tree, args.out, workers, store / "pycache")
    if result["full"] and result["L1"] is not None:
        print(json.dumps({**summary, "exit": EXIT_FULL}, ensure_ascii=False))
        return EXIT_FULL
    if args.layer == "L1" and result["L1"] is not None and result["L1"].get("sharded_full"):
        summary["sharded_full"] = result["L1"]["sharded_full"]
        if args.out:
            out = args.out.resolve()
        else:
            parent = _worker_parent(tree, Path(tempfile.gettempdir()))
            out = Path(tempfile.mkdtemp(prefix="tia-run-", dir=parent))
        summary["run"] = run_sharded_full(tree, out)
        rc = summary["run"]["rc"]
        if rc == EXIT_LOW_DISK:
            summary["not_run"] = f"磁盘余量不足，分片全量没有运行（见 {summary['run']['log']}）：腾出空间后重跑"
            print(json.dumps({**summary, "exit": EXIT_LOW_DISK}, ensure_ascii=False))
            return EXIT_LOW_DISK
        if rc not in (0, 1):
            summary["full"] = [f"分片全量没跑起来（l2_full 退出码 {rc}，见 {summary['run']['log']}）：交回两套全量"]
            print(json.dumps({**summary, "exit": EXIT_FULL}, ensure_ascii=False))
            return EXIT_FULL
        print(json.dumps(summary, ensure_ascii=False, indent=1 if args.json else None))
        return rc
    if args.layer == "L1" and result["L1"] is None:
        summary["skipped"] = "只改文档或注释：L1 不跑"
    else:
        out = (args.out or Path(tempfile.mkdtemp(prefix="tia-run-"))).resolve()
        summary["out"] = str(out)
        instrumented = args.layer == "L1" and not args.no_instrument
        # L0 不联网（提交时不能因为 gh 没登录卡住）；L1 查票状态，票关了条目还在就判红。
        ticket_state = known_red.ticket_state_from_gh if args.layer == "L1" else None
        summary["run"] = execute_layer(args.layer, result, graph, tree, out,
                                       workers, store / "pycache", instrument=instrumented,
                                       ticket_state=ticket_state)
        if instrumented:
            write_merge_record(out, graph, result, head, summary["run"]["ok"],
                               summary["run"]["known_red"]["failed"])
    print(json.dumps(summary, ensure_ascii=False, indent=1 if args.json else None))
    run = summary.get("run")
    return 0 if run is None or run["ok"] else 1


if __name__ == "__main__":
    sys.exit(_run_selected_main())
