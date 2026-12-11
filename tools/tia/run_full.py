#!/usr/bin/env python3
"""#694 插桩全量：原样调用 tools/fullpytest_par.py，只多装依赖记录探针。

    python -B tools/tia/run_full.py TREE LABEL --output-dir DIR [fullpytest_par 的其余参数]

和普通全量的差别只有三处，其余（分片、guard、网络守卫、重跑、回执）完全相同：
  1. isolated_environment() 写出 guard 后拷入探针（tools/tia/instrument.py）；
  2. pytest 参数多一个 `-p tia_pytest`；
  3. 每个 worker 的原始依赖记录在临时目录删除前拷到 DIR/LABEL/tia/<worker>/。
产出可直接交给 tools/tia/build_graph.py。
"""
from __future__ import annotations

import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE.parents[1]))

import firefly_json_io  # noqa: E402
import fullpytest_par as fpp  # noqa: E402
import instrument  # noqa: E402


def environment_meta(tree: Path) -> dict:
    node = fpp.gate.trusted_node_executable()
    node_version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip() if node else ""
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree, capture_output=True, text=True).stdout.strip()
    return {"commit": commit, "python": platform.python_version(), "node": node_version}


def _run_full_main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[0].startswith("-") or argv[1].startswith("-") or "--output-dir" not in argv:
        print(__doc__, file=sys.stderr)
        return 2
    tree = Path(argv[0]).resolve()
    output = Path(argv[argv.index("--output-dir") + 1]).resolve() / argv[1]
    isolated_environment = fpp.gate.isolated_environment
    worker_result = fpp.worker_result

    def instrumented_environment(run_root, repo_root, proxy_url):
        environment = isolated_environment(run_root, repo_root, proxy_url)
        instrument.install_probe(Path(run_root) / "guard")
        return environment

    def harvested_result(name, output, scratch, execution):
        source = Path(scratch) / name / "tia"
        if source.is_dir():
            shutil.copytree(source, Path(output) / "tia" / name, dirs_exist_ok=True)
        return worker_result(name, output, scratch, execution)

    fpp.gate.isolated_environment = instrumented_environment
    fpp.worker_result = harvested_result
    fpp.PYTEST = [*fpp.PYTEST, "-p", "tia_pytest"]
    rc = fpp._fullpytest_main(argv)
    firefly_json_io.write_json_atomic(output / "tia-meta.json", environment_meta(tree), indent=1)
    return rc


if __name__ == "__main__":
    raise SystemExit(_run_full_main(sys.argv[1:]))
