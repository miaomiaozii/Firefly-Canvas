#!/usr/bin/env python3
"""#694 合入后把这次合入跑出的依赖并进共享依赖图，图的提交号前移到合入提交（ADR 0031「增量并图」）。

    python -B tools/tia/merge_graph.py --commit MERGED [--from RUN_DIR] [--store DIR]

RUN_DIR 两种：
  run_selected.py --layer L1 的输出（有 tia-run.json）：重跑过的测试换成新边，其余测试的旧边原样保留；
  l2_full.py --no-install 的输出（有 decision.json 和 graph.json.gz）：L1 回退两套全量时，整图换成那张新图。
不给 --from：只在这次合入不用跑 L1（只改文档或注释）时前移提交号。
退出码：0 已前移；2 用法错；3 拒绝，图原样不动（下一次选择从旧提交算 diff，只多选不漏选，L2 重建时归位）。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import build_graph  # noqa: E402
import l2_full  # noqa: E402
import select_tests as st  # noqa: E402

EXIT_REFUSED = 3
PATH_KINDS = ("r", "d", "s", "a", "m")
# 只留最近这么多次增量的记录：够追查最近一次 L2 之后的来历，图不会随合入次数无限变大。
KEEP_INCREMENTS = 50


def read_graph(path: Path) -> dict:
    with gzip.open(path, "rb") as handle:
        return json.loads(handle.read())


def write_graph(graph: dict, path: Path) -> None:
    data = json.dumps(graph, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(path, "wb", compresslevel=6) as handle:
        handle.write(data)


def increment_problems(graph: dict, record: dict, merged_tree: str) -> list[str]:
    """增量并图的前提。任何一条不成立，重跑的边就不能代表合入后的代码，只能拒绝。"""
    problems = []
    if record.get("layer") != "L1" or not record.get("instrumented"):
        problems.append("不是插桩的 L1 运行记录")
    if not record.get("ok"):
        problems.append("L1 没有通过")
    if record.get("full"):
        problems.append("L1 命中回退规则，应该用两套全量的整图")
    if record.get("graph_commit") != graph["commit"]:
        problems.append(f"L1 选测之后依赖图已前移：L1 用的 {str(record.get('graph_commit'))[:10]}，"
                        f"现在是 {graph['commit'][:10]}；变基后重跑 L1")
    if record.get("base") != graph["commit"]:
        # base 比图新会漏掉中间提交的改动；比图旧也说不清选的是哪段 diff。
        problems.append(f"L1 的 base {str(record.get('base'))[:10]} 不是依赖图提交 {graph['commit'][:10]}")
    if record.get("head_tree") != merged_tree:
        problems.append("合入提交的树和 L1 测过的树不同")
    meta = graph.get("meta", {})
    ran = record.get("meta", {})
    for key, label in (("python", "Python"), ("node", "Node")):
        if meta.get(key) and ran.get(key) != meta[key]:
            problems.append(f"L1 的 {label} {ran.get(key)} 与构图时 {meta[key]} 不同")
    return problems


def _covered(nodeid: str, entries: set[str], files: set[str]) -> bool:
    return nodeid in entries or nodeid.split("::", 1)[0] in files


def dropped_tests(graph: dict, partial: dict, record: dict, rows) -> set[str]:
    """合入后已经不存在的测试：所在文件被删或改名走了，或者 L1 选中了却没再收集到。"""
    gone_files = {old for status, old, new in rows if old and (status == "D" or (status == "R" and old != new))}
    entries = set(record.get("selected", ()))
    whole_files = {entry for entry in entries if "::" not in entry}
    rerun = set(partial["tests"])
    return {nodeid for nodeid in graph["tests"]
            if nodeid.split("::", 1)[0] in gone_files
            or (nodeid not in rerun and _covered(nodeid, entries, whole_files))}


def merge_increment(old: dict, partial: dict, commit: str, dropped: set[str], deferred=()) -> dict:
    paths = list(old["paths"])
    path_index = {value.lower(): index for index, value in enumerate(paths)}
    functions = [list(value) for value in old["functions"]]
    function_index = {(file, qualname): index for index, (file, qualname) in enumerate(functions)}

    def path_id(value: str) -> int:
        found = path_index.get(value.lower())
        if found is None:
            found = path_index[value.lower()] = len(paths)
            paths.append(value)
        return found

    def function_id(file: str, qualname: str) -> int:
        key = (paths[path_id(file)], qualname)
        found = function_index.get(key)
        if found is None:
            found = function_index[key] = len(functions)
            functions.append(list(key))
        return found

    remapped = {}
    for name, deps in partial["contexts"].items():
        out = {}
        for kind, values in deps.items():
            if kind == "f":
                out[kind] = {function_id(*partial["functions"][value]) for value in values}
            elif kind in PATH_KINDS:
                out[kind] = {path_id(partial["paths"][value]) for value in values}
            elif kind == "R":
                out[kind] = {(path_id(partial["paths"][pid]), path_id(partial["paths"][reader]), qualname)
                             for pid, reader, qualname in values}
            else:
                out[kind] = set(values)
        remapped[name] = out

    rerun = set(partial["tests"])
    contexts = {name: deps for name, deps in old["contexts"].items()}
    for name, deps in remapped.items():
        own = name.startswith("item:") and name[5:] in rerun
        if own or name not in contexts:
            merged = deps
        else:
            # 模块、类、会话、进程级上下文可能还被没重跑的测试共用：只并不换，多出的边只会多选。
            merged = {kind: set(map(tuple, values)) if kind == "R" else set(values)
                      for kind, values in contexts[name].items()}
            for kind, values in deps.items():
                merged.setdefault(kind, set()).update(values)
        contexts[name] = {kind: sorted(list(value) for value in values) if kind == "R" else sorted(values)
                          for kind, values in merged.items() if values}

    tests = {nodeid: info for nodeid, info in old["tests"].items() if nodeid not in dropped and nodeid not in rerun}
    tests.update(partial["tests"])
    used = {ctx for info in tests.values() for ctx in info["ctx"]}
    contexts = {name: deps for name, deps in contexts.items() if name in used}
    not_passed = {nodeid: state for nodeid, state in old.get("not_passed", {}).items()
                  if nodeid in tests and nodeid not in rerun}
    not_passed.update(partial.get("not_passed", {}))
    meta = dict(old.get("meta", {}))
    meta["full_commit"] = meta.get("full_commit", old["commit"])
    increment = {"commit": commit, "from": old["commit"], "tests": len(rerun)}
    # L1 选中却推迟到 L2 的用例：L2 里它们红了，l2_full.py 用这里列出嫌疑合入。
    if deferred:
        increment["l2_only"] = sorted(deferred)
    meta["increments"] = [*meta.get("increments", []), increment][-KEEP_INCREMENTS:]
    return {**old, "commit": commit, "meta": meta, "paths": paths, "functions": functions, "contexts": contexts,
            "tests": dict(sorted(tests.items())), "not_passed": dict(sorted(not_passed.items())),
            "collect_seconds": {**old.get("collect_seconds", {}), **partial.get("collect_seconds", {})}}


def partial_from_run(run: Path, commit: str) -> dict:
    builder = build_graph.Builder()
    # 只跑命令的 L1（如只改 chat-dock）没有 pytest、没有 tia/：没有重跑的测试，并图只前移提交号。
    runs = sorted(path for path in (run / "tia").iterdir() if path.is_dir()) if (run / "tia").is_dir() else []
    for index, root in enumerate(runs):
        # 进程上下文名带运行标签：不能和旧图里同名的 proc@<n> 撞上。
        builder.load_run(root, f"{commit[:12]}.{index}")
    return builder.graph(commit)


def advance_without_rerun(target: Path, commit: str) -> list[str]:
    import plan as planner

    graph = st.Graph(target)
    result = planner.plan(graph, graph.commit, commit, replay=True)
    if result["full"]:
        return ["这次合入命中回退规则，要用两套全量的整图（l2_full.py --no-install）"]
    if result["L1"] is not None:
        return ["这次合入要跑 L1：用 --from 给出插桩 L1 的输出"]
    return []


def _merge_graph_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", required=True, help="合入后的提交（main 上的新 HEAD）")
    parser.add_argument("--from", dest="source", type=Path, help="插桩 L1 或 l2_full.py --no-install 的输出目录")
    parser.add_argument("--store", type=Path, help="图所在目录，默认 <git-common-dir>/tia")
    args = parser.parse_args(argv)
    store = args.store
    if store is None:
        common = Path(st.tia_git("rev-parse", "--git-common-dir").strip())
        store = (common if common.is_absolute() else st.ROOT / common).resolve() / "tia"
    target = store / "graph.json.gz"
    commit = st.tia_git("rev-parse", args.commit).strip()
    try:
        graph = read_graph(target)
    except (OSError, EOFError, ValueError) as error:
        print(json.dumps({"exit": EXIT_REFUSED, "refused": [f"依赖图 {target} 读不出：{error}"]}, ensure_ascii=False))
        return EXIT_REFUSED
    problems: list[str] = []
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", graph["commit"], commit], cwd=st.ROOT,
                              capture_output=True)
    if ancestor.returncode != 0:
        problems.append(f"依赖图提交 {graph['commit'][:10]} 不在 {commit[:10]} 的历史上")
    merged_tree = st.tia_git("rev-parse", f"{commit}^{{tree}}").strip()
    kind = "advance"
    if problems:
        merged = None
    elif args.source is None:
        problems = advance_without_rerun(target, commit)
        merged = None if problems else {**graph, "commit": commit, "meta": {
            **graph.get("meta", {}), "full_commit": graph.get("meta", {}).get("full_commit", graph["commit"])}}
    elif (args.source / "tia-run.json").is_file():
        kind = "increment"
        record = json.loads((args.source / "tia-run.json").read_text(encoding="utf-8"))
        problems = increment_problems(graph, record, merged_tree)
        merged = None
        if not problems:
            partial = partial_from_run(args.source, commit)
            rows = st.changed_files(graph["commit"], commit)
            merged = merge_increment(graph, partial, commit, dropped_tests(graph, partial, record, rows),
                                     record.get("l2_only_deferred", ()))
    else:
        kind = "full"
        decision_path, built = args.source / "decision.json", args.source / "graph.json.gz"
        decision = json.loads(decision_path.read_text(encoding="utf-8")) if decision_path.is_file() else {}
        merged = read_graph(built) if built.is_file() else None
        if merged is None or not decision.get("install"):
            problems.append("两套全量没有给出可替换的整图（decision.json install=false 或缺 graph.json.gz）")
        elif st.tia_git("rev-parse", f"{merged['commit']}^{{tree}}").strip() != merged_tree:
            problems.append("全量测过的树和合入提交的树不同")
        else:
            merged = {**merged, "commit": commit, "meta": {**merged.get("meta", {}), "full_commit": commit}}
    if problems:
        print(json.dumps({"exit": EXIT_REFUSED, "kind": kind, "graph_commit": graph["commit"], "refused": problems},
                         ensure_ascii=False))
        return EXIT_REFUSED
    staged = store / f"graph.merge-{os.getpid()}.json.gz"
    write_graph(merged, staged)
    try:
        l2_full.install_graph(staged, store)
    finally:
        staged.unlink(missing_ok=True)
    print(json.dumps({"exit": 0, "kind": kind, "from": graph["commit"], "commit": commit,
                      "tests": len(merged["tests"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_merge_graph_main())
