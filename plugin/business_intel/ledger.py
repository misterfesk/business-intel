"""Fact ledger: durable SQLite state implementing technical plan v1 §7.

F-09 resolutions are binding here:
  1. Absences are a separate table; facts.value and facts.source_id are NOT NULL.
  2. corrections rows are the only supersession record; facts has no supersedes
     column and displacement is derived from corrections.
  3. outcomes.episode_id is nullable with a filed/unfiled state.
  4. Deletion is a designed operation leaving only a tombstones row (counts,
     no content).

The ledger is host-independent: it wraps any sqlite3 connection so unit tests
run without Hermes. In production the connection comes from
plugins.plugin_storage.plugin_db (see plugin.py).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime

from .constants import ABSENCE_STATES, DB_SCHEMA_VERSION, DEFAULT_BUDGET, KIND_LABELS
from .security import is_sensitive_field

RESOLUTION_STATES = ("resolved", "ambiguous", "unresolved")

_SCHEMA = [
    "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS user_offer (
        id INTEGER PRIMARY KEY AUTOINCREMENT, version INTEGER NOT NULL UNIQUE,
        text TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS episodes (
        id TEXT PRIMARY KEY, occasion TEXT, objective TEXT, stakes TEXT,
        counterpart_as_given TEXT NOT NULL, lens TEXT, user_offer_version INTEGER,
        budget TEXT NOT NULL, created_at TEXT NOT NULL, closed_at TEXT,
        FOREIGN KEY (user_offer_version) REFERENCES user_offer(version))""",
    """CREATE TABLE IF NOT EXISTS entities (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'organisation',
        canonical_label TEXT NOT NULL, jurisdiction TEXT, register_number TEXT,
        lei TEXT, wikidata_id TEXT, domain TEXT, ambiguity_group_id TEXT,
        provenance TEXT NOT NULL DEFAULT 'unknown',
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS persons (
        id TEXT PRIMARY KEY, canonical_label TEXT NOT NULL, entity_id TEXT,
        role TEXT, created_at TEXT NOT NULL,
        FOREIGN KEY (entity_id) REFERENCES entities(id))""",
    """CREATE TABLE IF NOT EXISTS episode_entities (
        episode_id TEXT NOT NULL, entity_id TEXT NOT NULL,
        resolution_state TEXT NOT NULL, evidence TEXT,
        PRIMARY KEY (episode_id, entity_id),
        FOREIGN KEY (episode_id) REFERENCES episodes(id),
        FOREIGN KEY (entity_id) REFERENCES entities(id))""",
    """CREATE TABLE IF NOT EXISTS resolution_candidates (
        id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, entity_id TEXT,
        label TEXT NOT NULL, domain TEXT, jurisdiction TEXT,
        register_number TEXT, lei TEXT, source TEXT, evidence TEXT,
        ambiguity_group_id TEXT, created_at TEXT NOT NULL,
        FOREIGN KEY (episode_id) REFERENCES episodes(id))""",
    """CREATE TABLE IF NOT EXISTS routing_log (
        id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, signals TEXT NOT NULL,
        routed_jurisdiction TEXT, adapter_id TEXT, result TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (episode_id) REFERENCES episodes(id))""",
    """CREATE TABLE IF NOT EXISTS sources (
        id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, url TEXT NOT NULL,
        publisher TEXT, origin TEXT, access_condition TEXT NOT NULL DEFAULT 'unknown',
        retrieved_at TEXT, content_hash TEXT, created_at TEXT NOT NULL,
        UNIQUE (episode_id, url),
        FOREIGN KEY (episode_id) REFERENCES episodes(id))""",
    """CREATE TABLE IF NOT EXISTS facts (
        id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, entity_id TEXT,
        person_id TEXT, field_key TEXT NOT NULL, value TEXT NOT NULL,
        display_value TEXT, kind TEXT NOT NULL, source_id TEXT NOT NULL,
        location TEXT, quote TEXT, event_date TEXT, publication_date TEXT,
        as_of_date TEXT, source_content_hash TEXT, source_retrieved_at TEXT, created_at TEXT NOT NULL,
        FOREIGN KEY (episode_id) REFERENCES episodes(id),
        FOREIGN KEY (source_id) REFERENCES sources(id))""",
    """CREATE TABLE IF NOT EXISTS absences (
        id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, entity_id TEXT,
        person_id TEXT, field_key TEXT NOT NULL, ring TEXT,
        absence_state TEXT NOT NULL, queries_used TEXT, searched_at TEXT NOT NULL,
        FOREIGN KEY (episode_id) REFERENCES episodes(id))""",
    """CREATE TABLE IF NOT EXISTS corrections (
        id TEXT PRIMARY KEY, fact_id TEXT NOT NULL, corrected_value TEXT NOT NULL,
        user_note TEXT, origin TEXT NOT NULL DEFAULT 'user', created_at TEXT NOT NULL,
        FOREIGN KEY (fact_id) REFERENCES facts(id))""",
    """CREATE TABLE IF NOT EXISTS outcomes (
        id TEXT PRIMARY KEY, episode_id TEXT, text TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'unfiled', created_at TEXT NOT NULL,
        FOREIGN KEY (episode_id) REFERENCES episodes(id))""",
    """CREATE TABLE IF NOT EXISTS briefs (
        id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, rendered_text TEXT,
        claim_map TEXT, partial INTEGER NOT NULL DEFAULT 0, partial_reason TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (episode_id) REFERENCES episodes(id))""",
    """CREATE TABLE IF NOT EXISTS budget_ledger (
        id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, job TEXT NOT NULL,
        amount INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
        FOREIGN KEY (episode_id) REFERENCES episodes(id))""",
    """CREATE TABLE IF NOT EXISTS rights_registry (
        domain TEXT PRIMARY KEY, fetch_allowed INTEGER, notes TEXT)""",
    """CREATE TABLE IF NOT EXISTS tombstones (
        id TEXT PRIMARY KEY, scope_kind TEXT NOT NULL, scope_id TEXT NOT NULL,
        deleted_at TEXT NOT NULL, row_counts TEXT NOT NULL)""",
]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _new_id() -> str:
    return uuid.uuid4().hex


def _row_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def _json_loads(value, default=None):
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class Ledger:
    """One ledger over one SQLite connection. Caller owns commit/close policy
    via close(); standalone writes commit for cross-process durability.
    Observation batches use a savepoint: they commit when outermost and
    preserve an existing caller transaction's ownership when nested."""

    def __init__(self, conn: sqlite3.Connection, *, owns_connection: bool = True):
        self._conn = conn
        self._owns = owns_connection
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        existing = None
        try:
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'db_schema_version'"
            ).fetchone()
            existing = int(row[0]) if row is not None else None
        except sqlite3.OperationalError:
            existing = None  # fresh database; schema_meta not created yet
        if existing is not None and existing > DB_SCHEMA_VERSION:
            raise ValueError(
                f"ledger schema version {existing} is newer than this code supports "
                f"({DB_SCHEMA_VERSION}); refusing to open rather than downgrade the marker"
            )
        for statement in _SCHEMA:
            conn.execute(statement)
        # Additive migration for databases created before a column existed.
        entity_columns = {row[1] for row in conn.execute("PRAGMA table_info(entities)").fetchall()}
        if "provenance" not in entity_columns:
            conn.execute(
                "ALTER TABLE entities ADD COLUMN provenance TEXT NOT NULL DEFAULT 'unknown'"
            )
        correction_columns = {row[1] for row in conn.execute("PRAGMA table_info(corrections)").fetchall()}
        if "origin" not in correction_columns:
            conn.execute(
                "ALTER TABLE corrections ADD COLUMN origin TEXT NOT NULL DEFAULT 'user'"
            )
        fact_columns = {row[1] for row in conn.execute("PRAGMA table_info(facts)").fetchall()}
        for name in ("source_content_hash", "source_retrieved_at"):
            if name not in fact_columns:
                # Legacy retrieval versions cannot be inferred from a mutable
                # source row. Leave their snapshots unknown, never backfill.
                conn.execute(f"ALTER TABLE facts ADD COLUMN {name} TEXT")
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('db_schema_version', ?)",
            (str(DB_SCHEMA_VERSION),),
        )
        conn.commit()

    @classmethod
    def open_path(cls, path) -> Ledger:
        return cls(sqlite3.connect(str(path)))

    @classmethod
    def open_memory(cls) -> Ledger:
        return cls(sqlite3.connect(":memory:"))

    def close(self) -> None:
        if self._owns:
            self._conn.close()

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- user offer (versioned, referenced not copied; plan §7) -------------

    def _insert_user_offer(self, text: str) -> int:
        # Single-statement version allocation: concurrent writers cannot pick
        # the same version (the UNIQUE constraint is the backstop).
        row = self._conn.execute(
            """INSERT INTO user_offer (version, text, created_at)
               SELECT COALESCE(MAX(version), 0) + 1, ?, ? FROM user_offer RETURNING version""",
            (text, _now()),
        ).fetchone()
        return int(row[0])

    def add_user_offer(self, text: str) -> int:
        version = self._insert_user_offer(text)
        self._conn.commit()
        return version

    def get_user_offer(self, version: int) -> dict | None:
        row = self._conn.execute("SELECT * FROM user_offer WHERE version = ?", (version,)).fetchone()
        return _row_dict(row)

    # -- episodes ------------------------------------------------------------

    def create_episode(
        self,
        *,
        counterpart_as_given: dict,
        occasion: str | None = None,
        objective: str | None = None,
        stakes: str | None = None,
        lens: dict | None = None,
        user_offer_version: int | None = None,
        user_offer_text: str | None = None,
        budget: dict | None = None,
    ) -> dict:
        episode_id = _new_id()
        # Offer row + episode row land in one commit: no orphaned offer text
        # if episode creation fails.
        if user_offer_text is not None:
            user_offer_version = self._insert_user_offer(user_offer_text)
        effective_budget = dict(DEFAULT_BUDGET)
        if budget:
            for key in DEFAULT_BUDGET:
                if key in budget:
                    # Caps are enforced at the ledger too, not only in tools.
                    effective_budget[key] = max(0, min(int(budget[key]), DEFAULT_BUDGET[key]))
        self._conn.execute(
            """INSERT INTO episodes
               (id, occasion, objective, stakes, counterpart_as_given, lens,
                user_offer_version, budget, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                episode_id,
                occasion,
                objective,
                stakes,
                json.dumps(counterpart_as_given),
                json.dumps(lens) if lens is not None else None,
                user_offer_version,
                json.dumps(effective_budget),
                _now(),
            ),
        )
        self._conn.commit()
        return self.get_episode(episode_id)

    def get_episode(self, episode_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        episode = _row_dict(row)
        if episode is None:
            return None
        episode["counterpart_as_given"] = _json_loads(episode["counterpart_as_given"], {})
        episode["lens"] = _json_loads(episode["lens"])
        episode["budget"] = _json_loads(episode["budget"], dict(DEFAULT_BUDGET))
        return episode

    # -- budget (P38: code-enforced, exhaustion is visible) ------------------

    def charge_budget(self, episode_id: str, job: str, amount: int = 1) -> None:
        self._conn.execute(
            "INSERT INTO budget_ledger (id, episode_id, job, amount, created_at) VALUES (?, ?, ?, ?, ?)",
            (_new_id(), episode_id, job, amount, _now()),
        )
        self._conn.commit()

    def budget_used(self, episode_id: str) -> dict:
        rows = self._conn.execute(
            "SELECT job, COALESCE(SUM(amount), 0) AS total FROM budget_ledger WHERE episode_id = ? GROUP BY job",
            (episode_id,),
        ).fetchall()
        return {row["job"]: row["total"] for row in rows}

    # -- entities / resolution ----------------------------------------------

    def add_entity(
        self,
        *,
        canonical_label: str,
        kind: str = "organisation",
        jurisdiction: str | None = None,
        register_number: str | None = None,
        lei: str | None = None,
        wikidata_id: str | None = None,
        domain: str | None = None,
        ambiguity_group_id: str | None = None,
        provenance: str = "unknown",
    ) -> dict:
        entity_id = _new_id()
        self._conn.execute(
            """INSERT INTO entities
               (id, kind, canonical_label, jurisdiction, register_number, lei,
                wikidata_id, domain, ambiguity_group_id, provenance, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                entity_id,
                kind,
                canonical_label,
                jurisdiction,
                register_number,
                lei,
                wikidata_id,
                domain,
                ambiguity_group_id,
                provenance,
                _now(),
            ),
        )
        self._conn.commit()
        return self.get_entity(entity_id)

    def get_entity(self, entity_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return _row_dict(row)

    def find_entities_by_domain(self, domain: str) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM entities WHERE domain = ?", (domain,)).fetchall()
        return [_row_dict(r) for r in rows]

    def find_entities_by_register_number(self, register_number: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM entities WHERE register_number = ?", (register_number,)
        ).fetchall()
        return [_row_dict(r) for r in rows]

    def find_entities_by_lei(self, lei: str) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM entities WHERE lei = ?", (lei,)).fetchall()
        return [_row_dict(r) for r in rows]

    def find_entities_by_label(self, label: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM entities WHERE canonical_label = ? COLLATE NOCASE", (label,)
        ).fetchall()
        return [_row_dict(r) for r in rows]

    def link_episode_entity(
        self, episode_id: str, entity_id: str, resolution_state: str, evidence: dict | None = None
    ) -> None:
        if resolution_state not in RESOLUTION_STATES:
            raise ValueError(f"invalid resolution_state {resolution_state!r}")
        self._conn.execute(
            """INSERT OR REPLACE INTO episode_entities (episode_id, entity_id, resolution_state, evidence)
               VALUES (?, ?, ?, ?)""",
            (episode_id, entity_id, resolution_state, json.dumps(evidence) if evidence else None),
        )
        self._conn.commit()

    def remove_episode_entity_links_except(self, episode_id: str, entity_id: str) -> None:
        """Drop stale candidate links once one entity is resolved (re-resolution
        must not leave earlier ambiguous links behind)."""
        self._conn.execute(
            "DELETE FROM episode_entities WHERE episode_id = ? AND entity_id != ?",
            (episode_id, entity_id),
        )
        self._conn.commit()

    def episode_entities(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            """SELECT e.*, ee.resolution_state AS resolution_state, ee.evidence AS link_evidence
               FROM episode_entities ee JOIN entities e ON e.id = ee.entity_id
               WHERE ee.episode_id = ?""",
            (episode_id,),
        ).fetchall()
        result = []
        for row in rows:
            item = _row_dict(row)
            item["link_evidence"] = _json_loads(item.pop("link_evidence"))
            result.append(item)
        return result

    def resolved_entity(self, episode_id: str) -> dict | None:
        for entity in self.episode_entities(episode_id):
            if entity["resolution_state"] == "resolved":
                return entity
        return None

    def add_candidate(self, *, episode_id: str, label: str, ambiguity_group_id: str, **fields) -> dict:
        candidate_id = _new_id()
        self._conn.execute(
            """INSERT INTO resolution_candidates
               (id, episode_id, entity_id, label, domain, jurisdiction, register_number,
                lei, source, evidence, ambiguity_group_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                candidate_id,
                episode_id,
                fields.get("entity_id"),
                label,
                fields.get("domain"),
                fields.get("jurisdiction"),
                fields.get("register_number"),
                fields.get("lei"),
                fields.get("source"),
                json.dumps(fields["evidence"]) if fields.get("evidence") is not None else None,
                ambiguity_group_id,
                _now(),
            ),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM resolution_candidates WHERE id = ?", (candidate_id,)
        ).fetchone()
        candidate = _row_dict(row)
        candidate["evidence"] = _json_loads(candidate["evidence"])
        return candidate

    def get_candidate(self, candidate_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM resolution_candidates WHERE id = ?", (candidate_id,)
        ).fetchone()
        candidate = _row_dict(row)
        if candidate is None:
            return None
        candidate["evidence"] = _json_loads(candidate["evidence"])
        return candidate

    def episode_candidates(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM resolution_candidates WHERE episode_id = ? ORDER BY created_at", (episode_id,)
        ).fetchall()
        result = []
        for row in rows:
            candidate = _row_dict(row)
            candidate["evidence"] = _json_loads(candidate["evidence"])
            result.append(candidate)
        return result

    def add_routing_log(
        self, *, episode_id: str, signals: list, routed_jurisdiction: str | None,
        adapter_id: str | None, result: str,
    ) -> dict:
        log_id = _new_id()
        self._conn.execute(
            """INSERT INTO routing_log (id, episode_id, signals, routed_jurisdiction, adapter_id, result, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (log_id, episode_id, json.dumps(signals), routed_jurisdiction, adapter_id, result, _now()),
        )
        self._conn.commit()
        return self.routing_log(episode_id)[-1]

    def routing_log(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM routing_log WHERE episode_id = ? ORDER BY created_at, rowid", (episode_id,)
        ).fetchall()
        result = []
        for row in rows:
            item = _row_dict(row)
            item["signals"] = _json_loads(item["signals"], [])
            result.append(item)
        return result

    # -- sources / facts / absences ------------------------------------------

    def add_source(
        self, *, episode_id: str, url: str, publisher: str | None = None,
        origin: str | None = None, access_condition: str = "unknown",
    ) -> dict:
        source_id = _new_id()
        self._conn.execute(
            """INSERT INTO sources (id, episode_id, url, publisher, origin, access_condition, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (episode_id, url) DO NOTHING""",
            (source_id, episode_id, url, publisher, origin, access_condition, _now()),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM sources WHERE episode_id = ? AND url = ?", (episode_id, url)
        ).fetchone()
        return _row_dict(row)

    def get_source(self, source_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        return _row_dict(row)

    def episode_sources(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM sources WHERE episode_id = ? ORDER BY created_at", (episode_id,)
        ).fetchall()
        return [_row_dict(r) for r in rows]

    def update_source_fetch(
        self, source_id: str, *, access_condition: str, retrieved_at: str | None = None,
        content_hash: str | None = None, publisher: str | None = None,
    ) -> None:
        """Update latest access status, retaining last successful retrieval
        metadata when an attempt supplies no replacement. None never clears
        established successful evidence metadata."""
        self._conn.execute(
            """UPDATE sources SET access_condition = ?,
               retrieved_at = COALESCE(?, retrieved_at), content_hash = COALESCE(?, content_hash),
               publisher = COALESCE(?, publisher) WHERE id = ?""",
            (access_condition, retrieved_at, content_hash, publisher, source_id),
        )
        self._conn.commit()

    def _insert_fact(
        self, *, episode_id: str, field_key: str, value: str, kind: str, source_id: str,
        entity_id: str | None = None, person_id: str | None = None,
        display_value: str | None = None, location: str | None = None,
        quote: str | None = None, event_date: str | None = None,
        publication_date: str | None = None, as_of_date: str | None = None,
        source_content_hash: str | None = None, source_retrieved_at: str | None = None,
    ) -> dict:
        """Validate and insert one fact without committing its caller's batch."""
        if kind not in KIND_LABELS:
            raise ValueError(f"invalid kind {kind!r}; expected one of {KIND_LABELS}")
        if not field_key or not str(field_key).strip():
            raise ValueError("field_key must not be empty")
        if is_sensitive_field(field_key):
            raise ValueError(f"field_key {field_key!r} imputes a sensitive trait and is refused (P19)")
        if value is None or not str(value).strip():
            raise ValueError("fact value must not be empty (absences are separate rows, F-09.1)")
        fact_id = _new_id()
        self._conn.execute(
            """INSERT INTO facts
               (id, episode_id, entity_id, person_id, field_key, value, display_value,
                kind, source_id, location, quote, event_date, publication_date, as_of_date,
                source_content_hash, source_retrieved_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                fact_id, episode_id, entity_id, person_id, field_key, value, display_value,
                kind, source_id, location, quote, event_date, publication_date, as_of_date,
                source_content_hash, source_retrieved_at, _now(),
            ),
        )
        row = self._conn.execute("SELECT * FROM facts WHERE id = ?", (fact_id,)).fetchone()
        return _row_dict(row)

    def add_fact(self, **fields) -> dict:
        """Insert and commit a standalone fact; observations use the atomic batch below."""
        fact = self._insert_fact(**fields)
        self._conn.commit()
        return fact

    @staticmethod
    def _observation_key(fact: dict, *, include_hash: bool = True) -> tuple:
        fields = (
            "source_id", "entity_id", "person_id", "field_key", "value", "quote", "kind",
            "event_date", "publication_date", "as_of_date",
        )
        if include_hash:
            fields += ("source_content_hash",)
        return tuple(fact.get(key) for key in fields)

    def record_source_observations(
        self, *, episode_id: str, source_id: str, items: list[dict],
        source_content_hash: str, source_retrieved_at: str,
        entity_id: str | None = None, person_id: str | None = None,
    ) -> tuple[list[dict], int]:
        """Atomically retain supported observations without inferring retraction.

        Exact active evidence is idempotent within a content version. User
        corrections suppress only the original evidence (irrespective of an
        unrelated page edit); pipeline-displaced history cannot prevent a new
        observation. No generic field change establishes scalar replacement.
        Successful fetch metadata and attempted-call charges belong outside
        this transaction and survive a batch rollback.
        """
        if not source_content_hash or not source_retrieved_at:
            raise ValueError("observations require actual successful retrieval metadata")
        source = self.get_source(source_id)
        if source is None or source["episode_id"] != episode_id:
            raise ValueError("source does not belong to this episode")
        savepoint = f"observations_{_new_id()}"
        self._conn.execute(f"SAVEPOINT {savepoint}")
        try:
            previous = self.episode_facts(episode_id)
            corrections = self.episode_corrections(episode_id)
            displaced = {row["fact_id"] for row in corrections}
            user_corrected = {row["fact_id"] for row in corrections if row["origin"] == "user"}
            active_keys = {
                self._observation_key(fact) for fact in previous if fact["id"] not in displaced
            }
            corrected_keys = {
                self._observation_key(fact, include_hash=False)
                for fact in previous if fact["id"] in user_corrected
            }
            facts = []
            duplicates_skipped = 0
            for item in items:
                fields = {
                    "episode_id": episode_id, "source_id": source_id,
                    "entity_id": entity_id, "person_id": person_id,
                    "field_key": item["field_key"], "value": item["value"], "kind": item["kind"],
                    "quote": item.get("quote"), "event_date": item.get("event_date"),
                    "publication_date": item.get("publication_date"), "as_of_date": item.get("as_of_date"),
                    "location": "verbatim quote in fetched source text",
                    "source_content_hash": source_content_hash, "source_retrieved_at": source_retrieved_at,
                }
                key = self._observation_key(fields)
                if key in active_keys or self._observation_key(fields, include_hash=False) in corrected_keys:
                    duplicates_skipped += 1
                    continue
                fact = self._insert_fact(**fields)
                facts.append(fact)
                active_keys.add(key)
            self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            return facts, duplicates_skipped
        except Exception:
            self._conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise

    def episode_facts(self, episode_id: str, *, include_displaced: bool = True) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM facts WHERE episode_id = ? ORDER BY created_at, rowid", (episode_id,)
        ).fetchall()
        facts = [_row_dict(r) for r in rows]
        if not include_displaced:
            displaced = self.displaced_fact_ids()
            facts = [f for f in facts if f["id"] not in displaced]
        return facts

    def add_absence(
        self, *, episode_id: str, field_key: str, absence_state: str,
        entity_id: str | None = None, person_id: str | None = None,
        ring: str | None = None, queries_used: list | None = None,
    ) -> dict:
        if absence_state not in ABSENCE_STATES:
            raise ValueError(f"invalid absence_state {absence_state!r}; expected one of {ABSENCE_STATES}")
        absence_id = _new_id()
        self._conn.execute(
            """INSERT INTO absences
               (id, episode_id, entity_id, person_id, field_key, ring, absence_state, queries_used, searched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                absence_id, episode_id, entity_id, person_id, field_key, ring,
                absence_state, json.dumps(queries_used) if queries_used is not None else None, _now(),
            ),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM absences WHERE id = ?", (absence_id,)).fetchone()
        absence = _row_dict(row)
        absence["queries_used"] = _json_loads(absence["queries_used"])
        return absence

    def episode_absences(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM absences WHERE episode_id = ? ORDER BY searched_at, rowid", (episode_id,)
        ).fetchall()
        result = []
        for row in rows:
            absence = _row_dict(row)
            absence["queries_used"] = _json_loads(absence["queries_used"])
            result.append(absence)
        return result

    # -- corrections / outcomes (only supersession record; F-09.2/.3) -------

    def add_correction(
        self, *, fact_id: str, corrected_value: str, user_note: str | None = None, origin: str = "user"
    ) -> dict:
        if origin not in ("user", "pipeline"):
            raise ValueError(f"invalid correction origin {origin!r}")
        correction_id = _new_id()
        self._conn.execute(
            """INSERT INTO corrections (id, fact_id, corrected_value, user_note, origin, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (correction_id, fact_id, corrected_value, user_note, origin, _now()),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM corrections WHERE id = ?", (correction_id,)).fetchone()
        return _row_dict(row)

    def displaced_fact_ids(self) -> set[str]:
        rows = self._conn.execute("SELECT DISTINCT fact_id FROM corrections").fetchall()
        return {row["fact_id"] for row in rows}

    def get_fact(self, fact_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM facts WHERE id = ?", (fact_id,)).fetchone()
        return _row_dict(row)

    def fact_corrections(self, fact_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM corrections WHERE fact_id = ? ORDER BY created_at, rowid", (fact_id,)
        ).fetchall()
        return [_row_dict(r) for r in rows]

    def episode_corrections(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            """SELECT c.* FROM corrections c JOIN facts f ON f.id = c.fact_id
               WHERE f.episode_id = ? ORDER BY c.created_at, c.rowid""",
            (episode_id,),
        ).fetchall()
        return [_row_dict(r) for r in rows]

    def episode_outcomes(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM outcomes WHERE episode_id = ? ORDER BY created_at, rowid", (episode_id,)
        ).fetchall()
        return [_row_dict(r) for r in rows]

    def get_outcome(self, outcome_id: str) -> dict | None:
        row = self._conn.execute("SELECT * FROM outcomes WHERE id = ?", (outcome_id,)).fetchone()
        return _row_dict(row)

    def unfiled_outcomes(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM outcomes WHERE state = 'unfiled' ORDER BY created_at, rowid"
        ).fetchall()
        return [_row_dict(r) for r in rows]

    def file_outcome(self, outcome_id: str, episode_id: str) -> dict | None:
        """File a held outcome against an episode (F-09.3: a state update on
        that row, not a new row). Returns None if either id is unknown."""
        if self.get_episode(episode_id) is None:
            return None
        cur = self._conn.execute(
            "UPDATE outcomes SET episode_id = ?, state = 'filed' WHERE id = ? AND state = 'unfiled'",
            (episode_id, outcome_id),
        )
        self._conn.commit()
        if cur.rowcount == 0:
            return None
        row = self._conn.execute("SELECT * FROM outcomes WHERE id = ?", (outcome_id,)).fetchone()
        return _row_dict(row)

    def add_outcome(self, *, text: str, episode_id: str | None = None) -> dict:
        outcome_id = _new_id()
        state = "filed" if episode_id else "unfiled"
        self._conn.execute(
            "INSERT INTO outcomes (id, episode_id, text, state, created_at) VALUES (?, ?, ?, ?, ?)",
            (outcome_id, episode_id, text, state, _now()),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM outcomes WHERE id = ?", (outcome_id,)).fetchone()
        return _row_dict(row)

    def add_person(
        self, *, canonical_label: str, entity_id: str | None = None, role: str | None = None
    ) -> dict:
        person_id = _new_id()
        self._conn.execute(
            "INSERT INTO persons (id, canonical_label, entity_id, role, created_at) VALUES (?, ?, ?, ?, ?)",
            (person_id, canonical_label, entity_id, role, _now()),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM persons WHERE id = ?", (person_id,)).fetchone()
        return _row_dict(row)

    def add_brief(
        self, *, episode_id: str, rendered_text: str | None, claim_map: dict | None = None,
        partial: bool = False, partial_reason: str | None = None,
    ) -> dict:
        brief_id = _new_id()
        self._conn.execute(
            """INSERT INTO briefs (id, episode_id, rendered_text, claim_map, partial, partial_reason, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                brief_id, episode_id, rendered_text,
                json.dumps(claim_map) if claim_map is not None else None,
                int(partial), partial_reason, _now(),
            ),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM briefs WHERE id = ?", (brief_id,)).fetchone()
        brief = _row_dict(row)
        brief["claim_map"] = _json_loads(brief["claim_map"])
        return brief

    def episode_briefs(self, episode_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM briefs WHERE episode_id = ? ORDER BY created_at, rowid", (episode_id,)
        ).fetchall()
        result = []
        for row in rows:
            brief = _row_dict(row)
            brief["claim_map"] = _json_loads(brief["claim_map"])
            result.append(brief)
        return result

    # -- rights registry -------------------------------------------------------

    def rights_for_domain(self, domain: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM rights_registry WHERE domain = ?", (domain,)
        ).fetchone()
        return _row_dict(row)

    def set_rights(self, domain: str, *, fetch_allowed: bool | None, notes: str | None = None) -> None:
        self._conn.execute(
            """INSERT INTO rights_registry (domain, fetch_allowed, notes) VALUES (?, ?, ?)
               ON CONFLICT (domain) DO UPDATE SET fetch_allowed = excluded.fetch_allowed,
               notes = excluded.notes""",
            (domain, None if fetch_allowed is None else int(fetch_allowed), notes),
        )
        self._conn.commit()

    # -- deletion with tombstone (F-09.4; code operations, not model tools) --

    def _count(self, sql: str, params: tuple = ()) -> int:
        return self._conn.execute(sql, params).fetchone()[0]

    def delete_episode(self, episode_id: str) -> dict:
        if self.get_episode(episode_id) is None:
            return {"deleted": False, "reason": "episode not found"}
        linked_entity_ids = [
            row[0]
            for row in self._conn.execute(
                "SELECT entity_id FROM episode_entities WHERE episode_id = ?", (episode_id,)
            ).fetchall()
        ]
        counts = {
            "briefs": self._count("SELECT COUNT(*) FROM briefs WHERE episode_id = ?", (episode_id,)),
            "corrections": self._count(
                "SELECT COUNT(*) FROM corrections WHERE fact_id IN (SELECT id FROM facts WHERE episode_id = ?)",
                (episode_id,),
            ),
            "facts": self._count("SELECT COUNT(*) FROM facts WHERE episode_id = ?", (episode_id,)),
            "absences": self._count("SELECT COUNT(*) FROM absences WHERE episode_id = ?", (episode_id,)),
            "outcomes": self._count("SELECT COUNT(*) FROM outcomes WHERE episode_id = ?", (episode_id,)),
            "budget_ledger": self._count(
                "SELECT COUNT(*) FROM budget_ledger WHERE episode_id = ?", (episode_id,)
            ),
            "sources": self._count("SELECT COUNT(*) FROM sources WHERE episode_id = ?", (episode_id,)),
            "resolution_candidates": self._count(
                "SELECT COUNT(*) FROM resolution_candidates WHERE episode_id = ?", (episode_id,)
            ),
            "routing_log": self._count("SELECT COUNT(*) FROM routing_log WHERE episode_id = ?", (episode_id,)),
            "episode_entities": self._count(
                "SELECT COUNT(*) FROM episode_entities WHERE episode_id = ?", (episode_id,)
            ),
            "episodes": 1,
        }
        cur = self._conn.cursor()
        cur.execute(
            "DELETE FROM corrections WHERE fact_id IN (SELECT id FROM facts WHERE episode_id = ?)",
            (episode_id,),
        )
        for table in (
            "briefs", "facts", "absences", "outcomes", "budget_ledger", "sources",
            "resolution_candidates", "routing_log", "episode_entities",
        ):
            cur.execute(f"DELETE FROM {table} WHERE episode_id = ?", (episode_id,))
        cur.execute("DELETE FROM episodes WHERE id = ?", (episode_id,))
        # An entity linked only to this episode would otherwise survive as an
        # orphan carrying counterpart-identifying content; entities shared
        # with other episodes are kept.
        entities_deleted = 0
        for entity_id in linked_entity_ids:
            remaining = self._count(
                "SELECT COUNT(*) FROM episode_entities WHERE entity_id = ?", (entity_id,)
            ) + self._count(
                "SELECT COUNT(*) FROM resolution_candidates WHERE entity_id = ?", (entity_id,)
            )
            if remaining == 0:
                cur.execute("DELETE FROM persons WHERE entity_id = ?", (entity_id,))
                cur.execute("DELETE FROM entities WHERE id = ?", (entity_id,))
                entities_deleted += 1
        counts["entities"] = entities_deleted
        self._conn.execute(
            "INSERT INTO tombstones (id, scope_kind, scope_id, deleted_at, row_counts) VALUES (?, ?, ?, ?, ?)",
            (_new_id(), "episode", episode_id, _now(), json.dumps(counts)),
        )
        self._conn.commit()
        return {"deleted": True, "row_counts": counts}

    def delete_entity(self, entity_id: str) -> dict:
        if self.get_entity(entity_id) is None:
            return {"deleted": False, "reason": "entity not found"}
        affected_episode_ids = {
            row[0]
            for row in self._conn.execute(
                "SELECT episode_id FROM episode_entities WHERE entity_id = ?", (entity_id,)
            ).fetchall()
        } | {
            row[0]
            for row in self._conn.execute(
                "SELECT DISTINCT episode_id FROM facts WHERE entity_id = ?", (entity_id,)
            ).fetchall()
        }
        counts = {
            "corrections": self._count(
                "SELECT COUNT(*) FROM corrections WHERE fact_id IN (SELECT id FROM facts WHERE entity_id = ?)",
                (entity_id,),
            ),
            "facts": self._count("SELECT COUNT(*) FROM facts WHERE entity_id = ?", (entity_id,)),
            "absences": self._count("SELECT COUNT(*) FROM absences WHERE entity_id = ?", (entity_id,)),
            "episode_entities": self._count(
                "SELECT COUNT(*) FROM episode_entities WHERE entity_id = ?", (entity_id,)
            ),
            "resolution_candidates": self._count(
                "SELECT COUNT(*) FROM resolution_candidates WHERE entity_id = ?", (entity_id,)
            ),
            "persons": self._count("SELECT COUNT(*) FROM persons WHERE entity_id = ?", (entity_id,)),
            "briefs": 0,
            "entities": 1,
        }
        cur = self._conn.cursor()
        cur.execute(
            "DELETE FROM corrections WHERE fact_id IN (SELECT id FROM facts WHERE entity_id = ?)",
            (entity_id,),
        )
        # F-09.4: rendered briefs for affected episodes are deleted/redacted,
        # never left carrying the entity's content behind a counts-only tombstone.
        for episode_id in affected_episode_ids:
            cur.execute("DELETE FROM briefs WHERE episode_id = ?", (episode_id,))
            counts["briefs"] += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        for table, column in (
            ("facts", "entity_id"), ("absences", "entity_id"),
            ("episode_entities", "entity_id"), ("resolution_candidates", "entity_id"),
            ("persons", "entity_id"),
        ):
            cur.execute(f"DELETE FROM {table} WHERE {column} = ?", (entity_id,))
        cur.execute("DELETE FROM entities WHERE id = ?", (entity_id,))
        self._conn.execute(
            "INSERT INTO tombstones (id, scope_kind, scope_id, deleted_at, row_counts) VALUES (?, ?, ?, ?, ?)",
            (_new_id(), "entity", entity_id, _now(), json.dumps(counts)),
        )
        self._conn.commit()
        return {"deleted": True, "row_counts": counts}

    def tombstones(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM tombstones ORDER BY deleted_at, rowid").fetchall()
        result = []
        for row in rows:
            item = _row_dict(row)
            item["row_counts"] = _json_loads(item["row_counts"], {})
            result.append(item)
        return result
