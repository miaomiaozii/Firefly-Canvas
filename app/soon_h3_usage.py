"""Server-owned Soon H3 result observations and their list-price estimate."""

import hashlib
import json
import re


HISTORY_KEYS = ("h3_channel", "h3_usage_observations", "h3_usage_estimate")
_CHANNELS = ("fal", "media")
_MAX_CANDIDATES = 8
_PRICING_VERSION = "soon-h3-v1"
# Integer units of $0.0000001. Reserve enough safe-integer headroom for every admitted slot.
_RATES = {"input_text_tokens": 23, "input_image_tokens": 15, "output_image_tokens": 38}
_MAX_REQUEST_UNITS = (2**53 - 1) // _MAX_CANDIDATES
_REQUEST_KEY = re.compile(r"[0-9a-f]{64}")


def _price_units(counts: dict) -> int:
    return sum(rate * counts[key] for key, rate in _RATES.items())


def _normalize_counts(counts: object) -> dict[str, int] | None:
    if not isinstance(counts, dict):
        return None
    normalized = {key: counts.get(key) for key in _RATES}
    if any(type(value) is not int or not 0 <= value <= _MAX_REQUEST_UNITS for value in normalized.values()):
        return None
    return normalized if _price_units(normalized) <= _MAX_REQUEST_UNITS else None


def parse_usage(payload: object) -> dict[str, int] | None:
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return None
    inputs, outputs = usage.get("input_tokens_details"), usage.get("output_tokens_details")
    if not isinstance(inputs, dict) or not isinstance(outputs, dict):
        return None
    return _normalize_counts({
        "input_text_tokens": inputs.get("text_tokens"),
        "input_image_tokens": inputs.get("image_tokens"),
        "output_image_tokens": outputs.get("image_tokens"),
    })


def receipt_request_key(project_id: str, task_id: str, candidate_index: int | str, slot: dict) -> str | None:
    channel = slot.get("channel", "fal")
    index = str(candidate_index)
    if (index not in map(str, range(_MAX_CANDIDATES)) or channel not in _CHANNELS
            or slot.get("soon_h3") is not True or slot.get("fal") is not True
            or not all(isinstance(slot.get(key), str) and slot[key] for key in ("identity", "task_id"))):
        return None
    return hashlib.sha256(json.dumps([project_id, task_id, index, slot["identity"], channel, slot["task_id"]],
                                    separators=(",", ":")).encode()).hexdigest()


def _candidate_count(record: dict) -> int | None:
    estimate = record.get("h3_usage_estimate")
    value = estimate.get("total_candidates") if isinstance(estimate, dict) else None
    return value if type(value) is int and 1 <= value <= _MAX_CANDIDATES else None


def _h3_usage_fields(channel: str, total: int, observations: dict) -> dict:
    known = [row["usage"] for row in observations.values() if row["usage"] is not None]
    complete = len(known) == total
    totals = {key: sum(usage[key] for usage in known) if complete else None for key in _RATES}
    return {
        "h3_channel": channel,
        "h3_usage_observations": observations,
        "h3_usage_estimate": {
            "pricing_version": _PRICING_VERSION,
            "status": "known" if complete else "partial" if known else "unknown",
            "estimated_cost_usd": _price_units(totals) / 10_000_000 if complete else None,
            **totals,
            "known_candidates": len(known),
            "total_candidates": total,
        },
    }


def history_fields(channel: str, total_candidates: int) -> dict:
    if (channel not in _CHANNELS or type(total_candidates) is not int
            or not 1 <= total_candidates <= _MAX_CANDIDATES):
        return {}
    return _h3_usage_fields(channel, total_candidates, {})


def merge_history_usage(prior: dict | None, incoming: dict | None) -> dict:
    """Merge only H3 fields from two snapshots of the same owned task."""
    prior, incoming = prior or {}, incoming or {}
    channel = prior.get("h3_channel")
    if channel not in _CHANNELS:
        channel = incoming.get("h3_channel")
    if channel not in _CHANNELS:
        return {}
    total = next((count for source in (prior, incoming) if source.get("h3_channel") == channel
                  and (count := _candidate_count(source)) is not None), None)
    if total is None:
        return {}
    observations = {}
    for source in (prior, incoming):
        rows = source.get("h3_usage_observations")
        if (source.get("h3_channel") != channel or _candidate_count(source) != total
                or not isinstance(rows, dict)):
            continue
        for index in map(str, range(total)):
            row = rows.get(index)
            key = row.get("request_key") if isinstance(row, dict) else None
            if not isinstance(key, str) or not _REQUEST_KEY.fullmatch(key):
                continue
            bound = observations.get(index)
            # The first request owns the slot; the first valid counts for that request win.
            if bound and (bound["request_key"] != key or bound["usage"] is not None):
                continue
            observations[index] = {"request_key": key, "usage": _normalize_counts(row.get("usage"))}
    return _h3_usage_fields(channel, total, observations)


def replace_history_usage(record: dict, fields: dict) -> None:
    for key in HISTORY_KEYS:
        record.pop(key, None)
    record.update(fields)
