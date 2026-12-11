#!/usr/bin/env python3
"""#694 已知红清单：主干上已知会红、有开着的票在修的测试。

    python -B tools/tia/known_red.py [--list FILE] [--graph G] [--offline]

清单是 tools/tia/known_red.json，跟代码一起评审。规则（#694 裁定）：
- 每条写精确的 nodeid（具体到用例和参数，不能是文件或类）、开着的票号、来源（在哪次运行里红的）、
  同意人和日期；加条目要评审同意；最多 5 条。
- 清单里的测试照常跑。L0、L1 和并图不把它们的红算失败，在输出的 known_red 里单列；
  跑了没红（转绿）就报警并判不通过，要求删掉条目。
- L2 照样报告它们，红用例按条目的票号归因。
- 票关了条目还在，清单检查判红。L0 不联网，只查格式、条数和 nodeid 是否在依赖图里；
  L1、L2 和本命令还用 gh 查票的状态，查不到也判红。
退出码：0 清单有效；1 有问题（逐条打印）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LIST_RELATIVE = "tools/tia/known_red.json"
MAX_KNOWN_RED = 5
REQUIRED_FIELDS = ("nodeid", "ticket", "source", "approved")


def read_known_red(path: Path) -> tuple[list, list[str]]:
    if not path.is_file():
        return [], []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as error:
        return [], [f"{path.name} 读不出：{error}"]
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return [], [f"{path.name} 要有 entries 数组"]
    return entries, []


def ticket_state_from_gh(ticket: int) -> str | None:
    try:
        done = subprocess.run(["gh", "issue", "view", str(ticket), "--json", "state", "--jq", ".state"], cwd=ROOT,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (done.stdout.strip() or None) if done.returncode == 0 else None


def check_known_red(entries: list, nodeids: set[str] | None = None,
                    ticket_state: Callable[[int], str | None] | None = None) -> tuple[list[dict], list[str]]:
    """返回（能用的条目，问题）。有问题的条目不能用来豁免红，也不能在 L2 里当归因。"""
    if len(entries) > MAX_KNOWN_RED:
        # 超过上限就整张清单作废：留下哪几条由评审定，工具不替人挑。
        return [], [f"已知红清单 {len(entries)} 条，超过上限 {MAX_KNOWN_RED} 条"]
    valid, problems, seen = [], [], set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            problems.append(f"第 {index + 1} 条不是对象")
            continue
        nodeid = entry.get("nodeid")
        label = nodeid if isinstance(nodeid, str) and nodeid else f"第 {index + 1} 条"
        own = [f"{label}: 缺 {field}" for field in REQUIRED_FIELDS
               if not (isinstance(entry.get(field), str) and entry[field].strip())
               and not (field == "ticket" and entry.get(field) is not None)]
        ticket = entry.get("ticket")
        if ticket is not None and (isinstance(ticket, bool) or not isinstance(ticket, int) or ticket <= 0):
            own.append(f"{label}: ticket 要写票号整数")
            ticket = None
        if isinstance(nodeid, str) and nodeid:
            name = nodeid.split("[", 1)[0]
            if "::" not in nodeid or nodeid.endswith("::") or any(char in name for char in "*?"):
                own.append(f"{label}: 要写到具体用例的精确 nodeid")
            elif nodeid in seen:
                own.append(f"{label}: 重复")
            elif nodeids is not None and nodeid not in nodeids:
                own.append(f"{label}: 依赖图里没有这条用例（改名、删了，或不是用例级 nodeid）")
            seen.add(nodeid)
        if not own and ticket_state is not None:
            state = ticket_state(ticket)
            if state is None:
                own.append(f"{label}: 查不到 #{ticket} 的状态（gh 不可用或没登录）")
            elif state != "OPEN":
                own.append(f"{label}: #{ticket} 已是 {state}，条目还在：修好了就删条目，没修好就重开票或换票")
        if own:
            problems.extend(own)
        else:
            valid.append(entry)
    return valid, problems


def split_known_red(failed, ran, entries: list[dict]) -> dict:
    """ran 里的整文件条目（新测试文件）算作跑了文件里的每一条。"""
    listed = {entry["nodeid"] for entry in entries}
    failed = set(failed)
    ran = set(ran)
    went_green = sorted(nodeid for nodeid in listed - failed
                        if nodeid in ran or nodeid.split("::", 1)[0] in ran)
    return {"failed": sorted(failed & listed), "went_green": went_green, "others": sorted(failed - listed)}


def _known_red_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list", type=Path, default=ROOT / LIST_RELATIVE)
    parser.add_argument("--graph", type=Path, help="核对 nodeid 是否在依赖图里")
    parser.add_argument("--offline", action="store_true", help="不查票状态")
    args = parser.parse_args(argv)
    entries, problems = read_known_red(args.list)
    nodeids = None
    if args.graph:
        sys.path.insert(0, str(HERE))
        import select_tests as st

        graph = st.Graph(args.graph)
        nodeids = set(graph.tests) | set(graph.not_passed)
    valid, more = check_known_red(entries, nodeids, None if args.offline else ticket_state_from_gh)
    problems += more
    print(json.dumps({"entries": len(entries), "valid": len(valid), "problems": problems}, ensure_ascii=False,
                     indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(_known_red_main())
