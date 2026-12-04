"""Retention policy for node-local agent event JSONL (#562)."""
import json
from dataclasses import dataclass


HISTORY_PRUNED = "history_pruned"
_STREAM_BOUNDARIES = frozenset({
    "message_start", "message_end", "user_prompt", "turn_start", "turn_end", "agent_start", "agent_end",
    "tool_execution_start", "tool_execution_update", "tool_execution_end", "queued_input", "system_continuation",
})


def is_disposable_event_record(record: dict) -> bool:
    event = record.get("event")
    if not isinstance(event, dict) or record.get("accepted_input") or record.get("input_binding"):
        return False
    if event.get("type") == "usage":
        return True
    if event.get("type") != "message_update":
        return False
    # Codex's native adapter encodes a completed item as a delta without a stream envelope.
    return record.get("host") != "codex" or isinstance(event.get("message"), dict)


def _has_assistant_snapshot(event: dict) -> bool:
    message = event.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return False
    content = message.get("content")
    if isinstance(content, str):
        return bool(content)
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str) and part["text"]
        for part in content
    )


def _prune_notice(record: dict, oldest_removed_seq: int) -> bytes:
    seq = record["seq"]
    host, generation = record.get("host", "pi"), record.get("generation", 0)
    event = {
        "type": HISTORY_PRUNED, "seq": seq, "host": host, "generation": generation,
        "oldest_removed_seq": oldest_removed_seq, "pruned_through_seq": seq,
        "message": "更早的记录已清理",
    }
    envelope = {
        "seq": seq, "ts": record.get("ts"), "host": host, "generation": generation,
        "project_id": record.get("project_id"), "node_id": record.get("node_id"), "event": event,
    }
    return (json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


@dataclass
class CompactedEventLog:
    lines: list[bytes] | None
    disposable_count: int
    byte_count: int


def compact_event_lines(lines: list[bytes], max_disposable_lines: int, max_bytes: int) -> CompactedEventLog:
    """Choose retained lines without re-encoding any survivor or changing its sequence."""
    size = sum(map(len, lines))
    if not lines:
        return CompactedEventLog(None, 0, 0)

    disposable = bytearray(len(lines))
    pending, completed = [], {}
    stream_scope = None
    # Replay's turn boundary is a user_prompt; queued steers and tool cycles do not split it.
    boundaries = []
    first_seq = None
    notice = b""
    old_notice = False
    tail_scope = None
    last = None
    for index, line in enumerate(lines):
        record = json.loads(line)
        seq, event = record["seq"], record["event"]
        if type(seq) is not int or seq <= 0 or (last is not None and seq <= last["seq"]):
            raise ValueError("events log sequences must be strictly increasing")
        kind = event.get("type")
        scope = (record.get("host", "pi"), record.get("generation", 0))
        if scope != stream_scope:
            pending = []
            stream_scope = scope
        if kind == HISTORY_PRUNED and index == 0:
            first_seq = event["oldest_removed_seq"]
            notice = line
            old_notice = True
        elif first_seq is None:
            first_seq = seq
        if kind == "user_prompt":
            if index > int(old_notice):
                boundaries.append((index, last))
            tail_scope = scope
        elif kind in ("agent_start", "turn_start") or (kind == "system_continuation" and event.get("delivery") != "queued"):
            tail_scope = scope
        elif kind == "agent_end" and scope == tail_scope and event.get("willRetry") is not True:
            tail_scope = None

        if is_disposable_event_record(record):
            disposable[index] = 1
            if kind == "message_update":
                pending.append(index)
        elif kind in _STREAM_BOUNDARIES:
            if pending and kind == "message_end" and _has_assistant_snapshot(event):
                completed[pending[0]] = pending
            pending = []
        last = record

    disposable_count = sum(disposable)
    if disposable_count <= max_disposable_lines and size <= max_bytes:
        return CompactedEventLog(None, disposable_count, size)

    # Leave headroom after hitting the line limit; sustained streaming must not replace on every append.
    target = max_disposable_lines
    if disposable_count > target:
        target -= max(1, target // 10) if target else 0
    keep = bytearray(b"\1") * len(lines)

    def discard(index: int) -> None:
        nonlocal size, disposable_count
        size -= len(lines[index])
        disposable_count -= disposable[index]
        keep[index] = 0

    for index in range(len(lines)):
        if size <= max_bytes and disposable_count <= target:
            break
        # Removing a complete snapshot's deltas in one group avoids replaying a partial draft.
        for item in completed.get(index, ()):
            discard(item)

    # Keep the last appended cursor unless a whole-prefix notice takes its place.
    for index in range(len(lines) - 1):
        if size <= max_bytes and disposable_count <= target:
            break
        if disposable[index] and keep[index]:
            discard(index)

    original_start = int(old_notice)
    start = original_start
    # A running oversized tail is kept intact until it closes; evicting its prefix
    # now would expose subsequent tool/confirmation records as a half turn.
    if tail_scope is None and len(lines) > original_start:
        boundaries.append((len(lines), last))
    for end, record in boundaries:
        if size <= max_bytes:
            break
        size -= len(notice)
        for index in range(start, end):
            if keep[index]:
                discard(index)
        notice = _prune_notice(record, first_seq)
        size += len(notice)
        start = end

    if start == original_start and all(keep):
        return CompactedEventLog(None, disposable_count, size)
    retained = [line for index, line in enumerate(lines) if index >= start and keep[index]]
    if notice:
        retained.insert(0, notice)
    return CompactedEventLog(retained, disposable_count, size)
