"""Crash-safe SQLite ledger; quote consumption and budget reservation are atomic."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from gpu_scout.errors import ToolError
from gpu_scout.models import AuditEvent, AuditLog, Lease, Quote

SCHEMA_VERSION = 1


class Store:
    def __init__(self, path: Path, commitment_limit_usd: Decimal) -> None:
        self.path = path
        self.limit = commitment_limit_usd
        if not commitment_limit_usd.is_finite() or commitment_limit_usd <= 0:
            raise ValueError("Commitment limit must be finite and positive")
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA_VERSION):
                raise ToolError("Unsupported ledger schema; back up and upgrade GPU Scout")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS quotes (
                    quote_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL CHECK(json_valid(payload)),
                    approved INTEGER NOT NULL DEFAULT 0 CHECK(approved IN (0,1))
                );
                CREATE TABLE IF NOT EXISTS leases (
                    lease_id TEXT PRIMARY KEY,
                    quote_id TEXT NOT NULL UNIQUE REFERENCES quotes(quote_id),
                    idempotency_key TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN
                      ('provisioning','active','uncertain','terminating','terminated')),
                    payload TEXT NOT NULL CHECK(json_valid(payload))
                );
                CREATE TABLE IF NOT EXISTS audit (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    at TEXT NOT NULL,
                    event TEXT NOT NULL,
                    lease_id TEXT REFERENCES leases(lease_id)
                );
                CREATE TABLE IF NOT EXISTS transfers (
                    lease_id TEXT NOT NULL REFERENCES leases(lease_id),
                    direction TEXT NOT NULL CHECK(direction IN ('upload','download')),
                    bytes INTEGER NOT NULL CHECK(bytes >= 0)
                );
                CREATE INDEX IF NOT EXISTS leases_state ON leases(state);
                CREATE TABLE IF NOT EXISTS ledger_policy (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    commitment_limit TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS running_commands (
                    lease_id TEXT PRIMARY KEY REFERENCES leases(lease_id)
                );
                PRAGMA user_version=1;
            """)
        with self.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO ledger_policy VALUES(1,?)", (str(commitment_limit_usd),)
            )
            persisted_limit = db.execute(
                "SELECT commitment_limit FROM ledger_policy WHERE id=1"
            ).fetchone()[0]
            if Decimal(persisted_limit) != commitment_limit_usd:
                raise ToolError("Commitment cap conflicts with the ledger's configured limit")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()

    @staticmethod
    def audit(db: sqlite3.Connection, event: str, lease_id: str | None = None) -> None:
        # Deliberately omit prompts, argv, local paths, raw provider responses and credentials.
        db.execute(
            "INSERT INTO audit(at,event,lease_id) VALUES(?,?,?)",
            (datetime.now(UTC).isoformat(), event, lease_id),
        )

    def save_quote(self, quote: Quote) -> None:
        quote = Quote.model_validate_json(quote.model_dump_json())
        with self.transaction() as db:
            db.execute(
                "INSERT INTO quotes(quote_id,payload) VALUES(?,?)",
                (quote.quote_id, quote.model_dump_json()),
            )
            self.audit(db, "quote_created")

    def quote(self, quote_id: str) -> Quote:
        with closing(self._connect()) as db:
            row = db.execute("SELECT payload FROM quotes WHERE quote_id=?", (quote_id,)).fetchone()
        if row is None:
            raise ToolError("Unknown quote; create a fresh quote_gpu first")
        return Quote.model_validate_json(row[0])

    def approve_quote(self, quote_id: str, now: datetime) -> Quote:
        """Operator-only entry point; deliberately not exposed through MCP."""
        quote = self.quote(quote_id)
        if quote.expires_at <= now:
            raise ToolError("Quote expired; survey and quote again")
        with self.transaction() as db:
            db.execute("UPDATE quotes SET approved=1 WHERE quote_id=?", (quote_id,))
            self.audit(db, "quote_approved_by_operator")
        return quote

    def reserve(self, lease: Lease, now: datetime, allow_paid: bool) -> tuple[Lease, bool]:
        lease = Lease.model_validate_json(lease.model_dump_json())
        with self.transaction() as db:
            row = db.execute(
                "SELECT payload FROM leases WHERE idempotency_key=?", (lease.idempotency_key,)
            ).fetchone()
            if row:
                prior = Lease.model_validate_json(row[0])
                if prior.quote_id != lease.quote_id:
                    raise ToolError("Idempotency key already belongs to a different quote")
                return prior, False
            row = db.execute(
                "SELECT payload,approved FROM quotes WHERE quote_id=?", (lease.quote_id,)
            ).fetchone()
            if row is None:
                raise ToolError("Unknown quote")
            quote = Quote.model_validate_json(row[0])
            if quote.expires_at <= now:
                raise ToolError("Quote expired; survey and quote again")
            if not lease.simulation and (not allow_paid or not row[1]):
                raise ToolError("Paid actions disabled or quote lacks operator approval")
            if db.execute("SELECT 1 FROM leases WHERE quote_id=?", (lease.quote_id,)).fetchone():
                raise ToolError("Quote already consumed; inspect list_leases")
            total = sum(
                (
                    Lease.model_validate_json(r[0]).reserved_usd
                    for r in db.execute("SELECT payload FROM leases")
                ),
                Decimal("0"),
            )
            if total + lease.reserved_usd > self.limit:
                raise ToolError("Cumulative commitment cap exceeded; no resource was created")
            db.execute(
                "INSERT INTO leases VALUES(?,?,?,?,?)",
                (
                    lease.lease_id,
                    lease.quote_id,
                    lease.idempotency_key,
                    lease.state,
                    lease.model_dump_json(),
                ),
            )
            self.audit(db, "budget_reserved", lease.lease_id)
            return lease, True

    def get(self, lease_id: str) -> Lease:
        with closing(self._connect()) as db:
            row = db.execute("SELECT payload FROM leases WHERE lease_id=?", (lease_id,)).fetchone()
        if row is None:
            raise ToolError("Unknown lease; use list_leases")
        return Lease.model_validate_json(row[0])

    def leases(self) -> list[Lease]:
        with closing(self._connect()) as db:
            return [
                Lease.model_validate_json(row[0])
                for row in db.execute("SELECT payload FROM leases ORDER BY rowid")
            ]

    def audit_log(self, limit: int = 50) -> AuditLog:
        if not 1 <= limit <= 1000:
            raise ToolError("Audit limit must be between 1 and 1000")
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT sequence, at, event, lease_id FROM audit ORDER BY sequence DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return AuditLog(
            events=[
                AuditEvent(
                    sequence=seq, at=datetime.fromisoformat(at), event=event, lease_id=lease_id
                )
                for seq, at, event, lease_id in rows
            ]
        )

    def transition(self, lease: Lease, expected: str, event: str) -> Lease:
        # model_copy(update=...) skips validation; never persist an unchecked adapter value.
        lease = Lease.model_validate_json(lease.model_dump_json())
        with self.transaction() as db:
            cursor = db.execute(
                "UPDATE leases SET state=?,payload=? WHERE lease_id=? AND state=?",
                (lease.state, lease.model_dump_json(), lease.lease_id, expected),
            )
            if cursor.rowcount != 1:
                raise ToolError("Lease state changed concurrently; inspect list_leases and retry")
            self.audit(db, event, lease.lease_id)
        return lease

    def reserve_transfer(self, lease_id: str, direction: str, size: int, limit: int) -> None:
        with self.transaction() as db:
            lease = db.execute("SELECT state FROM leases WHERE lease_id=?", (lease_id,)).fetchone()
            if lease is None or lease[0] != "active":
                raise ToolError("Artifact transfer requires an active lease")
            used = db.execute(
                "SELECT COALESCE(SUM(bytes),0) FROM transfers WHERE lease_id=? AND direction=?",
                (lease_id, direction),
            ).fetchone()[0]
            if used + size > limit:
                raise ToolError("Transfer exceeds quoted byte allowance; request a larger quote")
            db.execute("INSERT INTO transfers VALUES(?,?,?)", (lease_id, direction, size))
            self.audit(db, "artifact_bytes_reserved", lease_id)

    def claim_command(self, lease_id: str) -> None:
        with self.transaction() as db:
            state = db.execute("SELECT state FROM leases WHERE lease_id=?", (lease_id,)).fetchone()
            if state is None or state[0] != "active":
                raise ToolError("Command requires an active lease")
            claimed = db.execute("INSERT OR IGNORE INTO running_commands VALUES(?)", (lease_id,))
            if claimed.rowcount != 1:
                raise ToolError("A command is already running on this lease")
            self.audit(db, "command_started", lease_id)

    def release_command(self, lease_id: str) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM running_commands WHERE lease_id=?", (lease_id,))
            self.audit(db, "command_finished", lease_id)

    def transfer_remaining(self, lease_id: str, direction: str, limit: int) -> int:
        with closing(self._connect()) as db:
            count = db.execute(
                "SELECT COALESCE(SUM(bytes),0) FROM transfers WHERE lease_id=? AND direction=?",
                (lease_id, direction),
            ).fetchone()[0]
        return max(0, limit - int(count))
