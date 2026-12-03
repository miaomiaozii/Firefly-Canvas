"""Read-only projection of the trusted prompt library for prompts.search."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets

from fastapi import HTTPException

from app.core import normalize_prompt_category_id, sanitize_asset_name
from app.services.agent_errors import agent_error
from firefly_json_io import CORRUPT_MARK


_PROMPT_SEARCH_PREVIEW_CHARS = 1024
_PROMPT_SEARCH_MAX_FILTER_CHARS = 200
_PROMPT_SEARCH_ID = re.compile(r'[^A-Za-z0-9_-]+')
_PROMPT_SEARCH_CURSOR = re.compile(r'v1\.([1-9][0-9]{0,15})\.([a-f0-9]{64})\.([a-f0-9]{64})')
# A cursor is opaque to callers and valid only for this server process.
_PROMPT_SEARCH_CURSOR_KEY = secrets.token_bytes(32)


def _prompt_search_argument(message: str, hint: str = 'Check the prompts.search arguments.') -> HTTPException:
    return agent_error(400, 'INVALID_ARGUMENT', message, hint)


def _prompt_search_stale() -> HTTPException:
    return agent_error(409, 'CURSOR_STALE', 'The prompt library snapshot or search filters changed.',
                       'Restart prompts.search without a cursor.')


def _prompt_search_read_source(path: Path) -> bytes | None:
    try:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            # A sibling may have been quarantined by the normal UI reader. Do not hide data loss as an empty library.
            prefix = path.name + CORRUPT_MARK
            try:
                quarantined = any(entry.name.startswith(prefix) for entry in path.parent.iterdir())
            except FileNotFoundError:
                quarantined = False
            if quarantined:
                raise agent_error(500, 'PROMPT_LIBRARY_CORRUPT', 'The prompt library was quarantined.',
                                  'Ask the user to restore the prompt library before retrying.')
            return None
    except OSError as exc:
        raise agent_error(500, 'PROMPT_LIBRARY_UNREADABLE', 'The prompt library could not be read.',
                          'Ask the user to check the prompt library storage.') from exc


def _prompt_search_records(records: list, prefix: str):
    def normalized_id(record):
        stored = record.get('id') or (record.get('item_id') if prefix == 'tpl' else None)
        return _PROMPT_SEARCH_ID.sub('_', str(stored))[:60] if stored else ''

    entries = [(record, normalized_id(record)) for record in records if isinstance(record, dict)]
    reserved = {ident for _, ident in entries if ident}
    seen = set()
    for record, ident in entries:
        if not ident:
            # Use a content alias so insertions do not redirect a legacy entry's exact lookup.
            encoded = json.dumps(record, sort_keys=True, separators=(',', ':')).encode('ascii')
            base = f'{prefix}_legacy_{hashlib.sha256(encoded).hexdigest()[:24]}'
            ident, suffix = base, 1
            while ident in reserved or ident in seen:
                ident = f'{base}_{suffix}'
                suffix += 1
        if ident not in seen:
            seen.add(ident)
            yield ident, record


def _prompt_search_rows(raw: bytes | None) -> list[dict]:
    if raw is None:
        return []

    def reject_constant(_constant):
        raise ValueError('Non-JSON numeric constant')

    try:
        data = json.loads(raw.decode('utf-8-sig'), parse_constant=reject_constant)
        libraries = data.get('libraries') if isinstance(data, dict) else None
        if not isinstance(libraries, list):
            raise ValueError('Missing libraries list')
        rows = []
        for library_id, library in _prompt_search_records(libraries, 'lib'):
            items = library.get('items')
            if items is None:
                continue
            if not isinstance(items, list):
                raise ValueError('Invalid items list')
            for ident, item in _prompt_search_records(items, 'tpl'):
                # Project only the searchable fields; normalizing the whole library also seeds and assigns timestamps.
                row = {
                    'id': ident,
                    'library_id': library_id,
                    'name': sanitize_asset_name(item.get('name'), '提示词'),
                    'category': normalize_prompt_category_id(item.get('category')),
                    'positive': str(item.get('positive') or item.get('text') or '').strip(),
                    'negative': str(item.get('negative') or '').strip(),
                }
                # Escaped lone surrogates cannot be returned as UTF-8.
                for field in ('name', 'positive', 'negative'):
                    row[field].encode('utf-8')
                rows.append(row)
        return rows
    except (ValueError, RecursionError) as exc:
        raise agent_error(500, 'PROMPT_LIBRARY_CORRUPT', 'The prompt library is corrupt.',
                          'Ask the user to restore the prompt library before retrying.') from exc


def _prompt_search_cursor_tag(payload: str) -> str:
    return hmac.digest(_PROMPT_SEARCH_CURSOR_KEY, payload.encode('ascii'), 'sha256').hex()


def _prompt_search_cursor_parts(cursor: str) -> tuple[int, str]:
    parts = _PROMPT_SEARCH_CURSOR.fullmatch(cursor)
    if parts is None or not hmac.compare_digest(parts[3], _prompt_search_cursor_tag(cursor.rsplit('.', 1)[0])):
        raise _prompt_search_argument('Invalid prompt search cursor.', 'Restart prompts.search without a cursor.')
    return int(parts[1]), parts[2]


def _prompt_search_project(row: dict, *, full: bool) -> dict:
    positive, negative = row['positive'], row['negative']
    max_chars = _PROMPT_SEARCH_PREVIEW_CHARS
    if full or len(positive) + len(negative) <= max_chars:
        return {**row, 'truncated': False}
    # Share the preview budget between nonempty fields, lending any unused half to the other field.
    positive_cap = min(len(positive), max(max_chars // 2, max_chars - len(negative)))
    return {**row, 'positive': positive[:positive_cap], 'negative': negative[:max_chars - positive_cap],
            'truncated': True}


def search_agent_prompts(
    prompt_library_path: str | os.PathLike[str],
    *,
    query: str | None = None,
    category: str | None = None,
    library_id: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
    id: str | None = None,
) -> dict:
    """Search in stored order, or fetch one full item by exact ID (optionally library-scoped).

    Only trusted routing code supplies the path. A missing file is empty; this tool
    neither seeds a system library nor calls the UI reader's normalization/write path.
    """
    for name, value in (('query', query), ('category', category), ('library_id', library_id), ('id', id)):
        if value is None:
            continue
        if not isinstance(value, str):
            raise _prompt_search_argument(f'{name} must be a string.')
        if len(value) > _PROMPT_SEARCH_MAX_FILTER_CHARS:
            raise _prompt_search_argument(f'{name} must be at most {_PROMPT_SEARCH_MAX_FILTER_CHARS} characters.')
    if cursor is not None and not isinstance(cursor, str):
        raise _prompt_search_argument('cursor must be a string.')
    if type(limit) is not int or not 1 <= limit <= 50:
        raise _prompt_search_argument('limit must be an integer between 1 and 50.')
    term = (query or '').strip().casefold()
    category = (category or '').strip()
    category_id = normalize_prompt_category_id(category) if category else ''
    library_id = (library_id or '').strip()
    if id is not None:
        id = id.strip()
        if not id or term or category or cursor is not None:
            raise _prompt_search_argument('Exact id lookup requires a nonempty id and no query, category, or cursor.')
    prior = _prompt_search_cursor_parts(cursor) if cursor is not None else None
    path = Path(prompt_library_path)
    raw = _prompt_search_read_source(path)
    rows = _prompt_search_rows(raw)
    matched = [row for row in rows if (not library_id or row['library_id'] == library_id)
               and (not category_id or row['category'] == category_id)
               and (id is None or row['id'] == id)
               and (not term or any(term in row[field].casefold() for field in ('name', 'positive', 'negative')))]
    total = len(matched)
    if id is not None:
        if not total:
            raise agent_error(404, 'NOT_FOUND', 'No prompt matched this id.',
                              'Use prompts.search without id to find a prompt and its library_id.')
        if total > 1:
            raise _prompt_search_argument('The id matches prompts in multiple libraries.',
                                          'Pass the library_id from the search result.')
        return {'items': [_prompt_search_project(matched[0], full=True)], 'total_matched': 1, 'next_cursor': None}

    # Hash the bytes we actually parsed, not mtime or a second read that might see a different version.
    source = hashlib.sha256(raw).hexdigest() if raw is not None else None
    binding = hashlib.sha256(json.dumps((os.path.normcase(os.path.abspath(path)), source,
                                        term, category_id, library_id)).encode('ascii')).hexdigest()
    offset = 0
    if prior is not None:
        offset, previous_binding = prior
        if previous_binding != binding or offset >= total:
            raise _prompt_search_stale()
    end = offset + limit
    next_cursor = None
    if end < total:
        payload = f'v1.{end}.{binding}'
        next_cursor = f'{payload}.{_prompt_search_cursor_tag(payload)}'
    return {'items': [_prompt_search_project(row, full=False) for row in matched[offset:end]],
            'total_matched': total, 'next_cursor': next_cursor}
