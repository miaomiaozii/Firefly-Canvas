"""#562 event retention exercises the real writer without a host or server."""
import json
from pathlib import Path

import pytest

from app.services import agent_host as ah
from app.services.agent_adapters.codex_adapter import map_codex_event


@pytest.fixture
def event_log(tmp_path, monkeypatch):
    (tmp_path / "project.json").write_text("{}", encoding="utf-8")
    manager = ah.AgentHostManager()
    monkeypatch.setattr(manager, "_get_project_dir", lambda project_id: str(tmp_path))
    return manager


def _append(manager, session, event_type, *, accepted_input=False, **fields):
    event = {"type": event_type, **fields}
    assert manager._persist_event(session, event, accepted_input=accepted_input)
    return event["seq"]


def _append_retention_delta(manager, session, text="段"):
    return _append(manager, session, "message_update", message={"role": "assistant"},
                   assistantMessageEvent={"type": "text_delta", "delta": text})


def _end(manager, session, text="回答"):
    return _append(manager, session, "message_end", message={"role": "assistant", "content": text})


def _retention_log_path(manager, session):
    return Path(manager._events_log_path(session))


def _read_retention_log(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


@pytest.mark.parametrize("host", ["pi", "codex"])
@pytest.mark.parametrize("deltas", [1500, 2100])
def test_long_turn_keeps_prompt_tools_confirmation_and_end(event_log, host, deltas):
    session = ah.AgentSession("proj", "node", agent_cli=host)
    prompt = _append(event_log, session, "user_prompt", text="请读取附件", accepted_input=True,
                     attachments=[{"id": "fixture.xlsx"}])
    start = _append(event_log, session, "tool_execution_start", toolCallId="tool")
    finish = _append(event_log, session, "tool_execution_end", toolCallId="tool", result="结果")
    pending = _append(event_log, session, "confirm", confirm_id="confirmation")
    resolved = _append(event_log, session, "confirm_resolved", confirm_id="confirmation")
    for _ in range(deltas):
        _append_retention_delta(event_log, session)
    end = _end(event_log, session, "段" * deltas)

    path = _retention_log_path(event_log, session)
    records = _read_retention_log(path)
    by_seq = {record["seq"]: record for record in records}
    updates = sum(r["event"]["type"] == "message_update" for r in records)
    print(f"host={host} input_deltas={deltas} lines={len(records)} updates={updates} "
          f"prompt={prompt in by_seq} accepted_input={sum(r.get('accepted_input', False) for r in records)} "
          f"tools={(start in by_seq, finish in by_seq)} end={end in by_seq} path={path}")
    assert {prompt, start, finish, pending, resolved, end} <= by_seq.keys()
    assert by_seq[prompt]["accepted_input"]
    if deltas < ah.EVENTS_LOG_MAX_LINES:
        assert updates == deltas
    else:
        assert updates <= ah.EVENTS_LOG_MAX_LINES
    assert all(r["host"] == host for r in records)


def test_byte_cap_evicts_whole_turn_and_writes_one_prefix_notice(event_log, monkeypatch):
    monkeypatch.setattr(ah, "EVENTS_LOG_MAX_BYTES", 2400)
    session = ah.AgentSession("proj", "node")
    turns = []
    for i in range(4):
        first = _append(event_log, session, "user_prompt", text=f"问题 {i}", turn_id=f"t{i}")
        _append(event_log, session, "tool_execution_start", toolCallId=f"tool-{i}")
        _append(event_log, session, "tool_execution_end", toolCallId=f"tool-{i}", result="界" * 120)
        last = _end(event_log, session)
        turns.append((first, last))

    path = _retention_log_path(event_log, session)
    records = _read_retention_log(path)
    print(f"configured_byte_cap=2400 bytes={path.stat().st_size} seqs={[r['seq'] for r in records]} "
          f"types={[r['event']['type'] for r in records]} path={path}")
    notices = [r for r in records if r["event"]["type"] == "history_pruned"]
    assert len(notices) == 1 and notices[0] == records[0]
    notice = notices[0]["event"]
    watermark = notice["pruned_through_seq"]
    assert notice["seq"] == records[0]["seq"] == watermark
    assert notice["oldest_removed_seq"] == turns[0][0]
    assert notice["message"] == "更早的记录已清理"
    assert watermark in [last for _, last in turns[:-1]]
    assert [r["seq"] for r in records[1:]] == list(range(watermark + 1, turns[-1][1] + 1))
    assert path.stat().st_size <= 2400


def test_compaction_preserves_raw_survivors_and_restart_seq(event_log, monkeypatch):
    session = ah.AgentSession("proj", "node")
    monkeypatch.setattr(ah, "EVENTS_LOG_MAX_LINES", 100)
    prompt = _append(event_log, session, "user_prompt", text="题目")
    for _ in range(16):
        _append_retention_delta(event_log, session)
    end = _end(event_log, session, "段" * 16)
    path = _retention_log_path(event_log, session)
    before = {json.loads(line)["seq"]: line for line in path.read_bytes().splitlines(keepends=True)}

    monkeypatch.setattr(ah, "EVENTS_LOG_MAX_LINES", 4)
    event_log._truncate_events_log(session, str(path))
    after = {json.loads(line)["seq"]: line for line in path.read_bytes().splitlines(keepends=True)}
    restarted = ah.AgentSession("proj", "node")
    appended = _append(event_log, restarted, "user_prompt", text="再来一次")
    seqs = [r["seq"] for r in _read_retention_log(path)]
    print(f"before={len(before)} after={len(after)} prompt={prompt in after} "
          f"restarted_seq={appended} path={path}")
    assert list(after) == sorted(after)
    assert all(before[seq] == line for seq, line in after.items())
    assert seqs == sorted(set(seqs)) and appended == end + 1
    assert {prompt, end} <= after.keys()


def test_failed_compaction_write_leaves_original_intact(event_log, monkeypatch):
    session = ah.AgentSession("proj", "node")
    _append(event_log, session, "user_prompt", text="原始记录")
    for _ in range(16):
        _append_retention_delta(event_log, session)
    path = _retention_log_path(event_log, session)
    original = path.read_bytes()
    monkeypatch.setattr(ah, "EVENTS_LOG_MAX_LINES", 4)
    wrote_partial = False
    open_temporary = ah.NamedTemporaryFile

    def open_with_failure(*args, **kwargs):
        handle = open_temporary(*args, **kwargs)
        write = handle.write

        def fail(data):
            nonlocal wrote_partial
            write(data[:8])
            wrote_partial = True
            raise OSError("injected partial compaction write")

        handle.write = fail
        return handle

    initial_count = session._events_log_disposable_count
    with monkeypatch.context() as patch:
        patch.setattr(ah, "NamedTemporaryFile", open_with_failure)
        event_log._truncate_events_log(session, str(path))
    print(f"injected_partial_write={wrote_partial} original_unchanged={path.read_bytes() == original} path={path}")
    assert wrote_partial and path.read_bytes() == original
    assert session._events_log_disposable_count == initial_count
    assert list(path.parent.iterdir()) == [path]
    event_log._truncate_events_log(session, str(path))
    assert session._events_log_disposable_count <= ah.EVENTS_LOG_MAX_LINES


@pytest.mark.parametrize("separator", ["queued_input", "tool_execution_start", "other_host", "other_generation"])
def test_completed_segment_evicted_before_older_incomplete_segment(event_log, monkeypatch, separator):
    session = ah.AgentSession("proj", "node")
    _append(event_log, session, "user_prompt", text="问题")
    incomplete = [_append_retention_delta(event_log, session) for _ in range(2)]
    if separator == "other_host":
        assert event_log._persist_event(session, {"type": "confirm_resolved"}, host="codex", recovery=True)
    elif separator == "other_generation":
        assert event_log._persist_event(session, {"type": "confirm_resolved"}, generation=19, recovery=True)
    else:
        _append(event_log, session, separator)
    complete = [_append_retention_delta(event_log, session) for _ in range(4)]
    snapshot = _end(event_log, session, "段" * 4)
    _append(event_log, session, "tool_execution_start", toolCallId="tool")
    current = _append_retention_delta(event_log, session)

    monkeypatch.setattr(ah, "EVENTS_LOG_MAX_LINES", 6)
    path = _retention_log_path(event_log, session)
    event_log._truncate_events_log(session, str(path))
    seqs = {r["seq"] for r in _read_retention_log(path)}
    assert {*incomplete, snapshot, current} <= seqs
    assert not seqs.intersection(complete)


def test_native_codex_items_and_durable_lines_do_not_trigger_line_compaction(event_log, monkeypatch):
    session = ah.AgentSession("proj", "node", agent_cli="codex")
    replace = event_log._truncate_events_log
    scans = []

    def compact(session, path):
        scans.append(path)
        replace(session, path)

    monkeypatch.setattr(event_log, "_truncate_events_log", compact)
    _append(event_log, session, "user_prompt", text="问题")
    item = {"type": "item.completed", "item": {"type": "agent_message", "text": "完整的回答"}}
    answer, = map_codex_event(item)
    assert event_log._persist_event(session, answer, following=[
        {"type": "tool_execution_end", "toolCallId": str(i)} for i in range(2100)
    ])
    for _ in range(20):
        _append(event_log, session, "confirm", confirm_id="confirmation")
    assert not scans
    for _ in range(18):
        _append_retention_delta(event_log, session)
    monkeypatch.setattr(ah, "EVENTS_LOG_MAX_LINES", 4)
    last = _append(event_log, session, "agent_end")
    path = _retention_log_path(event_log, session)
    records = _read_retention_log(path)
    assert len(scans) == 1 and len(records) > 2100
    assert records[1]["event"] == answer
    assert records[-1]["seq"] == last


def test_oversized_open_turn_remains_intact_until_terminal_then_notice_preserves_cursor(event_log, monkeypatch):
    session = ah.AgentSession("proj", "node")
    monkeypatch.setattr(ah, "EVENTS_LOG_MAX_BYTES", 1200)
    prompt = _append(event_log, session, "user_prompt", text="问题")
    tool = _append(event_log, session, "tool_execution_end", result="界" * 500)
    path = _retention_log_path(event_log, session)
    retry = _append(event_log, session, "agent_end", willRetry=True)
    other_host = {"type": "agent_end"}
    assert event_log._persist_event(session, other_host, host="codex", recovery=True)
    assert [r["seq"] for r in _read_retention_log(path)] == [prompt, tool, retry, other_host["seq"]]
    terminal = _append(event_log, session, "agent_end")
    notice, = _read_retention_log(path)
    assert notice["event"]["type"] == "history_pruned" and notice["seq"] == terminal
    restarted = ah.AgentSession("proj", "node")
    assert _append(event_log, restarted, "user_prompt", text="下一问") == terminal + 1
