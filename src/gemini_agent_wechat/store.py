from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

SEEN_IDS_CAP = 2000
QUOTE_CACHE_TTL = 30 * 86400
QUOTE_CACHE_CAP = 10000
SEND_LEDGER_TTL = 86400
SEND_AUDIT_CAP = 2000
DELIVERY_PENDING_CAP = 300
DELIVERY_ECHO_TIMEOUT = 120
UNKNOWN_SENDERS_CAP = 200


class DriverBusyError(Exception):
    pass


class LedgerCorruptError(Exception):
    pass


class DriverLock:
    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fp: Optional[Any] = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fp = open(self.lock_path, "a+b")
        try:
            if os.name == "posix":
                import fcntl

                try:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    fp.close()
                    raise DriverBusyError(f"Another driver holds {self.lock_path}") from None
            elif os.name == "nt":
                import msvcrt

                fp.seek(0, os.SEEK_END)
                if fp.tell() == 0:
                    fp.write(b"0")
                    fp.flush()
                fp.seek(0)
                try:
                    msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    fp.close()
                    raise DriverBusyError(f"Another driver holds {self.lock_path}") from None
            self._fp = fp
        except Exception:
            if self._fp is None and not fp.closed:
                fp.close()
            raise

    def release(self) -> None:
        if self._fp is None:
            return
        fp = self._fp
        self._fp = None
        try:
            if os.name == "posix":
                import fcntl

                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
            elif os.name == "nt":
                import msvcrt

                fp.seek(0)
                msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            fp.close()

    def __enter__(self) -> "DriverLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.release()


class BridgeStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.media_dir = data_dir / "media"
        self.db_path = data_dir / "bridge.db"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(self.data_dir, 0o700)
            os.chmod(self.media_dir, 0o700)

        self.conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        if os.name == "posix" and self.db_path.exists():
            os.chmod(self.db_path, 0o600)
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS owners (
                user_id TEXT PRIMARY KEY,
                is_primary INTEGER NOT NULL DEFAULT 0,
                added_at INTEGER NOT NULL,
                source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS unknown_senders (
                user_id TEXT PRIMARY KEY,
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL,
                count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS contacts (
                user_id TEXT PRIMARY KEY,
                context_token TEXT,
                updated_at INTEGER,
                typing_ticket TEXT,
                typing_ticket_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS seen_ids (
                message_id TEXT PRIMARY KEY,
                recorded_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inbox (
                message_id TEXT PRIMARY KEY,
                from_user_id TEXT NOT NULL,
                context_token TEXT,
                kind TEXT NOT NULL,
                text TEXT,
                file_name TEXT,
                media_path TEXT,
                media_error TEXT,
                quoted_text TEXT,
                quoted_kind TEXT,
                quoted_fragment TEXT,
                state TEXT NOT NULL DEFAULT 'pending',
                claim_id TEXT,
                claimed_at INTEGER,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS send_ledger (
                idem_key TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                direction TEXT NOT NULL,
                to_user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                message_id TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS send_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                direction TEXT NOT NULL,
                to_user_id TEXT,
                client_id TEXT,
                result TEXT NOT NULL,
                error TEXT,
                attempt INTEGER NOT NULL DEFAULT 1,
                elapsed_ms INTEGER
            );
            CREATE TABLE IF NOT EXISTS quote_cache (
                message_id TEXT PRIMARY KEY,
                svr_id TEXT,
                sender_role TEXT NOT NULL,
                kind TEXT NOT NULL,
                text TEXT,
                media_path TEXT,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_quote_svr ON quote_cache(svr_id);
            CREATE TABLE IF NOT EXISTS delivery_pending (
                message_id TEXT PRIMARY KEY,
                to_user_id TEXT NOT NULL,
                client_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                sent_at INTEGER NOT NULL
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "BridgeStore":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    # --- KV ---

    def get_kv(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
        return str(row["v"]) if row is not None else default

    def set_kv(self, **values: str) -> None:
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)",
                [(k, str(v)) for k, v in values.items()],
            )

    def delete_kv(self, *keys: str) -> None:
        with self.conn:
            self.conn.executemany("DELETE FROM kv WHERE k = ?", [(k,) for k in keys])

    # --- Owners & Unknown Senders ---

    def list_owners(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT user_id, is_primary, added_at, source FROM owners ORDER BY is_primary DESC, added_at ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def owner_ids(self) -> Set[str]:
        rows = self.conn.execute("SELECT user_id FROM owners").fetchall()
        return {str(r["user_id"]) for r in rows}

    def primary_owner_id(self) -> Optional[str]:
        row = self.conn.execute(
            "SELECT user_id FROM owners ORDER BY is_primary DESC, added_at ASC LIMIT 1"
        ).fetchone()
        return str(row["user_id"]) if row is not None else None

    def add_owner(self, user_id: str, is_primary: bool = False, source: str = "manual") -> None:
        now = int(time.time())
        with self.conn:
            if is_primary:
                self.conn.execute("UPDATE owners SET is_primary = 0")
            self.conn.execute(
                """
                INSERT INTO owners (user_id, is_primary, added_at, source)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    is_primary = MAX(owners.is_primary, excluded.is_primary)
                """,
                (user_id, 1 if is_primary else 0, now, source),
            )
            self.conn.execute("DELETE FROM unknown_senders WHERE user_id = ?", (user_id,))

    def note_unknown_sender(self, user_id: str) -> None:
        now = int(time.time())
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO unknown_senders (user_id, first_seen, last_seen, count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(user_id) DO UPDATE SET
                    last_seen = excluded.last_seen,
                    count = unknown_senders.count + 1
                """,
                (user_id, now, now),
            )
            self.conn.execute(
                """
                DELETE FROM unknown_senders WHERE user_id NOT IN (
                    SELECT user_id FROM unknown_senders ORDER BY last_seen DESC LIMIT ?
                )
                """,
                (UNKNOWN_SENDERS_CAP,),
            )

    def list_unknown_senders(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT user_id, first_seen, last_seen, count FROM unknown_senders ORDER BY last_seen DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Contacts & Typing Ticket ---

    def upsert_contact_context(self, user_id: str, context_token: str) -> None:
        now = int(time.time())
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO contacts (user_id, context_token, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    context_token = excluded.context_token,
                    updated_at = excluded.updated_at
                """,
                (user_id, context_token, now),
            )

    def get_contact(self, user_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT user_id, context_token, updated_at, typing_ticket, typing_ticket_at FROM contacts WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def save_typing_ticket(self, user_id: str, ticket: str) -> None:
        now = int(time.time())
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO contacts (user_id, typing_ticket, typing_ticket_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    typing_ticket = excluded.typing_ticket,
                    typing_ticket_at = excluded.typing_ticket_at
                """,
                (user_id, ticket, now),
            )

    # --- Seen IDs & Two-Phase Commit ---

    def filter_unseen(self, raw_msgs: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
        rows = self.conn.execute("SELECT message_id FROM seen_ids").fetchall()
        seen = {str(r["message_id"]) for r in rows}
        kept: List[Dict[str, Any]] = []
        new_ids: List[str] = []
        for msg in raw_msgs:
            mid = msg.get("message_id")
            if mid is not None:
                mid_s = str(mid)
                if mid_s in seen:
                    continue
                seen.add(mid_s)
                new_ids.append(mid_s)
            kept.append(msg)
        return kept, new_ids

    def commit_poll(
        self,
        ids: Iterable[str],
        cursor: Optional[str] = None,
        sync_buf: Optional[str] = None,
        inbox_entries: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        now = int(time.time())
        id_list = [str(i) for i in ids if i is not None]
        with self.conn:
            if inbox_entries:
                for entry in inbox_entries:
                    self.conn.execute(
                        """
                        INSERT OR IGNORE INTO inbox (
                            message_id, from_user_id, context_token, kind, text,
                            file_name, media_path, media_error, quoted_text,
                            quoted_kind, quoted_fragment, state, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                        """,
                        (
                            str(entry["message_id"]),
                            str(entry["from_user_id"]),
                            entry.get("context_token"),
                            str(entry.get("kind", "text")),
                            entry.get("text"),
                            entry.get("file_name"),
                            entry.get("media_path"),
                            entry.get("media_error"),
                            entry.get("quoted_text"),
                            entry.get("quoted_kind"),
                            json.dumps(entry["quoted_fragment"], ensure_ascii=False)
                            if entry.get("quoted_fragment")
                            else None,
                            now,
                        ),
                    )
            if id_list:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO seen_ids (message_id, recorded_at) VALUES (?, ?)",
                    [(mid, now) for mid in id_list],
                )
                keep_n = max(SEEN_IDS_CAP, len(id_list))
                self.conn.execute(
                    """
                    DELETE FROM seen_ids WHERE message_id NOT IN (
                        SELECT message_id FROM seen_ids ORDER BY recorded_at DESC LIMIT ?
                    )
                    """,
                    (keep_n,),
                )
            if cursor:
                self.conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('cursor', ?)", (cursor,))
            if sync_buf:
                self.conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('sync_buf', ?)", (sync_buf,))

    # --- Inbox Claim / Merge / Complete ---

    def recycle_stale_claims(self, lease_secs: int = 600) -> int:
        cutoff = int(time.time()) - lease_secs
        with self.conn:
            cur = self.conn.execute(
                """
                UPDATE inbox
                SET state = 'pending', claim_id = NULL, claimed_at = NULL
                WHERE state = 'claimed' AND claimed_at IS NOT NULL AND claimed_at < ?
                """,
                (cutoff,),
            )
            return cur.rowcount

    def pending_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM inbox WHERE state = 'pending'").fetchone()
        return int(row["n"]) if row else 0

    def claimed_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM inbox WHERE state = 'claimed'").fetchone()
        return int(row["n"]) if row else 0

    def claim_pending_burst(self, lease_secs: int = 600) -> Optional[Dict[str, Any]]:
        self.recycle_stale_claims(lease_secs=lease_secs)
        now = int(time.time())
        claim_id = f"claim-{secrets.token_hex(8)}"
        with self.conn:
            rows = self.conn.execute(
                """
                SELECT * FROM inbox
                WHERE state = 'pending'
                ORDER BY created_at ASC, rowid ASC
                """
            ).fetchall()
            if not rows:
                return None
            mids = [str(r["message_id"]) for r in rows]
            placeholders = ",".join("?" for _ in mids)
            self.conn.execute(
                f"UPDATE inbox SET state = 'claimed', claim_id = ?, claimed_at = ? WHERE message_id IN ({placeholders})",
                [claim_id, now, *mids],
            )
        return self._format_claim_batch(claim_id, rows)

    def merge_pending_into_claim(self, claim_id: str) -> List[Dict[str, Any]]:
        # 发送前复查：把回复组织期间新到达的连发消息并入同一批次
        now = int(time.time())
        with self.conn:
            rows = self.conn.execute(
                "SELECT * FROM inbox WHERE state = 'pending' ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
            if not rows:
                return []
            mids = [str(r["message_id"]) for r in rows]
            placeholders = ",".join("?" for _ in mids)
            self.conn.execute(
                f"UPDATE inbox SET state = 'claimed', claim_id = ?, claimed_at = ? WHERE message_id IN ({placeholders})",
                [claim_id, now, *mids],
            )
        return [self._row_to_msg(r) for r in rows]

    def renew_claim(self, claim_id: str) -> int:
        now = int(time.time())
        with self.conn:
            cur = self.conn.execute(
                "UPDATE inbox SET claimed_at = ? WHERE state = 'claimed' AND claim_id = ?",
                (now, claim_id),
            )
            return cur.rowcount

    def finish_claim(self, claim_id: str) -> int:
        with self.conn:
            cur = self.conn.execute(
                """
                UPDATE inbox
                SET state = 'done', text = NULL, context_token = NULL
                WHERE state = 'claimed' AND claim_id = ?
                """,
                (claim_id,),
            )
            return cur.rowcount

    def _row_to_msg(self, row: sqlite3.Row) -> Dict[str, Any]:
        item: Dict[str, Any] = {
            "message_id": row["message_id"],
            "from_user_id": row["from_user_id"],
            "context_token": row["context_token"],
            "kind": row["kind"],
            "text": row["text"] or "",
        }
        if row["file_name"]:
            item["file_name"] = row["file_name"]
        if row["media_path"]:
            item["media_path"] = row["media_path"]
        if row["media_error"]:
            item["media_error"] = row["media_error"]
        if row["quoted_text"]:
            item["quoted_text"] = row["quoted_text"]
        if row["quoted_kind"]:
            item["quoted_kind"] = row["quoted_kind"]
        if row["quoted_fragment"]:
            try:
                item["quoted_fragment"] = json.loads(row["quoted_fragment"])
            except ValueError:
                pass
        return item

    def _format_claim_batch(self, claim_id: str, rows: List[sqlite3.Row]) -> Dict[str, Any]:
        msgs = [self._row_to_msg(r) for r in rows]
        latest_ctx = next((m["context_token"] for m in reversed(msgs) if m.get("context_token")), None)
        return {
            "claim_id": claim_id,
            "count": len(msgs),
            "from_user_id": msgs[0]["from_user_id"],
            "context_token": latest_ctx,
            "recommended_key": msgs[0]["message_id"],
            "messages": msgs,
        }

    # --- Send Idempotency Ledger & Audit ---

    def resolve_send_intent(
        self,
        idem_key: str,
        direction: str,
        to_user_id: str,
        default_client_id: str,
    ) -> Tuple[str, bool]:
        now = int(time.time())
        cutoff = now - SEND_LEDGER_TTL
        try:
            with self.conn:
                self.conn.execute("DELETE FROM send_ledger WHERE updated_at < ?", (cutoff,))
                row = self.conn.execute(
                    "SELECT client_id, status FROM send_ledger WHERE idem_key = ?",
                    (idem_key,),
                ).fetchone()
                if row is not None:
                    if row["status"] == "sent":
                        return str(row["client_id"]), True
                    return str(row["client_id"]), False
                self.conn.execute(
                    """
                    INSERT INTO send_ledger (
                        idem_key, client_id, direction, to_user_id, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'intent', ?, ?)
                    """,
                    (idem_key, default_client_id, direction, to_user_id, now, now),
                )
                return default_client_id, False
        except sqlite3.Error as exc:
            raise LedgerCorruptError(f"Send ledger unavailable: {exc}") from exc

    def mark_send_ledger_sent(self, idem_key: str, client_id: str, message_id: Optional[str]) -> None:
        now = int(time.time())
        try:
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE send_ledger
                    SET status = 'sent', message_id = ?, updated_at = ?
                    WHERE idem_key = ? AND client_id = ?
                    """,
                    (str(message_id) if message_id is not None else None, now, idem_key, client_id),
                )
        except sqlite3.Error as exc:
            raise LedgerCorruptError(f"Failed to confirm send ledger: {exc}") from exc

    def record_audit(
        self,
        direction: str,
        to_user_id: Optional[str],
        client_id: Optional[str],
        result: str,
        error: Optional[str] = None,
        attempt: int = 1,
        elapsed_ms: Optional[int] = None,
    ) -> None:
        now = int(time.time())
        try:
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO send_audit (ts, direction, to_user_id, client_id, result, error, attempt, elapsed_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (now, direction, to_user_id, client_id, result, error, attempt, elapsed_ms),
                )
                self.conn.execute(
                    "DELETE FROM send_audit WHERE id NOT IN (SELECT id FROM send_audit ORDER BY id DESC LIMIT ?)",
                    (SEND_AUDIT_CAP,),
                )
        except sqlite3.Error:
            pass

    # --- Quote Cache ---

    def upsert_quote(
        self,
        message_id: str,
        sender_role: str,
        kind: str,
        text: str,
        svr_id: Optional[str] = None,
        media_path: Optional[str] = None,
    ) -> None:
        now = int(time.time())
        cutoff = now - QUOTE_CACHE_TTL
        try:
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO quote_cache (message_id, svr_id, sender_role, kind, text, media_path, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(message_id) DO UPDATE SET
                        svr_id = COALESCE(excluded.svr_id, quote_cache.svr_id),
                        text = COALESCE(NULLIF(excluded.text, ''), quote_cache.text),
                        media_path = COALESCE(excluded.media_path, quote_cache.media_path)
                    """,
                    (str(message_id), svr_id, sender_role, kind, text, media_path, now),
                )
                self.conn.execute("DELETE FROM quote_cache WHERE created_at < ?", (cutoff,))
                self.conn.execute(
                    """
                    DELETE FROM quote_cache WHERE message_id NOT IN (
                        SELECT message_id FROM quote_cache ORDER BY created_at DESC LIMIT ?
                    )
                    """,
                    (QUOTE_CACHE_CAP,),
                )
        except sqlite3.Error:
            pass

    def lookup_quote(self, msg_id: Optional[str], svr_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if msg_id:
            row = self.conn.execute(
                "SELECT message_id, sender_role, kind, text, media_path FROM quote_cache WHERE message_id = ?",
                (str(msg_id),),
            ).fetchone()
            if row is not None:
                return dict(row)
        if svr_id:
            row = self.conn.execute(
                "SELECT message_id, sender_role, kind, text, media_path FROM quote_cache WHERE svr_id = ?",
                (str(svr_id),),
            ).fetchone()
            if row is not None:
                return dict(row)
        return None

    # --- Delivery Echo Tracking ---

    def record_delivery_pending(self, message_id: str, to_user_id: str, client_id: str, kind: str) -> None:
        now = int(time.time())
        try:
            with self.conn:
                self.conn.execute(
                    """
                    INSERT OR REPLACE INTO delivery_pending (message_id, to_user_id, client_id, kind, sent_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (str(message_id), to_user_id, client_id, kind, now),
                )
                self.conn.execute(
                    """
                    DELETE FROM delivery_pending WHERE message_id NOT IN (
                        SELECT message_id FROM delivery_pending ORDER BY sent_at DESC LIMIT ?
                    )
                    """,
                    (DELIVERY_PENDING_CAP,),
                )
        except sqlite3.Error:
            pass

    def reconcile_delivery_echoes(self, echo_ids: Set[str], now: Optional[int] = None) -> Tuple[List[str], List[str]]:
        ts = int(now if now is not None else time.time())
        rows = self.conn.execute("SELECT message_id, to_user_id, client_id, sent_at FROM delivery_pending").fetchall()
        confirmed: List[str] = []
        unconfirmed: List[str] = []
        for row in rows:
            mid = str(row["message_id"])
            if mid in echo_ids:
                confirmed.append(mid)
            elif ts - int(row["sent_at"]) > DELIVERY_ECHO_TIMEOUT:
                unconfirmed.append(mid)
                self.record_audit("delivery", row["to_user_id"], row["client_id"], "no_echo")
        drop = confirmed + unconfirmed
        if drop:
            placeholders = ",".join("?" for _ in drop)
            with self.conn:
                self.conn.execute(f"DELETE FROM delivery_pending WHERE message_id IN ({placeholders})", drop)
        return confirmed, unconfirmed

    # --- Stats Snapshot ---

    def stats_snapshot(self) -> Dict[str, Any]:
        today_midnight = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")))
        ok_sends = self.conn.execute(
            "SELECT COUNT(*) AS n FROM send_audit WHERE ts >= ? AND result = 'ok'", (today_midnight,)
        ).fetchone()["n"]
        fail_sends = self.conn.execute(
            "SELECT COUNT(*) AS n FROM send_audit WHERE ts >= ? AND result != 'ok'", (today_midnight,)
        ).fetchone()["n"]
        ledger_n = self.conn.execute("SELECT COUNT(*) AS n FROM send_ledger").fetchone()["n"]
        quote_n = self.conn.execute("SELECT COUNT(*) AS n FROM quote_cache").fetchone()["n"]
        seen_n = self.conn.execute("SELECT COUNT(*) AS n FROM seen_ids").fetchone()["n"]
        unknown_n = self.conn.execute("SELECT COUNT(*) AS n FROM unknown_senders").fetchone()["n"]
        return {
            "logged_in": bool(self.get_kv("bot_token")),
            "baseurl": self.get_kv("baseurl"),
            "owners": len(self.owner_ids()),
            "unknown_senders": int(unknown_n),
            "pending_inbox": self.pending_count(),
            "claimed_inbox": self.claimed_count(),
            "seen_ids": int(seen_n),
            "ledger_entries": int(ledger_n),
            "quote_cache_entries": int(quote_n),
            "sends_today_ok": int(ok_sends),
            "sends_today_failed": int(fail_sends),
            "last_poll_at": int(self.get_kv("last_poll_at", "0") or 0),
            "last_poll_error": self.get_kv("last_poll_error"),
        }
