#!/usr/bin/env python3
"""#694 把探针的原始记录（py-*.jsonl / node-*.jsonl）合成依赖图。

    python -B tools/tia/build_graph.py --commit SHA --out GRAPH.json.gz RUN_TIA_DIR...

图的形状（JSON，gzip）：
  functions  [[file, qualname], ...]                 函数表，下标即 id
  paths      [file, ...]                             文件表，下标即 id
  contexts   {name: {"f": [fid], "r"/"d"/"s"/"a"/"m": [pid], "R": [[pid, reader_pid, reader_qualname]]}}
  tests      {nodeid: {"ctx": [name, ...], "seconds": x}}
同一个上下文（proc、会话、类、模块）被很多测试共用，按上下文存、测试只记引用，
图的体积和测试数是线性关系，不是「测试数 × 公共依赖」。
子进程的依赖并进起它的那个上下文：spawn 记录优先，没有 spawn 记录（不经 subprocess.Popen
起的进程）退到子进程继承的 PYTEST_CURRENT_TEST，再退到父进程的 proc。
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path

KINDS = ("r", "d", "s", "a", "m")


class Builder:
    def __init__(self) -> None:
        self.functions: dict[tuple[str, str], int] = {}
        self.paths: dict[str, int] = {}
        self.path_case: dict[str, str] = {}
        self.contexts: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
        self.seconds: dict[str, float] = {}
        self.collect: dict[str, float] = {}
        self.items: set[str] = set()

    def path_id(self, value: str) -> int:
        # Windows 上同一文件可能以不同大小写出现；按小写合并，保留第一次见到的写法。
        key = value.lower()
        found = self.paths.get(key)
        if found is None:
            found = self.paths[key] = len(self.paths)
            self.path_case[key] = value
        return found

    def function_id(self, file: str, qualname: str) -> int:
        key = (self.path_case.get(file.lower(), file), qualname)
        found = self.functions.get(key)
        if found is None:
            found = self.functions[key] = len(self.functions)
        return found

    def add(self, ctx: str, record: dict) -> None:
        bucket = self.contexts[ctx]
        for file, qualname in record.get("f", ()):
            self.path_id(file)
            bucket["f"].add(self.function_id(file, qualname))
        for kind in KINDS:
            for value in record.get(kind, ()):
                bucket[kind].add(self.path_id(value))
        for value in record.get("R", ()):
            file, reader, *qualname = value.split("\t")
            bucket["R"].add((self.path_id(file), self.path_id(reader), qualname[0] if qualname else "<module>"))

    def load_run(self, root: Path, run: str) -> None:
        procs: dict[int, dict] = {}
        records: dict[int, list[dict]] = defaultdict(list)
        spawns: dict[int, tuple[int, str]] = {}
        for path in sorted(root.glob("py-*.jsonl")) + sorted(root.glob("node-*.jsonl")):
            pid = int(path.stem.split("-", 1)[1])
            node = path.name.startswith("node-")
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue  # 被杀进程可能留下半行
                kind = record.get("t")
                if kind == "proc":
                    procs[pid] = {**record, "node": node}
                elif kind == "spawn":
                    spawns[int(record["pid"])] = (pid, record["ctx"])
                elif kind == "durations":
                    self.seconds.update(record["seconds"])
                elif kind == "collect":
                    self.collect.update(record["seconds"])
                elif kind == "ctx":
                    records[pid].append(record)
                elif kind == "dep":
                    records[pid].append({"ctx": "proc", record["k"]: [record["v"]]})
        # pytest worker：没有父 spawn 记录、也不是任何已知进程的子进程的 Python 进程。
        roots = {pid for pid, proc in procs.items()
                 if not proc["node"] and pid not in spawns and proc.get("ppid") not in procs}

        def owner(pid: int, seen: frozenset = frozenset()) -> tuple[int, str] | None:
            """非根进程的依赖归到（根进程, 上下文）。子进程自己不切上下文，全是 proc。"""
            if pid in roots:
                return pid, "proc"
            if pid in seen:
                return None
            seen = seen | {pid}
            if pid in spawns:
                parent, ctx = spawns[pid]
                base = owner(parent, seen)
                if base is None:
                    return None
                return (base[0], ctx) if ctx != "proc" else base
            proc = procs.get(pid, {})
            parent = proc.get("ppid")
            base = owner(parent, seen) if parent in procs else None
            current = proc.get("pytest_current_test")
            if base is not None and current:
                return base[0], "item:" + current.rsplit(" (", 1)[0]
            return base

        for pid, items in records.items():
            mapped = owner(pid)
            for record in items:
                if mapped is None:
                    # 归不上属的进程按公共依赖算：宁可多选，不能漏。
                    ctx = f"proc@{run}:orphan"
                elif pid in roots or record["ctx"] != "proc":
                    ctx = record["ctx"] if record["ctx"] != "proc" else f"proc@{run}:{pid}"
                else:
                    ctx = mapped[1] if mapped[1] != "proc" else f"proc@{run}:{mapped[0]}"
                self.add(ctx, record)
                if ctx.startswith("item:"):
                    self.items.add(ctx[5:])

    def test_contexts(self, nodeid: str) -> list[str]:
        # 祖先：tests/a.py::Class::test → scope:tests/a.py::Class、scope:tests/a.py、scope:tests、scope:
        names = ["item:" + nodeid]
        file, _, rest = nodeid.partition("::")
        parts = rest.split("::") if rest else []
        for index in range(len(parts) - 1, 0, -1):
            names.append("scope:" + file + "::" + "::".join(parts[:index]))
        names.append("scope:" + file)
        segments = file.split("/")
        for index in range(len(segments) - 1, 0, -1):
            names.append("scope:" + "/".join(segments[:index]))
        names.append("scope:")
        return [name for name in names if name in self.contexts]

    def graph(self, commit: str) -> dict:
        paths = [self.path_case[key] for key in sorted(self.paths, key=self.paths.get)]
        functions = [list(key) for key in sorted(self.functions, key=self.functions.get)]
        contexts = {}
        for name, bucket in self.contexts.items():
            out = {}
            for kind, values in bucket.items():
                if values:
                    out[kind] = sorted(list(value) for value in values) if kind == "R" else sorted(values)
            contexts[name] = out
        procs = sorted(ctx for ctx in self.contexts if ctx.startswith("proc"))
        tests = {}
        for nodeid in sorted(self.items | set(self.seconds)):
            tests[nodeid] = {"ctx": self.test_contexts(nodeid) + procs, "seconds": self.seconds.get(nodeid)}
        return {"version": 1, "commit": commit, "paths": paths, "functions": functions,
                "contexts": contexts, "tests": tests, "collect_seconds": self.collect}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("runs", nargs="+", type=Path)
    args = parser.parse_args(argv)
    builder = Builder()
    for index, root in enumerate(args.runs):
        builder.load_run(root, str(index))
    graph = builder.graph(args.commit)
    data = json.dumps(graph, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(args.out, "wb", compresslevel=6) as handle:
        handle.write(data)
    print(json.dumps({"tests": len(graph["tests"]), "contexts": len(graph["contexts"]),
                      "functions": len(graph["functions"]), "paths": len(graph["paths"]),
                      "json_bytes": len(data), "gzip_bytes": args.out.stat().st_size}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
