"""#561 C: inline generation history must survive migration and process exit."""

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import firefly_projects
from firefly_projects import ProjectStore


_LEGACY561_REPO = Path(__file__).resolve().parents[1]
_LEGACY561_CHILD = """
import json
import os
from pathlib import Path
import sys
import firefly_projects
import firefly_json_io

assert Path(firefly_projects.__file__).resolve() == Path.cwd() / 'firefly_projects.py'
root, project_id = Path(sys.argv[1]), sys.argv[2]
replaced = []
real_replace = firefly_json_io._replace_staged

def trace_replace(staged, path):
    real_replace(staged, path)
    if path.parent == root / project_id:
        replaced.append(path.name)

firefly_json_io._replace_staged = trace_replace
store = firefly_projects.ProjectStore(root, snapshot_delay=3600)
opened = store.open_project(project_id)['canvas']
print(json.dumps({'rows': opened['history'], 'replaced': replaced}), flush=True)
os._exit(56)
"""


def _seed_legacy561_canvas(tmp_path, monkeypatch, *, viewport, inline_key="logs"):
    root = tmp_path / "projects"
    for key, value in {
        "FIREFLY_TEST_MODE": "1",
        "FIREFLY_PROJECTS_ROOT": str(root),
        "FIREFLY_RUNTIME_ROOT": str(tmp_path / "config"),
    }.items():
        monkeypatch.setenv(key, value)
    with closing(ProjectStore(root, snapshot_delay=3600)) as store:
        project = store.create_project("Synthetic legacy #561")["id"]
    directory = root / project
    canvas_path = directory / "canvas.json"
    canvas = json.loads(canvas_path.read_bytes())
    records = [{"id": f"legacy-561-{i}", "prompt": f"synthetic row {i}"} for i in range(5)]
    canvas[inline_key] = records
    if viewport:
        canvas["viewport"] = {"x": 96, "y": -17, "scale": 0.6}
    encoded = json.dumps(canvas, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    canvas_path.write_bytes(encoded)
    (directory / "canvas.json.bak").write_bytes(encoded)
    (directory / "history.json").unlink()
    return root, project, records, encoded


@pytest.mark.parametrize("viewport", [True, False], ids=["viewport", "no-viewport-control"])
def test_legacy561_open_survives_child_self_exit(tmp_path, monkeypatch, viewport):
    root, project, records, original = _seed_legacy561_canvas(tmp_path, monkeypatch, viewport=viewport)
    directory = root / project
    temp = tmp_path / "temp"
    temp.mkdir()
    # subprocess.run(timeout=...) kills on timeout: wait for the child's own exit instead.
    with subprocess.Popen(
        [sys.executable, "-B", "-c", _LEGACY561_CHILD, str(root), project], cwd=_LEGACY561_REPO,
        env=dict(os.environ, TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp)),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
    ) as child:
        stdout, stderr = child.communicate()
    assert child.returncode == 56, (stdout, stderr)
    trace = json.loads(stdout)
    assert trace["rows"] == records
    assert json.loads((directory / "history.json").read_bytes())["records"] == records
    durable = trace["replaced"].index("history.json")
    for name in ("canvas.json", "canvas.json.bak", "canvas.json.pre-migration.bak"):
        if name in trace["replaced"]:
            assert durable < trace["replaced"].index(name), trace["replaced"]
    if viewport:
        assert "canvas.json" in trace["replaced"]
        assert (directory / "canvas.json.pre-migration.bak").read_bytes() == original
        assert {"logs", "viewport"}.isdisjoint(json.loads((directory / "canvas.json").read_bytes()))
    with closing(ProjectStore(root, snapshot_delay=3600)) as reopened:
        assert reopened.open_project(project)["canvas"]["history"] == records


@pytest.mark.parametrize("inline_key", ["logs", "history"])
def test_legacy561_merges_existing_history_by_id_and_reopens_idempotently(tmp_path, monkeypatch, inline_key):
    root, project, records, original = _seed_legacy561_canvas(
        tmp_path, monkeypatch, viewport=False, inline_key=inline_key,
    )
    directory = root / project
    history = directory / "history.json"
    sidecar_records = [{"id": records[0]["id"], "prompt": "updated sidecar row"}, {"id": "sidecar-only-561"}]
    history.write_text(json.dumps({"records": sidecar_records}), encoding="utf-8")
    expected = {row["id"]: row for row in sidecar_records + records[1:]}
    with closing(ProjectStore(root, snapshot_delay=3600)) as store:
        view = store.open_project(project)["canvas"]
        assert len(view["history"]) == len(expected)
        assert {row["id"]: row for row in view["history"]} == expected
    assert {row["id"]: row for row in json.loads(history.read_bytes())["records"]} == expected
    assert (directory / "canvas.json.pre-migration.bak").read_bytes() == original
    assert {"history", "logs"}.isdisjoint(json.loads((directory / "canvas.json").read_bytes()))
    documents = {path: path.read_bytes() for path in directory.glob("*.json*") if path.is_file()}
    with closing(ProjectStore(root, snapshot_delay=3600)) as store:
        assert len(store.open_project(project)["canvas"]["history"]) == len(expected)
    assert {path: path.read_bytes() for path in directory.glob("*.json*") if path.is_file()} == documents


def test_legacy561_history_write_failure_keeps_original_canvas_and_backup(tmp_path, monkeypatch):
    root, project, records, original = _seed_legacy561_canvas(tmp_path, monkeypatch, viewport=True)
    directory = root / project
    history = directory / "history.json"
    attempts = []
    real_write = firefly_projects._write_json_atomic

    def fail_history_only_561(path, *args, **kwargs):
        if path == history:
            attempts.append(path)
            raise PermissionError("synthetic #561 sidecar write denial")
        return real_write(path, *args, **kwargs)

    with closing(ProjectStore(root, snapshot_delay=3600)) as store:
        with monkeypatch.context() as patch:
            patch.setattr(firefly_projects, "_write_json_atomic", fail_history_only_561)
            opened = store.open_project(project)["canvas"]
            assert attempts == [history]
            assert opened["id"] == project
            assert opened["history_unavailable"] is True
            assert "logs" not in opened and "viewport" not in opened
            assert not history.exists()
            assert (directory / "canvas.json").read_bytes() == original
            assert (directory / "canvas.json.bak").read_bytes() == original
            assert not (directory / "canvas.json.pre-migration.bak").exists()
        assert store.open_project(project)["canvas"]["history"] == records
    assert json.loads(history.read_bytes())["records"] == records
    assert (directory / "canvas.json.pre-migration.bak").read_bytes() == original
    assert {"viewport", "logs"}.isdisjoint(json.loads((directory / "canvas.json").read_bytes()))


def test_legacy561_retry_after_sidecar_commit_preserves_idless_multiplicity(tmp_path, monkeypatch):
    root, project, records, _ = _seed_legacy561_canvas(tmp_path, monkeypatch, viewport=True)
    directory = root / project
    primary = directory / "canvas.json"
    history = directory / "history.json"
    idless = {"prompt": "repeated without id"}
    records += [idless, idless]
    original = json.dumps({**json.loads(primary.read_bytes()), "logs": records}).encode("utf-8")
    primary.write_bytes(original)
    real_write = firefly_projects._write_json_atomic

    def fail_canvas_only_561(path, *args, **kwargs):
        if path == primary:
            assert json.loads(history.read_bytes())["records"] == records
            raise PermissionError("synthetic #561 canvas write denial after history commit")
        return real_write(path, *args, **kwargs)

    with closing(ProjectStore(root, snapshot_delay=3600)) as store, monkeypatch.context() as patch:
        patch.setattr(firefly_projects, "_write_json_atomic", fail_canvas_only_561)
        with pytest.raises(PermissionError, match="after history commit"):
            store.open_project(project)
    assert primary.read_bytes() == original
    assert (directory / "canvas.json.pre-migration.bak").read_bytes() == original
    with closing(ProjectStore(root, snapshot_delay=3600)) as reopened:
        assert reopened.open_project(project)["canvas"]["history"] == records
    assert json.loads(history.read_bytes())["records"] == records
    assert not (directory / "history.json.bak").exists()


def test_legacy561_recovery_from_inline_history_backup_preserves_records(tmp_path, monkeypatch):
    root, project, records, original = _seed_legacy561_canvas(tmp_path, monkeypatch, viewport=True, inline_key="history")
    directory = root / project
    primary = directory / "canvas.json"
    primary.write_bytes(b"{interrupted")
    with closing(ProjectStore(root, snapshot_delay=3600)) as store:
        opened = store.open_project(project)["canvas"]
    assert opened["_recovery"]["restored_from"] == "canvas.json.bak"
    assert opened["history"] == records
    assert json.loads((directory / "history.json").read_bytes())["records"] == records
    assert (directory / "canvas.json.pre-migration.bak").read_bytes() == original
    assert {"history", "viewport"}.isdisjoint(json.loads(primary.read_bytes()))
