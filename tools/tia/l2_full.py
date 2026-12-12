#!/usr/bin/env python3
"""#694 L2 安全网一键脚本：两套插桩全量 → 依赖图 → 满足条件才替换共享图。

    python -B tools/tia/l2_full.py TREE --output-dir DIR [--attributed FILE] [--durations FILE] [--background]
    python -B tools/tia/l2_full.py TREE --output-dir DIR --reuse --attributed FILE
    python -B tools/tia/l2_full.py TREE --output-dir DIR --no-install   # L1 回退全量：合入前跑，合入后并图

TREE 必须是干净的 LF 工作树（通常是 main 的检出）。DIR 在工作树外。
--background  脱离当前终端在后台跑，立即返回；输出在 DIR/l2.log。
--reuse       不再跑全量，用 DIR 里已有的结果重新判定和安装（归因写好后用）。
--attributed  JSON：{nodeid: "#票号 说明"}，列出已归因到票的红用例。
--no-install  只建图不安装；合入后用 `merge_graph.py --commit <合入提交> --from DIR` 换上这张图。

进度逐行追加到 DIR/progress，最后一行总是 `end ...`。产物：DIR/l2-<suite>-<sha>/（全量原样输出）、
DIR/graph.json.gz、DIR/seed/durations.json（本次分片实测耗时，供刷新分片权重）、DIR/decision.json。

替换规则（ADR 0031）：两套全量都给出结论（rc 0 或 1、没有坏分片、没有策略违规），
复跑后仍红的用例全部在 --attributed 里，才把图装到 `git rev-parse --git-common-dir`/tia/graph.json.gz，
旧图留作 graph.prev.json.gz，graphs/ 下另存最近 8 份（#768）。否则保留旧图，未归因清单写进 DIR/decision.json。
fullpytest 判的 .loadonly 要再逐条在新进程里单独跑一次（结果在 DIR/alone.json）：
仍红的算红、要归因；单独能过的才算 loadonly，只记进 decision.json，不挡换图。
回到 xfail 标记判出的预期失败（写了 raises 时异常须匹配，不要求 strict）算能过：pytest 不把它记为失败，rc 是 0（#750）。
已知红清单（tools/tia/known_red.json）里有效条目的红按条目的票号归因，转绿的列进 decision.json 要求删条目。
risk_rules.json 里 l2_only 的用例红了，从旧图 meta.increments 列出选中过它却推迟的合入，供归因。
退出码：0 已安装（--no-install 时为可安装）；1 保留旧图；2 前置条件不满足或用法错误；
75 磁盘余量不足，全量没有运行（#746）：不记红、不记绿、不装图，腾出空间后重跑；
对报过 75 的目录用 --reuse 也返回 75。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parents[1]))

import firefly_json_io  # noqa: E402
import run_selected  # noqa: E402

SUITES = ("nonagent", "agent")
# 开发者终端里的这些变量会把全量指向真实项目目录或改变编码；两套全量和阶段 2 的插桩全量一样清掉。
SCRUBBED_ENV = ("PYTHONUTF8", "PI_PACKAGE_DIR", "FIREFLY_PROJECTS_ROOT", "FIREFLY_RUNTIME_ROOT", "FIREFLY_TEST_MODE")


def _l2_git(tree: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=tree, check=True,
                          capture_output=True, text=True, encoding="utf-8").stdout


def tree_problems(tree: Path) -> list[str]:
    problems = []
    dirty = _l2_git(tree, "status", "--porcelain").splitlines()
    if dirty:
        problems.append(f"工作树不干净：{len(dirty)} 项，如 {dirty[0].strip()}")
    crlf = []
    for line in _l2_git(tree, "ls-files", "--eol").splitlines():
        if "\t" not in line:
            continue
        head, path = line.split("\t", 1)
        index, work, *attr = head.split()
        # 只拦 autocrlf 转出来的 CRLF：.gitattributes 要求 eol=crlf 的（.bat）和入库就是 CRLF 的，
        # 工作树字节和提交一致，全量测的就是它们。
        if work in {"w/crlf", "w/mixed"} and work[2:] != index[2:] and "eol=crlf" not in " ".join(attr):
            crlf.append(path)
    if crlf:
        problems.append(f"工作树有 CRLF 文件：{len(crlf)} 个，如 {crlf[0]}")
    return problems


def store_dir(tree: Path) -> Path:
    return (tree / _l2_git(tree, "rev-parse", "--git-common-dir").strip()).resolve() / "tia"


def load_attributed(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(value, str) and value.strip() for value in data.values()):
        raise ValueError(f"{path}: 每条红用例都要写明归因的票号")
    return data


def suite_report(output: Path, label: str) -> dict | None:
    """fullpytest_par 的结论；没有 .done 就是没有结论。"""
    run = output / label
    if not (run / f"{label}.done").is_file():
        return None
    report = json.loads((run / f"{label}.json").read_text(encoding="utf-8"))

    def ids(suffix: str) -> list[str]:
        path = run / f"{label}.{suffix}"
        return [line for line in path.read_text(encoding="utf-8").splitlines() if line] if path.is_file() else []

    return {"rc": report.get("rc"), "new": ids("new"), "loadonly": ids("loadonly"),
            "broken": report.get("broken_shards") or [], "policy_violation": bool(report.get("policy_violation"))}


def run_alone(tree: Path, out: Path, nodeid: str) -> dict:
    result = run_selected.run_pytest(tree, out, [nodeid], {}, 1, store_dir(tree) / "pycache", 600.0)
    return {"rc": result["rc"], "failed": result["failed"], "seconds": result["seconds"]}


def rerun_alone(tree: Path, output: Path, nodeids: list[str], runner=run_alone) -> dict[str, dict]:
    """每条一个新进程，串行跑：L2 在后台，不抢别人的进程名额。已有结果的不重跑（--reuse）。"""
    path = output / "alone.json"
    done = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    for nodeid in nodeids:
        if nodeid in done:
            continue
        result = runner(tree, output / "alone" / f"{len(done):03d}", nodeid)
        # 无结论（rc 不是 0）一律按红：没证明单独能过，就不能当成只在满载时红。
        done[nodeid] = {**result, "red": result["rc"] != 0}
        firefly_json_io.write_json_atomic(path, done, indent=1)
    return {nodeid: done[nodeid] for nodeid in nodeids}


def l2_decision(reports: dict[str, dict | None], attributed: dict[str, str],
                alone: dict[str, dict] | None = None) -> dict:
    reasons, reds, loadonly = [], [], []
    for suite, report in reports.items():
        if report is None:
            reasons.append(f"{suite}: 全量没有结论")
            continue
        if report["rc"] not in (0, 1) or report["broken"] or report["policy_violation"]:
            reasons.append(f"{suite}: 全量不完整（rc={report['rc']} 坏分片={report['broken']} "
                           f"策略违规={report['policy_violation']}）")
            continue
        # 单独重跑通过的是 loadonly（只在满载时红），不算漏检、不挡换图；归 #691 一类的稳定性票。
        if report["rc"] == 1 and not report["new"] and not report["loadonly"]:
            reasons.append(f"{suite}: 全量判红但没有红用例清单")
        reds.extend(report["new"])
        loadonly.extend(report["loadonly"])
    # fullpytest 的复跑把红用例放在同一个进程里接着跑，前面的用例会替后面的把进程状态预热好：
    # #699 的共享 TLS context 让 wire_583 的 7 条被误判成 loadonly。新进程里单独仍红的就是红。
    alone = alone or {}
    red_alone = sorted({nodeid for nodeid in loadonly if alone.get(nodeid, {}).get("red")})
    reds.extend(red_alone)
    loadonly = [nodeid for nodeid in loadonly if nodeid not in red_alone]
    unattributed = sorted(red for red in set(reds) if red not in attributed)
    if unattributed:
        reasons.append(f"{len(unattributed)} 条红用例没有归因到票")
    return {"install": not reasons, "reasons": reasons, "reds": sorted(set(reds)),
            "attributed": {red: attributed[red] for red in sorted(set(reds)) if red in attributed},
            "unattributed": unattributed, "loadonly": sorted(set(loadonly)), "red_alone": red_alone}


def known_red_report(tree: Path, reports: dict[str, dict | None], ticket_state=None) -> dict:
    """已知红清单在 L2 的结论。两套全量都完整才判转绿：缺一套就不知道它跑没跑。"""
    known = run_selected.known_red
    entries, problems = known.read_known_red(tree / known.LIST_RELATIVE)
    valid, more = known.check_known_red(entries, None, known.ticket_state_from_gh if ticket_state is None
                                        else ticket_state)
    complete = all(report is not None and report["rc"] in (0, 1) and not report["broken"]
                   for report in reports.values())
    reds = {nodeid for report in reports.values() if report for nodeid in report["new"] + report["loadonly"]}
    listed = {entry["nodeid"]: f"#{entry['ticket']}（已知红清单）" for entry in valid}
    return {"attributed": listed, "red": sorted(set(listed) & reds),
            "went_green": sorted(set(listed) - reds) if complete else [], "problems": problems + more}


def l2_only_suspects(reds: list[str], rules: dict, graph_path: Path) -> dict[str, list[str]]:
    """l2_only 用例的红对应的嫌疑合入：旧图以来 L1 选中了它却推迟到 L2 的那些。"""
    wanted = {entry["nodeid"] for entry in rules.get("l2_only", ())} & set(reds)
    if not wanted:
        return {}
    increments = []
    if graph_path.is_file():
        with gzip.open(graph_path, "rb") as handle:
            increments = json.loads(handle.read()).get("meta", {}).get("increments", [])
    return {nodeid: [item["commit"] for item in increments if nodeid in item.get("l2_only", ())]
            for nodeid in sorted(wanted)}


def not_run_decision(suite: str, console: Path) -> dict:
    # 不写 reds/loadonly：没有运行就没有红绿，空清单会被读成绿。
    return {"install": False,
            "not_run": f"磁盘余量不足，未运行（{suite} 的 fullpytest_par 退出码 {run_selected.EXIT_LOW_DISK}，"
                       f"详情见 {console}）",
            "reasons": [f"{suite}: 磁盘余量不足，全量没有运行"]}


def install_graph(graph: Path, store: Path) -> Path:
    store.mkdir(parents=True, exist_ok=True)
    with gzip.open(graph) as handle:
        commit = json.loads(handle.read())["commit"]
    target = store / "graph.json.gz"
    staged = store / f"graph.{os.getpid()}.tmp"
    shutil.copyfile(graph, staged)
    if target.is_file():
        shutil.copyfile(target, store / "graph.prev.json.gz")
    # 同目录 replace：并发的 L0 要么读到旧图要么读到新图，不会读到半张图。
    os.replace(staged, target)
    keep_history(graph, commit, store)
    return target


def keep_history(graph: Path, commit: str, store: Path) -> None:
    """另存一份 graphs/<提交>.json.gz，只留最近 GRAPH_HISTORY 份，供落后 main 的分支找祖先图（#768）。"""
    st = run_selected.st
    history = store / "graphs"
    history.mkdir(exist_ok=True)
    staged = history / f"{commit}.{os.getpid()}.tmp"
    shutil.copyfile(graph, staged)
    # 新旧按 mtime 认。Windows 时钟粒度粗，连着装两张图可能落在同一时刻，强制比已有的都新。
    stamps = st.history_stamps(store)
    stamp = max(time.time_ns(), stamps[0][0] + 1 if stamps else 0)
    os.utime(staged, ns=(stamp, stamp))
    os.replace(staged, history / f"{commit}.json.gz")
    for stale in st.history_graphs(store)[st.GRAPH_HISTORY:]:
        try:
            stale.unlink()
        except OSError:
            pass  # Windows 上并发的 L0 正在读；当前图已经装好，多留的这份下次装图再清


def l2_commands(tree: Path, output: Path, rules: dict) -> tuple[list[dict], list[str]]:
    """套件标了 "l2": true 的命令在 L2 也跑。validate_model_specs 只在 L1 跑时，main 上红了 L2 也拦不住。

    要显式选入、不是全跑：路径套件的浏览器命令和便携版自检按 ADR 0031 不进 L2。
    """
    commands = []
    for suite in rules["suites"].values():
        for command in suite.get("commands", []) if suite.get("l2") else []:
            if command not in commands:
                commands.append(command)
    folder = output / "commands"
    folder.mkdir(parents=True, exist_ok=True)
    ran = run_selected.run_commands(commands, tree, folder)
    return ran, [f"命令红（rc={item['rc']}，见 {item['log']}）：{' '.join(item['command'])}" for item in ran if item["rc"]]


def conclude(decision: dict, graph: Path | None, store: Path, install: bool) -> dict:
    if graph is not None and decision["install"]:
        if install:
            decision["installed"] = str(install_graph(graph, store))
        else:
            decision["built"] = str(graph)
    return decision


class Progress:
    def __init__(self, path: Path) -> None:
        self.path = path

    def __call__(self, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {message}"
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
        print(line, flush=True)


def run_instrumented_suite(tree: Path, output: Path, label: str, suite: str, durations: Path | None) -> int:
    command = [sys.executable, "-B", str(HERE / "run_full.py"), str(tree), label, "--output-dir", str(output),
               "--suite", suite]
    if durations is not None:
        command += ["--durations", str(durations)]
    environment = {key: value for key, value in os.environ.items() if key not in SCRUBBED_ENV}
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    with (output / f"{label}.console.log").open("w", encoding="utf-8") as console:
        return subprocess.run(command, cwd=tree, env=environment, stdout=console, stderr=subprocess.STDOUT).returncode


def build_graph(output: Path, labels: list[str], commit: str) -> Path:
    metas = [json.loads((output / label / "tia-meta.json").read_text(encoding="utf-8")) for label in labels]
    if any(meta != metas[0] for meta in metas):
        raise RuntimeError(f"两套全量的环境不一致：{metas}")
    if metas[0]["commit"] != commit:
        raise RuntimeError(f"全量跑的是 {metas[0]['commit']}，不是 {commit}")
    runs = sorted(path for label in labels for path in (output / label / "tia").iterdir() if path.is_dir())
    graph = output / "graph.json.gz"
    command = [sys.executable, "-B", str(HERE / "build_graph.py"), "--commit", commit, "--out", str(graph),
               "--meta", f"python={metas[0]['python']}", "--meta", f"node={metas[0]['node']}",
               "--meta", "complete=1", *map(str, runs)]
    subprocess.run(command, check=True, capture_output=True)
    return graph


def seed_durations(output: Path, labels: list[str]) -> None:
    # 只要分片日志：分片权重给分片装箱用，solo 用例（#764）不进分片，<label>-solo.log 也匹配 -s*。
    logs = sorted(log for label in labels for log in (output / label).glob(f"{label}-s*.log")
                  if log.stem[len(label) + 2:].isdigit())
    seed = output / "seed"
    if logs and not (seed / "durations.json").exists():
        subprocess.run([sys.executable, "-B", str(HERE.parent / "fullpytest_par.py"), "--seed", *map(str, logs),
                        "--output-dir", str(seed)], check=True, capture_output=True)


def detach(argv: list[str], output: Path) -> int:
    command = [sys.executable, "-B", str(Path(__file__).resolve()), *[arg for arg in argv if arg != "--background"]]
    # 不用 DETACHED_PROCESS：没有控制台的子进程再起 git 时各自新建控制台，git 偶发以 0xC000013A 退出，
    # 后台的 L2 会死在 tree_problems 里。隐藏控制台由后代继承，也不随启动它的终端关闭。
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
    with (output / "l2.log").open("a", encoding="utf-8") as log:
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 creationflags=flags, start_new_session=os.name != "nt")
    print(json.dumps({"pid": child.pid, "progress": str(output / "progress"), "log": str(output / "l2.log")},
                     ensure_ascii=False))
    return 0


def _l2_full_main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tree", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--attributed", type=Path)
    parser.add_argument("--durations", type=Path, help="分片权重（默认用仓库里的 tools/fullpytest_durations.json）")
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--no-install", action="store_true")
    parser.add_argument("--background", action="store_true")
    args = parser.parse_args(argv)
    tree = args.tree.resolve(strict=True)
    output = args.output_dir.resolve()
    if output.is_relative_to(tree):
        parser.error("--output-dir 必须在工作树外")
    problems = tree_problems(tree)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 2
    attributed = load_attributed(args.attributed)
    output.mkdir(parents=True, exist_ok=True)
    if args.background:
        return detach(argv, output)

    commit = _l2_git(tree, "rev-parse", "HEAD").strip()
    labels = [f"l2-{suite}-{commit[:8]}" for suite in SUITES]
    store = store_dir(tree)
    progress = Progress(output / "progress")
    lock = store / "l2.lock"
    store.mkdir(parents=True, exist_ok=True)
    try:
        with lock.open("x", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()} {commit} {output}\n")
    except FileExistsError:
        progress(f"refused: 另一个 L2 正在跑（{lock}，确认它已退出后删掉再跑）")
        progress("end")
        return 2
    try:
        progress(f"start head={commit[:8]} reuse={args.reuse}")
        previous = output / "decision.json"
        if args.reuse and previous.is_file():
            refused = json.loads(previous.read_text(encoding="utf-8")).get("not_run")
            if refused:
                # --reuse 不重跑，上次拒跑的那套仍然没有结果；退成 1 就和「有红、保留旧图」分不开。
                progress(f"not_run: {refused}；--reuse 不重跑，腾出空间后去掉 --reuse 重跑")
                return run_selected.EXIT_LOW_DISK
        for suite, label in zip(SUITES, labels):
            if args.reuse:
                continue
            started = time.monotonic()
            rc = run_instrumented_suite(tree, output, label, suite, args.durations)
            progress(f"{suite} rc={rc} {time.monotonic() - started:.0f}s")
            if rc == run_selected.EXIT_LOW_DISK:
                # 另一套会被同一块盘拒掉，不再跑。
                decision = not_run_decision(suite, output / f"{label}.console.log")
                firefly_json_io.write_json_atomic(output / "decision.json", decision, indent=1)
                progress(f"not_run: {decision['not_run']}；不记红、不记绿、不装图")
                return run_selected.EXIT_LOW_DISK
        reports = dict(zip(SUITES, (suite_report(output, label) for label in labels)))
        candidates = sorted({nodeid for report in reports.values() if report for nodeid in report["loadonly"]})
        alone = rerun_alone(tree, output, candidates)
        if candidates:
            progress(f"alone {len(candidates)} 条 loadonly 在新进程单独重跑："
                     f"{sum(result['red'] for result in alone.values())} 条仍红")
        listed = known_red_report(tree, reports)
        decision = l2_decision(reports, {**listed["attributed"], **attributed}, alone)
        decision["known_red"] = {key: listed[key] for key in ("red", "went_green", "problems")}
        decision["commands"], command_reds = l2_commands(tree, output, run_selected.planner.load_rules())
        if command_reds:
            progress("；".join(command_reds))
            decision["install"], decision["reasons"] = False, [*decision["reasons"], *command_reds]
        decision["l2_only_suspects"] = l2_only_suspects(decision["reds"], run_selected.planner.load_rules(),
                                                        store / "graph.json.gz")
        if listed["went_green"] or listed["problems"]:
            progress(f"known_red 转绿 {len(listed['went_green'])} 条、清单问题 {len(listed['problems'])} 条："
                     "见 decision.json，删或改条目")
        graph = None
        if all(report is not None and report["rc"] in (0, 1) for report in reports.values()):
            seed_durations(output, labels)
            graph = build_graph(output, labels, commit)
            progress(f"graph {graph} {graph.stat().st_size} bytes")
        decision = conclude(decision, graph, store, install=not args.no_install)
        firefly_json_io.write_json_atomic(output / "decision.json", decision, indent=1)
        if decision.get("installed") or decision.get("built"):
            done = "installed" if decision.get("installed") else "built"
            progress(f"{done} {decision[done]} reds={len(decision['reds'])} 全部已归因 "
                     f"loadonly={len(decision['loadonly'])}")
            return 0
        progress("kept: 保留旧图；" + "；".join(decision["reasons"]))
        return 1
    finally:
        lock.unlink(missing_ok=True)
        progress("end")


if __name__ == "__main__":
    raise SystemExit(_l2_full_main())
