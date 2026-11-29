"""Process-local accounting for hosted Codex exec JSONL (#542)."""
from dataclasses import dataclass


_COUNTERS = ('input_tokens', 'output_tokens', 'cached_input_tokens',
             'cache_write_input_tokens', 'reasoning_output_tokens')
_MAX_SQLITE_INTEGER = (1 << 63) - 1


@dataclass(frozen=True)
class CodexUsageBaseline:
    thread_id: str
    counters: tuple[int, ...]


@dataclass
class CodexUsageObservation:
    thread_id: str = ''
    started: bool = False
    completed: bool = False
    invalid: bool = False
    counters: tuple[int, ...] | None = None

    def observe(self, raw: dict) -> None:
        kind = raw.get('type')
        if kind == 'thread.started':
            ident = raw.get('thread_id')
            if type(ident) is not str or not ident.strip() or self.thread_id or self.started:
                self.invalid = True
            else:
                self.thread_id = ident
        elif kind in ('turn.started', 'task_started'):
            if not self.thread_id or self.started:
                self.invalid = True
            self.started = True
        elif kind == 'turn.completed':
            if not self.started or self.completed:
                self.invalid = True
            self.completed = True
            usage = raw.get('usage')
            if not isinstance(usage, dict):
                return
            values = tuple(usage.get(key) for key in _COUNTERS)
            if (all(type(value) is int and 0 <= value <= _MAX_SQLITE_INTEGER for value in values)
                    and any(values) and values[0] + values[1] <= _MAX_SQLITE_INTEGER
                    and _usage_subsets_fit(values)):
                self.counters = values

    def settle(self, *, resume_binding: str | None, previous_binding: str | None,
               baseline: CodexUsageBaseline | None) -> tuple[CodexUsageBaseline | None, dict]:
        if self.invalid or not self.completed or self.counters is None or not self.thread_id:
            return None, {}
        if resume_binding is not None and self.thread_id != resume_binding:
            return None, {}
        if resume_binding is None and self.thread_id == previous_binding:
            return None, {}
        next_baseline = CodexUsageBaseline(self.thread_id, self.counters)
        if resume_binding is None:
            return next_baseline, dict(zip(_COUNTERS, self.counters))
        if baseline is None or baseline.thread_id != resume_binding:
            return next_baseline, {}
        delta = tuple(value - previous for value, previous in zip(self.counters, baseline.counters))
        # An otherwise clean reset can seed a new baseline, but not count this turn.
        if min(delta) < 0 or not _usage_subsets_fit(delta):
            return next_baseline, {}
        return next_baseline, dict(zip(_COUNTERS, delta))


def _usage_subsets_fit(counters: tuple[int, ...]) -> bool:
    input_tokens, output_tokens, cached_input, _, reasoning_output = counters
    return cached_input <= input_tokens and reasoning_output <= output_tokens
