#!/usr/bin/env python3
"""#694 原型：用 fullpytest 同一套 guard worker 跑少量测试，可选择装上依赖记录探针。

    python -B tools/tia/run_sample.py --mode {plain,tia} --label NAME --out DIR [--tree TREE] TARGET...

TARGET 是 pytest 参数（文件或 node id）。一次只起一个 pytest worker。
产出 DIR/NAME/：NAME.log、summary.json，tia 模式另有 tia/（原始依赖记录）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE.parents[1]))

import firefly_json_io  # noqa: E402
import fullpytest_par as fpp  # noqa: E402
import instrument  # noqa: E402


def _run_sample_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=("plain", "tia"), required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tree", type=Path, default=HERE.parents[1])
    parser.add_argument("--limit", type=float, default=900.0)
    parser.add_argument("--keep-basetemp", action="store_true")
    parser.add_argument("targets", nargs="+")
    args = parser.parse_args(argv)

    tree = args.tree.resolve(strict=True)
    output = (args.out / args.label).resolve()
    if output.is_relative_to(tree):
        parser.error("--out must be outside the worktree")
    output.mkdir(parents=True, exist_ok=False)
    scratch = output / "work"
    scratch.mkdir()

    targets = list(args.targets)
    isolated_environment = fpp.gate.isolated_environment
    install = instrument.install_probe if args.mode == "tia" else instrument.install_selector

    def prepared_environment(run_root, repo_root, proxy_url):
        environment = isolated_environment(run_root, repo_root, proxy_url)
        install(Path(run_root) / "guard")
        return environment

    fpp.gate.isolated_environment = prepared_environment
    if args.mode == "tia":
        targets = ["-p", "tia_pytest", *targets]

    started = time.monotonic()
    with fpp.gate.BrowserDenyProxy(scratch / "proxy-events.jsonl") as proxy:
        executions = fpp.run_workers(tree, output, scratch, proxy.url, {args.label: targets}, args.limit)
    wall = round(time.monotonic() - started, 2)
    result = fpp.worker_result(args.label, output, scratch, executions[args.label])
    worker_root = scratch / args.label
    if args.mode == "tia" and (worker_root / "tia").is_dir():
        shutil.copytree(worker_root / "tia", output / "tia")
    if not args.keep_basetemp:
        shutil.rmtree(scratch, ignore_errors=True)
    summary = {
        "label": args.label,
        "mode": args.mode,
        "tree": str(tree),
        "targets": args.targets,
        "wall_seconds": wall,
        "worker_seconds": result.get("seconds"),
        "rc": result.get("rc"),
        "incomplete": result.get("incomplete"),
        "summary": result.get("summary"),
        "counts": dict(result.get("counts") or {}),
        "failed": result.get("failed"),
        "blocking_guard_events": result.get("blocking_guard_events"),
    }
    firefly_json_io.write_json_atomic(output / "summary.json", summary, indent=1)
    print(json.dumps({key: summary[key] for key in ("label", "mode", "wall_seconds", "rc", "summary", "incomplete")},
                     ensure_ascii=False))
    return 0 if result.get("rc") == 0 and not result.get("incomplete") else 1


if __name__ == "__main__":
    raise SystemExit(_run_sample_main())
