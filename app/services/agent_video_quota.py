"""Project-private video dispatch authority for #572.

The Store must persist registration first and call claim_dispatch only at the
sole sender boundary, after strict human approval and final admission checks.
Only a live caller receiving `claimed` may submit once. Readback or recovery
never grants permission. A crash before the commit leaves no quota charge; a
crash after it (even before return or POST) consumes the approval and quota.
Reset cannot reopen a dispatch claim, and task/history deletion is unrelated.
"""
from __future__ import annotations

import errno
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Literal

VIDEO_QUOTA_LIMIT = 50
_LEDGER_DIRECTORY = ".agent-video-quota"
_LEDGER_NAME = "quota.sqlite3"
_APPLICATION_ID = 0x46465651
_SCHEMA_VERSION = 1
_OPAQUE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,191}")

DispatchOutcome = Literal["claimed", "exhausted", "stale"]


class AgentVideoQuotaStorageError(RuntimeError):
    """Do not send or retry an approval when the ledger is unavailable."""


@dataclass(frozen=True)
class VideoQuotaStatus:
    epoch: int
    used: int

    @property
    def limit(self) -> int:
        return VIDEO_QUOTA_LIMIT

    @property
    def remaining(self) -> int:
        return self.limit - self.used


@dataclass(frozen=True)
class VideoQuotaClaim:
    outcome: Literal["claimed", "duplicate", "exhausted", "stale"]
    quota: VideoQuotaStatus


@dataclass(frozen=True)
class VideoQuotaReset:
    outcome: Literal["reset", "duplicate", "stale", "not_exhausted"]
    quota: VideoQuotaStatus


def _require_id(value: str) -> None:
    if not isinstance(value, str) or not _OPAQUE_ID.fullmatch(value):
        raise ValueError("Expected a stable opaque Agent video quota ID")


def _require_epoch(epoch: int) -> None:
    if type(epoch) is not int or epoch < 0:
        raise ValueError("Expected a nonnegative Agent video quota epoch")


def _present(path: Path, *, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse_tag = getattr(info, "st_reparse_tag", 0)
    attributes = getattr(info, "st_file_attributes", 0)
    redirect = attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and (
        not reparse_tag or reparse_tag & 0x20000000
    )
    valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not valid_type or redirect:
        raise AgentVideoQuotaStorageError("Unexpected Agent video quota ledger file type")
    return True


class AgentVideoQuota:
    """Uses a validated local ProjectStore directory, never a request pathname.

    Session IDs identify real conversations across process restart, not their
    transport, current turn, or host generation. All approval IDs are stable
    and unique in the project, including across sessions and reset cards.
    This authority does not authenticate either the session or human decision.
    """

    def __init__(self, project_dir: Path | str) -> None:
        project_dir = Path(project_dir)
        if not project_dir.is_absolute():
            raise ValueError("Expected an absolute ProjectStore directory")
        self._project_dir = project_dir
        self._path = project_dir / _LEDGER_DIRECTORY / _LEDGER_NAME

    def _exists(self) -> bool:
        if not self._project_dir.is_dir():
            raise AgentVideoQuotaStorageError("Agent video quota project is unavailable")
        if not _present(self._path.parent, directory=True):
            return False
        # The private directory is published only with a complete database inside it.
        if not _present(self._path):
            raise AgentVideoQuotaStorageError("Agent video quota ledger is missing its database")
        _present(self._path.with_name(_LEDGER_NAME + "-journal"))
        for suffix in ("-wal", "-shm"):
            if _present(self._path.with_name(_LEDGER_NAME + suffix)):
                raise AgentVideoQuotaStorageError("Unexpected Agent video quota journal mode")
        return True

    @staticmethod
    def _open(path: Path, *, initialize: bool = False) -> sqlite3.Connection:
        # Only the staging database may be created by SQLite.
        mode = "rwc" if initialize else "rw"
        return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None)

    @staticmethod
    def _configure(db: sqlite3.Connection) -> None:
        if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise AgentVideoQuotaStorageError("Unexpected Agent video quota journal mode")
        # EXTRA syncs the rollback-journal transaction, including journal unlink where supported.
        db.execute("PRAGMA synchronous=EXTRA")
        if db.execute("PRAGMA synchronous").fetchone() != (3,):
            raise AgentVideoQuotaStorageError("Agent video quota durability is unavailable")

    def _initialize(self) -> None:
        # A failed initializer may leave staging behind, but never a blank live ledger.
        with tempfile.TemporaryDirectory(prefix=".agent-video-quota-", dir=self._project_dir) as name:
            staging = Path(name)
            with closing(self._open(staging / _LEDGER_NAME, initialize=True)) as db:
                self._configure(db)
                db.execute("BEGIN IMMEDIATE")
                db.execute(f"PRAGMA application_id={_APPLICATION_ID}")
                db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
                db.execute("""
                    CREATE TABLE quota_events (
                        approval_id TEXT PRIMARY KEY NOT NULL,
                        session_id TEXT NOT NULL,
                        epoch INTEGER NOT NULL CHECK (epoch >= 0),
                        kind TEXT NOT NULL,
                        recorded_at TEXT NOT NULL,
                        actor_id TEXT,
                        previous_used INTEGER,
                        CHECK ((kind IN ('claimed', 'exhausted', 'stale')
                                AND actor_id IS NULL AND previous_used IS NULL)
                               OR (kind IN ('reset', 'reset_stale', 'reset_not_exhausted')
                                   AND actor_id IS NOT NULL AND previous_used IS NOT NULL
                                   AND previous_used BETWEEN 0 AND 50))
                    ) STRICT
                """)
                db.execute("CREATE INDEX quota_session_epoch ON quota_events (session_id, kind, epoch)")
                db.commit()
            # Directory rename publishes the complete schema in one step; it cannot
            # overwrite the nonempty directory of a racing initializer.
            try:
                os.rename(staging, self._path.parent)
            except OSError as exc:
                if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not self._exists():
                    raise

    @contextmanager
    def _transaction(
        self, *, write: bool, initialize: bool = False,
    ) -> Iterator[sqlite3.Connection | None]:
        try:
            if not self._exists():
                if not initialize:
                    yield None
                    return
                self._initialize()
                if not self._exists():
                    raise AgentVideoQuotaStorageError("Agent video quota ledger could not be initialized")
            with closing(self._open(self._path)) as db:
                self._configure(db)
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if (db.execute("PRAGMA application_id").fetchone() != (_APPLICATION_ID,)
                        or db.execute("PRAGMA user_version").fetchone() != (_SCHEMA_VERSION,)
                        or db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",)):
                    raise AgentVideoQuotaStorageError("Invalid Agent video quota ledger")
                yield db
                db.commit()
        except (OSError, sqlite3.Error) as exc:
            raise AgentVideoQuotaStorageError("Agent video quota ledger unavailable; do not submit") from exc

    @staticmethod
    def _status(db: sqlite3.Connection | None, session_id: str) -> VideoQuotaStatus:
        if db is None:
            return VideoQuotaStatus(epoch=0, used=0)
        epoch = db.execute(
            "SELECT COALESCE(MAX(epoch), 0) FROM quota_events WHERE session_id=? AND kind='reset'",
            (session_id,),
        ).fetchone()[0]
        used = db.execute(
            "SELECT COUNT(*) FROM quota_events WHERE session_id=? AND kind='claimed' AND epoch=?",
            (session_id, epoch),
        ).fetchone()[0]
        if used > VIDEO_QUOTA_LIMIT:
            raise AgentVideoQuotaStorageError("Invalid Agent video quota usage")
        return VideoQuotaStatus(epoch=epoch, used=used)

    @staticmethod
    def _record(
        db: sqlite3.Connection, session_id: str, approval_id: str, epoch: int, kind: str,
        *, actor_id: str | None = None, previous_used: int | None = None,
    ) -> None:
        db.execute(
            "INSERT INTO quota_events (approval_id, session_id, epoch, kind, recorded_at, "
            "actor_id, previous_used) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (approval_id, session_id, epoch, kind, datetime.now(timezone.utc).isoformat(),
             actor_id, previous_used),
        )

    @staticmethod
    def _seen(db: sqlite3.Connection, approval_id: str) -> bool:
        return db.execute("SELECT 1 FROM quota_events WHERE approval_id=?", (approval_id,)).fetchone() is not None

    def status(self, session_id: str) -> VideoQuotaStatus:
        _require_id(session_id)
        with self._transaction(write=False) as db:
            return self._status(db, session_id)

    def dispatch_outcome(self, session_id: str, approval_id: str) -> DispatchOutcome | None:
        """Historical outcome, never permission to POST, even when `claimed`."""
        _require_id(session_id)
        _require_id(approval_id)
        with self._transaction(write=False) as db:
            if db is None:
                return None
            row = db.execute(
                "SELECT kind FROM quota_events WHERE session_id=? AND approval_id=?",
                (session_id, approval_id),
            ).fetchone()
            if row == ("claimed",):
                return "claimed"
            if row == ("exhausted",):
                return "exhausted"
            if row == ("stale",):
                return "stale"
            return None

    def claim_dispatch(
        self, session_id: str, approval_id: str, *, expected_epoch: int | None = None,
    ) -> VideoQuotaClaim:
        """Pass the epoch bound to the approval; only a committed `claimed` permits send."""
        _require_id(session_id)
        _require_id(approval_id)
        if expected_epoch is not None:
            _require_epoch(expected_epoch)
        with self._transaction(write=True, initialize=True) as db:
            assert db is not None
            quota = self._status(db, session_id)
            if self._seen(db, approval_id):
                return VideoQuotaClaim("duplicate", quota)
            if expected_epoch is not None and expected_epoch != quota.epoch:
                self._record(db, session_id, approval_id, quota.epoch, "stale")
                return VideoQuotaClaim("stale", quota)
            if not quota.remaining:
                # A reset may permit a new approval, but must not revive this one.
                self._record(db, session_id, approval_id, quota.epoch, "exhausted")
                return VideoQuotaClaim("exhausted", quota)
            self._record(db, session_id, approval_id, quota.epoch, "claimed")
            return VideoQuotaClaim("claimed", VideoQuotaStatus(quota.epoch, quota.used + 1))

    def reset(
        self, session_id: str, *, expected_epoch: int, approval_id: str, actor_id: str,
    ) -> VideoQuotaReset:
        """CAS for an already verified human reset decision bound to this exhausted epoch."""
        _require_id(session_id)
        _require_id(approval_id)
        _require_id(actor_id)
        _require_epoch(expected_epoch)
        with self._transaction(write=True, initialize=True) as db:
            assert db is not None
            quota = self._status(db, session_id)
            if self._seen(db, approval_id):
                return VideoQuotaReset("duplicate", quota)
            if expected_epoch != quota.epoch:
                self._record(db, session_id, approval_id, quota.epoch, "reset_stale",
                             actor_id=actor_id, previous_used=quota.used)
                return VideoQuotaReset("stale", quota)
            if quota.remaining:
                self._record(db, session_id, approval_id, quota.epoch, "reset_not_exhausted",
                             actor_id=actor_id, previous_used=quota.used)
                return VideoQuotaReset("not_exhausted", quota)
            new_epoch = quota.epoch + 1
            self._record(db, session_id, approval_id, new_epoch, "reset",
                         actor_id=actor_id, previous_used=quota.used)
            return VideoQuotaReset("reset", VideoQuotaStatus(new_epoch, 0))
