#!/usr/bin/env python3
"""#694 分层门禁规划：一次改动在 L0（提交时）和 L1（合入前）各跑什么。

    python -B tools/tia/plan.py --graph G.json.gz --base SHA --head SHA [--raise LEVEL] [--replay] [--json]

L0 = 改到的文件的逐文件检查 + 依赖图选中的快档测试（含拆开后的 fast 门禁项）+ 命中的整仓扫描守卫。
L1 = 依赖图选中的全部测试 ∪ 风险等级的强制套件 ∪ 命中的整仓扫描守卫；命中回退规则时是全量，
串行估计超过全量一半时改为分片跑全量（sharded_full）。
只改文档、注释的提交只跑 L0；选中却没跑的非快档测试列在 deferred，由 L2 安全网兜底。
L2（合入后全量）和 L3（发版）不在这里规划，见 docs/adr/0031-change-based-verification.md。
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import re
import sys
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cost_tiers  # noqa: E402
import select_tests as st  # noqa: E402

RULES = HERE / "risk_rules.json"
# L0 测试的串行秒数上限。两个 worker 分摆后约 10 s，加 pytest 启动和收集约 4 s（#694 阶段 2 实测）。
# 单进程回放 30 个提交：预算 8 s 时 L0 墙钟中位 11.3 s；
# 预算 6/8/10/20 s 回放 30 个提交的红测试都还在 L0 里，降预算只把变异 m22 的抓获从 L0 推到 L1。
L0_BUDGET_SECONDS = 8.0
# 整仓扫描守卫（risk_rules.json 的 repo_scan）单条不超过这个秒数就进 L0，不占 L0 预算（#694 裁定 2230 §4）。
# 今天最慢的是 #471 重名守卫，约 11.6 s。
REPO_SCAN_L0_SECONDS = 15.0
# L1 串行估计超过全量串行的这个比例，就直接分片跑两套插桩全量（#694 裁定 2230 §2）。
# L1 和全量都是 8 进程，L1 墙钟约等于选中比例乘全量墙钟（240ea2f0 两套共约 980 s）。
# 过半时 L1 最多省约 490 s；全量不受图的盲区影响，合入后还能直接换整图、清掉增量并图的偏差。
L1_FULL_SHARE = 0.5
DOC_PATTERNS = ("docs/*", "*.md", "lessons/*", "reference/*", "LICENSE")
TEXT_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".json", ".css", ".html", ".md", ".txt", ".ini", ".toml",
                 ".yml", ".yaml", ".svg", ".jsonl"}
# fast 门禁里逐文件的那一项（对全部画布模块跑 node --check）：L0 只对改到的文件做 node-check（裁定 1），
# 这条测试不进 L0 清单，L1 仍然跑它。
PER_FILE_REPLACED = ("tests/test_canvas_frontend_sources.py::CanvasFrontendSourceListTests::"
                     "test_every_canvas_module_passes_node_syntax_check",)
# fast 门禁的测试模块（tools/quality_gate.py STEP_DEFINITIONS）。它们都在全量里，依赖图照常覆盖；
# 列在这里是为了在 L0 里不管成本档都跑：fast 门禁本来就在提交时跑。
FAST_GATE_TESTS = (
    "tests/test_canvas_frontend_sources.py", "tests/test_studio_color_guard.py", "tests/test_javascript_types.py",
    "tests/test_canvas_core_layer.py", "tests/test_canvas_coupling_report.py", "tests/test_excel_importer.py",
    "tests/test_excel_export.py", "tests/test_product_surface_behavior.py",
    "tests/test_tool_surface_consistency.py::SourceSameOriginTests", "tests/test_product_egress_attribution.py",
)


# 选中原因「<文件>: <函数 qualname>」表示这条测试执行过改动的函数；「被读取」「读取方 …」等是文件级原因。
FUNCTION_REASON = re.compile(r"(\S+\.py): ([A-Za-z_<][A-Za-z0-9_.<>]*)", re.ASCII)


def sandbox_sentinels(graph: st.Graph, changed: list[str], selected: dict, globs, seconds) -> list[str]:
    """AST 沙箱测试的 L0 哨兵（裁定 5）。

    沙箱测试把产品函数的源码抄进自己的命名空间再执行，漏抄新 helper 就 NameError（c695）。
    整个文件太贵（test_soon_url_default_493 约 98 s），每个沙箱文件对每个「执行过改动函数」的原因取最便宜的一条：
    NameError 发生在沙箱里的改动函数被调用时，执行过它的任何一条都会红。其余仍在 L1。
    """
    files = sorted({reader for path in changed if path.endswith(".py") for reader, _ in graph.readers_of(path)
                    if any(fnmatch.fnmatch(reader, pattern) for pattern in globs)})
    reasons = selected["reasons"]
    picked = set()
    for file in files:
        candidates = sorted((nodeid for nodeid in reasons if nodeid.startswith(file + "::")),
                            key=lambda nodeid: (seconds(nodeid), nodeid))
        if not candidates:
            # 回退全量时没有图选清单：取读过改动文件的最便宜一条，至少把沙箱加载跑一遍。
            touched = {nodeid for path in changed for nodeid in graph.touching(path, "r")
                       if nodeid.startswith(file + "::")}
            picked.update(sorted(touched, key=lambda nodeid: (seconds(nodeid), nodeid))[:1])
            continue
        best: dict[str, str] = {}
        for nodeid in candidates:
            for reason in reasons[nodeid]:
                if FUNCTION_REASON.fullmatch(reason):
                    best.setdefault(reason, nodeid)
        picked.update(best.values() or candidates[:1])
    return sorted(picked)


def l2_only_skipped(rules: dict, changed: list[str], selected: list[str]) -> list[str]:
    """选中了、但按 risk_rules.json 的 l2_only 推迟到 L2 的用例。

    改到用例所在的测试文件时不推迟：改测试的人要当场看到它的结果。
    选中的是整文件或整类时也算选中（运行时靠 L1 的 exclude 剔掉）。
    """
    changed_files = set(changed)
    skipped = []
    for entry in rules.get("l2_only", ()):
        nodeid = entry["nodeid"]
        if nodeid.split("::", 1)[0] in changed_files:
            continue
        if any(nodeid == item or nodeid.startswith(item + "::") or nodeid.split("[", 1)[0] == item
               for item in selected):
            skipped.append(nodeid)
    return sorted(skipped)


def repo_scan_tests(rules: dict, changed: list[str]) -> dict[str, list[str]]:
    """改动路径命中触发规则的整仓扫描守卫：它们的输入是文件树本身，依赖图看不见（#730 eb525322 漏了 #471 守卫）。

    不看依赖图，所以图缺失或回退全量时也能算出来。返回 L0 要跑的（不超过 REPO_SCAN_L0_SECONDS）和 L1 要跑的（全部）。
    """
    hits = [entry for entry in rules.get("repo_scan", ())
            if any(fnmatch.fnmatch(path, pattern) for path in changed for pattern in entry["paths"])]
    return {"L0": sorted(entry["nodeid"] for entry in hits if entry["seconds"] <= REPO_SCAN_L0_SECONDS),
            "L1": sorted(entry["nodeid"] for entry in hits)}


def load_rules(path: Path = RULES) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def classify(path: str, rules: dict) -> tuple[str | None, str]:
    """单个文件：按顺序取第一条命中的规则。没命中返回 (None, unmatched_level)。"""
    for rule in rules["rules"]:
        if any(fnmatch.fnmatch(path, pattern) for pattern in rule["paths"]):
            return rule["id"], rule["level"]
    return None, rules["unmatched_level"]


def comment_only(base: str, head: str, old_path: str | None, new_path: str | None) -> bool:
    """Python 文件只改了注释或空白（AST 不变；docstring 变了不算）。"""
    if not old_path or not new_path or not old_path.endswith(".py"):
        return False
    old, new = st.show(base, old_path), st.show(head, new_path)
    try:
        return ast.dump(st.parse_python(old or "")) == ast.dump(st.parse_python(new or ""))
    except SyntaxError:
        return False


def per_file_checks(rows, base: str) -> list[dict]:
    checks = []
    paths = [new for status, _, new in rows if new]
    js = [path for path in paths if PurePosixPath(path).suffix in (".js", ".mjs", ".cjs")]
    py = [path for path in paths if path.endswith(".py")]
    data = [path for path in paths if path.endswith(".json")]
    text = [path for path in paths if PurePosixPath(path).suffix.lower() in TEXT_SUFFIXES]
    if js:
        checks.append({"id": "node-check", "files": js, "why": "fast:javascript-syntax 的逐文件版"})
    if py:
        checks.append({"id": "py-compile", "files": py, "why": "语法"})
    if data:
        checks.append({"id": "json-parse", "files": data, "why": "格式"})
    if text:
        # 只拦这次带进来的 CRLF。base 上已是 CRLF 的（b08b8668 的 tests/tabbit_e2e_evidence.py，6ba24d15 把它从 LF
        # 改成了 CRLF）再改一行不判红，否则每个碰它的提交都得顺手整文件换行；同 l2_full.tree_problems。
        kept = [new for _, old, new in rows if new in text and old and "\r\n" in (st.show(base, old) or "")]
        checks.append({"id": "utf8-lf", "files": text, "crlf_kept": kept, "why": "编码 UTF-8、换行 LF"})
    if any(path.startswith("static/") and PurePosixPath(path).suffix in (".js", ".html") for path in paths):
        checks.append({"id": "i18n-validate", "files": [], "why": "fast:i18n-validate（全局扫描，约 1-2 s）"})
    if any(fnmatch.fnmatch(path, pattern) for path in paths for pattern in DOC_PATTERNS):
        checks.append({"id": "doc-link-check", "files": [], "why": "fast:doc-link-check（advisory）"})
    return checks


def _entry_matches(nodeid: str, entries) -> bool:
    return any(nodeid == entry or nodeid.startswith(entry + "::") for entry in entries)


def resolve_suite(name: str, rules: dict, head: str, changed: list[str]) -> dict:
    suite = rules["suites"][name]
    if suite.get("full"):
        return {"full": True, "tests": [], "commands": [], "l0_commands": [], "manual": []}
    files = st.tia_git("ls-tree", "-r", "--name-only", head, "--", "tests").splitlines()
    tests = sorted({path for path in files for pattern in suite.get("tests", ()) if fnmatch.fnmatch(path, pattern)})
    manual = []
    pages = suite.get("pages", {})
    if pages:
        for page, journey in pages.items():
            text = st.show(head, page) or ""
            if any(PurePosixPath(path).name in text or path == page for path in changed):
                # 没有 pytest 旅程打开这一页（依赖图实测）的，只能列进人工截图清单。
                (tests if journey else manual).append(journey or page)
        tests = sorted(set(tests))
    return {"full": False, "tests": tests, "commands": suite.get("commands", []),
            "l0_commands": suite.get("l0_commands", []), "manual": manual}


def plan(graph: st.Graph, base: str, head: str, raise_to: str | None = None, replay: bool = False,
         durations: dict[str, float] | None = None, rules: dict | None = None) -> dict:
    rules = rules or load_rules()
    base = base or graph.commit
    durations = cost_tiers.from_graph(graph.tests, cost_tiers.load()) if durations is None else durations
    levels = rules["levels"]
    selected = st.select_for_diff(graph, base, head, replay=replay)
    rows = st.changed_files(base, head)
    changed = sorted({path for row in rows for path in row[1:] if path})
    files, alarms = {}, list(selected["alarms"])
    level_index, matched = 0, set()
    for path in changed:
        rule, level = classify(path, rules)
        files[path] = {"rule": rule, "level": level}
        if rule is None:
            alarms.append(f"{path}: 没有命中任何风险规则，按 {level} 处理")
        else:
            matched.add(rule)
        level_index = max(level_index, levels.index(level))
    if raise_to:
        level_index = max(level_index, levels.index(raise_to))
    docs_only = bool(rows) and all(
        any(fnmatch.fnmatch(path, pattern) for path in (old or new,) for pattern in DOC_PATTERNS)
        or comment_only(base, head, old, new)
        for _, old, new in rows)

    forced_suites = sorted({suite for rule in rules["rules"] if rule["id"] in matched for suite in rule["suites"]})
    full = list(selected["full"])
    forced_tests, commands, l0_commands, manual = set(), [], [], []
    for name in forced_suites:
        resolved = resolve_suite(name, rules, head, changed)
        if resolved["full"]:
            full.append(f"风险套件 {name}")
        forced_tests.update(resolved["tests"])
        commands += resolved["commands"]
        l0_commands += resolved["l0_commands"]
        manual += resolved["manual"]
    if levels[level_index] == "release" and not any(reason.startswith("风险套件 full") for reason in full):
        full.append("风险等级 release（手动调高或命中发版规则）")

    def recorded(nodeid: str) -> float | None:
        info = graph.tests.get(nodeid)
        return float(info["seconds"]) if info and info.get("seconds") is not None else None

    def seconds(nodeid: str) -> float:
        value = recorded(nodeid)
        if value is not None:
            return value
        return durations.get(nodeid.split("::", 1)[0], cost_tiers.UNKNOWN_FILE_SECONDS)

    def estimate(nodeids) -> float:
        # 没有单条秒数的按文件计一次：整文件 id（新测试文件）或图里没有的用例，不能每条都算整文件的时间。
        total, files = 0.0, set()
        for nodeid in nodeids:
            value = recorded(nodeid)
            if value is None:
                files.add(nodeid.split("::", 1)[0])
            else:
                total += value
        return round(total + sum(durations.get(path, cost_tiers.UNKNOWN_FILE_SECONDS) for path in files), 1)

    def file_tier(nodeid: str) -> str:
        return cost_tiers.tier(nodeid.split("::", 1)[0], durations)

    nodeids = list(selected["nodeids"]) + list(selected["new_test_files"])
    # 回退全量时依赖图不给清单，L0 退回到今天 fast 门禁的测试，提交时的保护不比现在少。
    candidates = set(nodeids)
    if full:
        candidates |= {nodeid for nodeid in graph.tests if _entry_matches(nodeid, FAST_GATE_TESTS)}
    fast = [nodeid for nodeid in candidates
            if nodeid not in PER_FILE_REPLACED and (file_tier(nodeid) == "fast" or _entry_matches(nodeid, FAST_GATE_TESTS))]
    # 图选中的 fast 门禁测试一律进 L0 且不占预算：今天它们每次提交都跑，L0 不能比 fast 门禁弱（裁定 1）。
    # 变异 m22 的 test_excel_export 红曾被预算挤到 L1，而 fast 门禁 excel-api-smoke 当场就红；
    # 反过来让门禁测试占预算，又把 #685/#676 的契约测试挤出 L0（#694 阶段 2 预算回放）。
    # 其余快档测试先放改到的测试文件，再按单条耗时从小到大填到预算；放不下的留给 L1，
    # L1 跑全部选中，所以不影响不漏测。
    changed_tests = {path for path in changed if st.TEST_FILE.match(path)}
    fast.sort(key=lambda nodeid: (nodeid.split("::", 1)[0] not in changed_tests, seconds(nodeid), nodeid))
    l0, spent = [], 0.0
    for nodeid in fast:
        cost = seconds(nodeid)
        if _entry_matches(nodeid, FAST_GATE_TESTS):
            l0.append(nodeid)
            continue
        if spent + cost > L0_BUDGET_SECONDS and spent:
            continue
        l0.append(nodeid)
        spent += cost
    sandbox_globs = [pattern for name in forced_suites for pattern in rules["suites"][name].get("l0_sandboxes", ())]
    sentinels = sandbox_sentinels(graph, changed, selected, sandbox_globs, seconds) if sandbox_globs else []
    scans = repo_scan_tests(rules, changed)
    l0 = sorted(set(l0) | set(sentinels) | set(scans["L0"]))
    l1 = sorted(set(nodeids) | forced_tests | set(scans["L1"]))
    l2_only = l2_only_skipped(rules, changed, l1)
    l0 = [nodeid for nodeid in l0 if nodeid not in l2_only]
    l1 = [nodeid for nodeid in l1 if nodeid not in l2_only]
    l1_files = {nodeid.split("::", 1)[0] for nodeid in l1}
    isolate = sorted(set(selected.get("direct_files", ())) & l1_files)
    deferred = sorted(set(l1) - set(l0) - set(PER_FILE_REPLACED)) if docs_only else []
    l1_seconds = estimate(l1)
    full_seconds = sum(float(info["seconds"]) for info in graph.tests.values() if info.get("seconds") is not None)
    sharded = None
    if not full and not docs_only and full_seconds and l1_seconds > L1_FULL_SHARE * full_seconds:
        sharded = (f"L1 串行估计 {l1_seconds:g} s，超过全量串行 {full_seconds:.0f} s 的 {L1_FULL_SHARE:.0%}："
                   "直接分片跑两套插桩全量，顺带出整图")
    return {
        "base": base, "head": head, "level": levels[level_index], "files": files, "alarms": alarms,
        "docs_only": docs_only, "full": full, "forced_suites": forced_suites, "notes": selected["notes"],
        "L0": {"checks": per_file_checks(rows, base), "tests": l0, "commands": l0_commands,
               "fast_selected": len(fast),
               "sandbox_sentinels": sentinels, "exclude": l2_only,
               "repo_scan": [nodeid for nodeid in scans["L0"] if nodeid not in l2_only],
               "estimated_seconds": estimate(l0)},
        "L1": None if docs_only else {
            "full": bool(full or sharded), "sharded_full": sharded,
            "tests": [] if full or sharded else l1, "commands": l0_commands + commands,
            "node_mjs": selected["node_mjs"], "forced": sorted(forced_tests),
            "isolate": [] if full or sharded else isolate,
            # 整文件或整类被选中时，运行时按这份清单剔掉只在 L2 跑的用例。
            "exclude": [] if full or sharded else l2_only,
            "estimated_seconds": None if full else l1_seconds,
            "tiers": {name: sum(1 for nodeid in l1 if file_tier(nodeid) == name) for name in cost_tiers.TIERS},
        },
        "deferred_to_L2": deferred,
        "l2_only_deferred": [] if full or sharded or docs_only else l2_only,
        "smoke_checklist": "billing" in forced_suites,
        "manual_screenshots": sorted(set(manual)),
        "selected": selected["selected"],
    }


def _plan_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--base")
    parser.add_argument("--head", required=True)
    parser.add_argument("--raise", dest="raise_to", choices=("low", "medium", "high", "release"),
                        help="手动调高风险等级（只能调高）")
    parser.add_argument("--durations", type=Path, help="覆盖按依赖图实测秒数算的成本档")
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = plan(st.Graph(args.graph), args.base, args.head, args.raise_to, args.replay,
                  cost_tiers.load(args.durations) if args.durations else None)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        l1 = result["L1"]
        print(json.dumps({
            "level": result["level"], "docs_only": result["docs_only"], "full": result["full"],
            "alarms": result["alarms"], "forced_suites": result["forced_suites"],
            "L0_tests": len(result["L0"]["tests"]), "L0_checks": [check["id"] for check in result["L0"]["checks"]],
            "L0_estimated_seconds": result["L0"]["estimated_seconds"],
            "L1_tests": None if l1 is None else len(l1["tests"]),
            "L1_estimated_seconds": None if l1 is None else l1["estimated_seconds"],
            "deferred_to_L2": len(result["deferred_to_L2"]),
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(_plan_main())
