"""SQLite helper for Lotus runtime state."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from _paths import DB_PATH, LOTUS_ROOT, SCHEMA_DIR


def _schema_dir() -> Path:
    if SCHEMA_DIR.exists():
        return SCHEMA_DIR
    repo_schema = Path(__file__).resolve().parents[1] / "schema"
    return repo_schema


class DB:
    def __init__(self, path: Path = DB_PATH):
        self.path = path
        self._conn: sqlite3.Connection | None = None
        self._transaction_depth = 0

    def configure_path(self, path: Path) -> None:
        if self.path != path:
            self.close()
            self.path = path

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path))
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA foreign_keys = ON")
            # Parallel investigations run several writer processes against this DB
            # (see _investigation_pool). WAL allows concurrent readers + one writer;
            # busy_timeout makes a contending writer wait for the lock instead of
            # failing immediately with "database is locked".
            self._conn.execute("PRAGMA busy_timeout = 30000")
        return self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        if self._transaction_depth:
            self._transaction_depth += 1
            try:
                yield self.conn
            finally:
                self._transaction_depth -= 1
            return
        self._transaction_depth = 1
        try:
            with self.conn:
                yield self.conn
        finally:
            self._transaction_depth = 0

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def executemany(self, sql: str, params: list[tuple[Any, ...]]) -> sqlite3.Cursor:
        return self.conn.executemany(sql, params)

    def bootstrap(self, schema_dir: Path | None = None) -> None:
        root = schema_dir or _schema_dir()
        if not root.exists():
            raise FileNotFoundError(f"schema directory not found: {root}")
        for sql_file in sorted(root.glob("*.sql")):
            self.conn.executescript(sql_file.read_text(encoding="utf-8"))
        self._ensure_runtime_migrations()

    def _ensure_runtime_migrations(self) -> None:
        candidate_migrations = {
            "website_resolution_confidence": "ALTER TABLE broker_candidates ADD COLUMN website_resolution_confidence REAL",
            "website_resolution_evidence_json": "ALTER TABLE broker_candidates ADD COLUMN website_resolution_evidence_json TEXT",
            "website_resolved_at": "ALTER TABLE broker_candidates ADD COLUMN website_resolved_at TEXT",
            "enrichment_attempts": "ALTER TABLE broker_candidates ADD COLUMN enrichment_attempts INTEGER DEFAULT 0",
            "seed_classification": "ALTER TABLE broker_candidates ADD COLUMN seed_classification TEXT",
            "seed_normalized_firm_name": "ALTER TABLE broker_candidates ADD COLUMN seed_normalized_firm_name TEXT",
            "seed_confidence": "ALTER TABLE broker_candidates ADD COLUMN seed_confidence REAL",
            "seed_classification_reason": "ALTER TABLE broker_candidates ADD COLUMN seed_classification_reason TEXT",
            "seed_is_uk_based": "ALTER TABLE broker_candidates ADD COLUMN seed_is_uk_based INTEGER",
            "seed_classified_at": "ALTER TABLE broker_candidates ADD COLUMN seed_classified_at TEXT",
        }
        for column, sql in candidate_migrations.items():
            candidate_columns = {row["name"] for row in self.fetchall("PRAGMA table_info(broker_candidates)")}
            if column not in candidate_columns:
                self.conn.execute(sql)
        broker_migrations = {
            "contact_email_confidence": "ALTER TABLE brokers ADD COLUMN contact_email_confidence TEXT",
            "contact_email_evidence_json": "ALTER TABLE brokers ADD COLUMN contact_email_evidence_json TEXT",
            "contact_phone": "ALTER TABLE brokers ADD COLUMN contact_phone TEXT",
            "contact_phone_evidence_json": "ALTER TABLE brokers ADD COLUMN contact_phone_evidence_json TEXT",
            # Broker depth (build-plan 2026-05-30 §1): demonstrated client deals (citable "why you"
            # evidence + broker-fit ranking input) and a country hard-filter field.
            "completed_deals_json": "ALTER TABLE brokers ADD COLUMN completed_deals_json TEXT",
            "country": "ALTER TABLE brokers ADD COLUMN country TEXT",
        }
        broker_columns = {row["name"] for row in self.fetchall("PRAGMA table_info(brokers)")}
        for column, sql in broker_migrations.items():
            if column not in broker_columns:
                self.conn.execute(sql)
        # Deal-aware broker-fit re-rank (build-plan §1): the LLM rerank's score/reason on a match.
        cbm_cols = {row["name"] for row in self.fetchall("PRAGMA table_info(case_broker_matches)")}
        for column, sql in {
            "rerank_score": "ALTER TABLE case_broker_matches ADD COLUMN rerank_score REAL",
            "rerank_reason": "ALTER TABLE case_broker_matches ADD COLUMN rerank_reason TEXT",
        }.items():
            if cbm_cols and column not in cbm_cols:
                self.conn.execute(sql)
        # LLM call tracking: escalation visibility (every pro call is either intended
        # — thesis/divergence — or an escalation we should be able to root-cause).
        llm_log_cols = {row["name"] for row in self.fetchall("PRAGMA table_info(llm_call_log)")}
        for column, sql in {
            "attempt_no": "ALTER TABLE llm_call_log ADD COLUMN attempt_no INTEGER DEFAULT 1",
            "attempts_count": "ALTER TABLE llm_call_log ADD COLUMN attempts_count INTEGER DEFAULT 1",
            "attempt_models": "ALTER TABLE llm_call_log ADD COLUMN attempt_models TEXT",
            "call_kind": "ALTER TABLE llm_call_log ADD COLUMN call_kind TEXT",
            "escalation_reason": "ALTER TABLE llm_call_log ADD COLUMN escalation_reason TEXT",
        }.items():
            if llm_log_cols and column not in llm_log_cols:
                self.conn.execute(sql)
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_call_kind_created "
            "ON llm_call_log(call_kind, created_at)"
        )
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_brokers_website_canonical_unique "
            "ON brokers(website_canonical) WHERE website_canonical IS NOT NULL"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS case_thesis_drafts ("
            "  draft_id TEXT PRIMARY KEY,"
            "  case_id TEXT NOT NULL,"
            "  broker_id TEXT,"
            "  case_fingerprint TEXT NOT NULL,"
            "  decision TEXT NOT NULL,"
            "  draft_json TEXT NOT NULL,"
            "  created_at TEXT NOT NULL,"
            "  FOREIGN KEY (case_id) REFERENCES cases(case_id)"
            ")"
        )
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_thesis_drafts_fingerprint "
            "ON case_thesis_drafts(case_fingerprint)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_thesis_drafts_case "
            "ON case_thesis_drafts(case_id)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS case_broker_matches ("
            "  match_id TEXT PRIMARY KEY,"
            "  case_id TEXT NOT NULL,"
            "  broker_id TEXT NOT NULL,"
            "  case_fingerprint TEXT NOT NULL,"
            "  match_score REAL NOT NULL,"
            "  specialism_score REAL NOT NULL,"
            "  region_score REAL NOT NULL,"
            "  bio_score REAL NOT NULL,"
            "  match_rank INTEGER,"
            "  created_at TEXT NOT NULL,"
            "  FOREIGN KEY (case_id) REFERENCES cases(case_id),"
            "  FOREIGN KEY (broker_id) REFERENCES brokers(broker_id)"
            ")"
        )
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_case_broker_matches_pair "
            "ON case_broker_matches(case_id, broker_id, case_fingerprint)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_case_broker_matches_case "
            "ON case_broker_matches(case_id)"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS case_outbound_assignments ("
            "  assignment_id TEXT PRIMARY KEY,"
            "  case_id TEXT NOT NULL,"
            "  broker_id TEXT NOT NULL,"
            "  draft_id TEXT,"
            "  chain_position INTEGER NOT NULL DEFAULT 1,"
            "  state TEXT NOT NULL DEFAULT 'pending_review',"
            "  assigned_at TEXT NOT NULL,"
            "  expires_at TEXT NOT NULL,"
            "  sent_at TEXT,"
            "  response_at TEXT,"
            "  response_kind TEXT,"
            "  gmail_thread_id TEXT,"
            "  notes TEXT,"
            "  created_at TEXT NOT NULL,"
            "  FOREIGN KEY (case_id) REFERENCES cases(case_id),"
            "  FOREIGN KEY (broker_id) REFERENCES brokers(broker_id)"
            ")"
        )
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_assignments_active_case "
            "ON case_outbound_assignments(case_id) "
            "WHERE state IN ('pending_review', 'approved', 'sent')"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_assignments_state "
            "ON case_outbound_assignments(state)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_assignments_expires "
            "ON case_outbound_assignments(expires_at) "
            "WHERE state IN ('pending_review', 'approved', 'sent')"
        )
        # Multi-market seams: buyer_markets + buyer_role on thesis drafts
        draft_columns = {r["name"] for r in self.fetchall("PRAGMA table_info(case_thesis_drafts)")}
        if "buyer_markets_json" not in draft_columns:
            self.conn.execute(
                "ALTER TABLE case_thesis_drafts ADD COLUMN "
                "buyer_markets_json TEXT NOT NULL DEFAULT '[\"finance_broker\"]'"
            )
        if "buyer_role" not in draft_columns:
            self.conn.execute(
                "ALTER TABLE case_thesis_drafts ADD COLUMN "
                "buyer_role TEXT NOT NULL DEFAULT 'intermediary'"
            )
        if "conflict_domain" not in draft_columns:
            self.conn.execute(
                "ALTER TABLE case_thesis_drafts ADD COLUMN "
                "conflict_domain TEXT NOT NULL DEFAULT 'debt_growth_capital'"
            )

        # Multi-market seam: conflict_domain scopes cap=1 exclusivity
        assignment_columns = {r["name"] for r in self.fetchall("PRAGMA table_info(case_outbound_assignments)")}
        if "conflict_domain" not in assignment_columns:
            self.conn.execute(
                "ALTER TABLE case_outbound_assignments ADD COLUMN "
                "conflict_domain TEXT NOT NULL DEFAULT 'debt_growth_capital'"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_assignments_active_case_domain "
                "ON case_outbound_assignments(case_id, conflict_domain) "
                "WHERE state IN ('pending_review', 'approved', 'sent')"
            )
        if "recipient_strategy_json" not in assignment_columns:
            self.conn.execute(
                "ALTER TABLE case_outbound_assignments ADD COLUMN "
                "recipient_strategy_json TEXT"
            )
        # Reply→assignment link: the Gmail thread id stored at send, so an inbound reply
        # can be matched back to its assignment and routed through advance_chain.
        if "gmail_thread_id" not in assignment_columns:
            self.conn.execute(
                "ALTER TABLE case_outbound_assignments ADD COLUMN gmail_thread_id TEXT"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_assignments_thread "
                "ON case_outbound_assignments(gmail_thread_id)"
            )

        # Operational facts snapshot (domain-runners-v1)
        tables = {r["name"] for r in self.fetchall(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if "operational_facts_snapshot" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS operational_facts_snapshot ("
                "  snapshot_id            TEXT PRIMARY KEY,"
                "  domain                 TEXT NOT NULL,"
                "  wake_id                TEXT NOT NULL,"
                "  wake_reason            TEXT,"
                "  started_at             TEXT NOT NULL,"
                "  finished_at            TEXT NOT NULL,"
                "  outcome                TEXT NOT NULL,"
                "  error_text             TEXT,"
                "  work_units_eligible    INTEGER NOT NULL DEFAULT 0,"
                "  work_units_processed   INTEGER NOT NULL DEFAULT 0,"
                "  llm_calls              INTEGER NOT NULL DEFAULT 0,"
                "  errors_count           INTEGER NOT NULL DEFAULT 0,"
                "  escalations_emitted    INTEGER NOT NULL DEFAULT 0,"
                "  domain_facts_json      TEXT NOT NULL DEFAULT '{}',"
                "  cycle_report_path      TEXT"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_facts_domain_started "
                "ON operational_facts_snapshot(domain, started_at)"
            )

        # Bounce log (broker-contact-map-v1)
        if "bounce_log" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS bounce_log ("
                "  bounce_id     TEXT PRIMARY KEY,"
                "  assignment_id TEXT NOT NULL,"
                "  broker_id     TEXT,"
                "  contact_tier  TEXT,"
                "  bounced_at    TEXT NOT NULL,"
                "  bounce_type   TEXT,"
                "  raw_subject   TEXT"
                ")"
            )

        # Contact map columns on broker_contact_candidates
        bcc_cols = {r["name"] for r in self.fetchall("PRAGMA table_info(broker_contact_candidates)")}
        for col, defn in [
            ("tier",         "TEXT"),
            ("role_tag",     "TEXT"),
            ("seniority",    "TEXT"),
            ("source",       "TEXT"),
            ("source_url",   "TEXT"),
            ("send_eligible","INTEGER NOT NULL DEFAULT 0"),
            ("contact_notes","TEXT"),
        ]:
            if col not in bcc_cols:
                self.conn.execute(
                    f"ALTER TABLE broker_contact_candidates ADD COLUMN {col} {defn}"
                )

        # Contact map columns on brokers
        broker_cols = {r["name"] for r in self.fetchall("PRAGMA table_info(brokers)")}
        for col, defn in [
            ("primary_contact_id",      "TEXT"),
            ("fallback_contact_id",     "TEXT"),
            ("firm_size_band",          "TEXT"),
            ("firm_size_band_override", "TEXT"),
            ("band_confidence",         "TEXT"),
            ("active_officer_count",    "INTEGER"),
            ("contact_strategy_summary","TEXT"),
        ]:
            if col not in broker_cols:
                self.conn.execute(
                    f"ALTER TABLE brokers ADD COLUMN {col} {defn}"
                )

        # Performance domain tables (performance-supervisor-v1)
        if "performance_concerns" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS performance_concerns ("
                "  concern_id                TEXT PRIMARY KEY,"
                "  title                     TEXT NOT NULL,"
                "  domain                    TEXT NOT NULL,"
                "  state                     TEXT NOT NULL,"
                "  severity                  TEXT NOT NULL,"
                "  observed_change           TEXT NOT NULL,"
                "  evidence_window_start     TEXT NOT NULL,"
                "  evidence_window_end       TEXT NOT NULL,"
                "  suspected_causes_json     TEXT NOT NULL,"
                "  follow_up_condition       TEXT NOT NULL,"
                "  closure_condition         TEXT NOT NULL,"
                "  next_operational_question TEXT NOT NULL,"
                "  next_review_at            TEXT NOT NULL,"
                "  assignee_domain           TEXT,"
                "  action_log_json           TEXT NOT NULL DEFAULT '[]',"
                "  created_at                TEXT NOT NULL,"
                "  updated_at                TEXT NOT NULL,"
                "  closed_at                 TEXT,"
                "  closed_reason             TEXT,"
                "  closed_by                 TEXT"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_perf_concerns_state ON performance_concerns(state)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_perf_concerns_domain ON performance_concerns(domain)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_perf_concerns_review ON performance_concerns(next_review_at)"
            )

        if "performance_observations" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS performance_observations ("
                "  observation_id   TEXT PRIMARY KEY,"
                "  ts               TEXT NOT NULL,"
                "  domain           TEXT NOT NULL,"
                "  cycle_id         TEXT,"
                "  concern_id       TEXT,"
                "  observation_kind TEXT NOT NULL,"
                "  body             TEXT NOT NULL,"
                "  data_json        TEXT"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_perf_obs_concern ON performance_observations(concern_id)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_perf_obs_domain_ts ON performance_observations(domain, ts)"
            )

        if "performance_threads" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS performance_threads ("
                "  concern_id        TEXT PRIMARY KEY,"
                "  thread_state_json TEXT NOT NULL,"
                "  last_turn_at      TEXT NOT NULL,"
                "  turn_count        INTEGER NOT NULL DEFAULT 0"
                ")"
            )

        if "performance_tick_log" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS performance_tick_log ("
                "  tick_id               TEXT PRIMARY KEY,"
                "  wake_reason           TEXT NOT NULL,"
                "  started_at            TEXT NOT NULL,"
                "  finished_at           TEXT,"
                "  outcome               TEXT,"
                "  concerns_touched_json TEXT NOT NULL DEFAULT '[]',"
                "  observations_recorded INTEGER NOT NULL DEFAULT 0,"
                "  notes                 TEXT"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_perf_tick_started ON performance_tick_log(started_at)"
            )

        # Domain journal (domain-journal-v1)
        if "domain_journal" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS domain_journal ("
                "  entry_id                 TEXT PRIMARY KEY,"
                "  domain                   TEXT NOT NULL,"
                "  wake_id                  TEXT NOT NULL,"
                "  unit_id                  TEXT,"
                "  unit_kind                TEXT,"
                "  ts                       TEXT NOT NULL,"
                "  what_i_did               TEXT NOT NULL,"
                "  what_im_thinking         TEXT NOT NULL,"
                "  what_im_waiting_on       TEXT,"
                "  open_questions           TEXT,"
                "  linked_concern_id        TEXT,"
                "  linked_cycle_report_path TEXT,"
                "  links_json               TEXT,"
                "  sequence                 INTEGER NOT NULL DEFAULT 0"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_journal_domain_ts "
                "ON domain_journal(domain, ts DESC)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_journal_wake "
                "ON domain_journal(wake_id)"
            )
            self.conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_journal_cycle_summary "
                "ON domain_journal(wake_id) WHERE sequence = 0"
            )
            self.conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_journal_per_unit "
                "ON domain_journal(wake_id, unit_kind, unit_id) "
                "WHERE sequence > 0 AND unit_id IS NOT NULL"
            )

        # lesson-curation-v1: ALTER TABLE columns on existing tables
        lesson_packs_cols = {r["name"] for r in self.fetchall("PRAGMA table_info(lesson_packs)")}
        for col, defn in [
            ("risk_tier",      "TEXT NOT NULL DEFAULT 'bruce_gated'"),
            ("curator_notes",  "TEXT"),
        ]:
            if col not in lesson_packs_cols:
                self.conn.execute(f"ALTER TABLE lesson_packs ADD COLUMN {col} {defn}")

        lessons_cols = {r["name"] for r in self.fetchall("PRAGMA table_info(lessons)")}
        for col, defn in [
            ("source_kind",          "TEXT"),
            ("source_ref",           "TEXT"),
            ("target_pack_id",       "TEXT"),
            ("target_pack_version",  "INTEGER"),
            ("target_metric_key",    "TEXT"),
            ("target_cohort_dim",    "TEXT"),
            ("target_cohort_value",  "TEXT"),
            ("expected_direction",   "TEXT"),
            ("actual_outcome_json",  "TEXT"),
            ("due_at",               "TEXT"),
        ]:
            if col not in lessons_cols:
                self.conn.execute(f"ALTER TABLE lessons ADD COLUMN {col} {defn}")

        # lesson-curation-v1: new tables (checked against current table set)
        tables = {r["name"] for r in self.fetchall(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}

        if "pack_debriefs" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS pack_debriefs ("
                "  debrief_id              TEXT PRIMARY KEY,"
                "  pack_id                 TEXT NOT NULL,"
                "  pack_version            INTEGER NOT NULL,"
                "  variant_id              TEXT,"
                "  job_id                  TEXT NOT NULL,"
                "  call_id                 TEXT NOT NULL,"
                "  case_id                 TEXT,"
                "  broker_id               TEXT,"
                "  ts                      TEXT NOT NULL,"
                "  cohort_firm_size_band   TEXT,"
                "  cohort_case_product     TEXT,"
                "  cohort_recipient_tier   TEXT,"
                "  cohort_signal_source    TEXT,"
                "  cohort_day_of_week      TEXT,"
                "  cohort_extras_json      TEXT,"
                "  guidance_applied_json   TEXT NOT NULL,"
                "  guidance_deviated_json  TEXT NOT NULL,"
                "  guidance_unclear_json   TEXT,"
                "  missing_guidance_json   TEXT,"
                "  notes                   TEXT"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_debriefs_pack_ts "
                "ON pack_debriefs(pack_id, ts DESC)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_debriefs_pack_variant "
                "ON pack_debriefs(pack_id, variant_id)"
            )

        if "pack_metrics_snapshot" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS pack_metrics_snapshot ("
                "  snapshot_id   TEXT PRIMARY KEY,"
                "  pack_id       TEXT NOT NULL,"
                "  pack_version  INTEGER NOT NULL,"
                "  variant_id    TEXT,"
                "  metric_key    TEXT NOT NULL,"
                "  cohort_dim    TEXT,"
                "  cohort_value  TEXT,"
                "  window_start  TEXT NOT NULL,"
                "  window_end    TEXT NOT NULL,"
                "  numerator     REAL,"
                "  denominator   REAL,"
                "  value         REAL NOT NULL,"
                "  sample_size   INTEGER NOT NULL,"
                "  computed_at   TEXT NOT NULL"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pack_metrics_lookup "
                "ON pack_metrics_snapshot(pack_id, metric_key, cohort_dim, cohort_value, window_end DESC)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pack_metrics_variant "
                "ON pack_metrics_snapshot(pack_id, variant_id, metric_key, window_end DESC)"
            )

        if "pack_variants" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS pack_variants ("
                "  variant_id           TEXT PRIMARY KEY,"
                "  pack_id              TEXT NOT NULL,"
                "  pack_version         INTEGER NOT NULL,"
                "  variant_label        TEXT NOT NULL,"
                "  variant_body         TEXT NOT NULL,"
                "  status               TEXT NOT NULL,"
                "  traffic_share        REAL NOT NULL,"
                "  target_sample_size   INTEGER NOT NULL,"
                "  target_metric_key    TEXT NOT NULL,"
                "  target_cohort_dim    TEXT,"
                "  target_cohort_value  TEXT,"
                "  created_at           TEXT NOT NULL,"
                "  created_by           TEXT NOT NULL,"
                "  concluded_at         TEXT,"
                "  concluded_reason     TEXT"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_variants_pack_status "
                "ON pack_variants(pack_id, status)"
            )

        if "pack_variant_assignments" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS pack_variant_assignments ("
                "  call_id      TEXT PRIMARY KEY,"
                "  pack_id      TEXT NOT NULL,"
                "  variant_id   TEXT NOT NULL,"
                "  assigned_at  TEXT NOT NULL"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_variant_assignments_variant "
                "ON pack_variant_assignments(variant_id)"
            )

        if "pack_revision_proposals" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS pack_revision_proposals ("
                "  proposal_id              TEXT PRIMARY KEY,"
                "  pack_id                  TEXT NOT NULL,"
                "  base_version             INTEGER NOT NULL,"
                "  proposed_body            TEXT NOT NULL,"
                "  rationale                TEXT NOT NULL,"
                "  cited_evidence_json      TEXT NOT NULL,"
                "  outcome_node_id          TEXT,"
                "  target_metric_key        TEXT NOT NULL,"
                "  target_cohort_dim        TEXT,"
                "  target_cohort_value      TEXT,"
                "  expected_direction       TEXT NOT NULL,"
                "  expected_magnitude       TEXT,"
                "  variant_test_requested   INTEGER NOT NULL DEFAULT 0,"
                "  risk_tier                TEXT NOT NULL,"
                "  state                    TEXT NOT NULL,"
                "  state_reason             TEXT,"
                "  created_at               TEXT NOT NULL,"
                "  decided_at               TEXT,"
                "  decided_by               TEXT"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_proposals_pack_state "
                "ON pack_revision_proposals(pack_id, state)"
            )
        else:
            proposal_cols = {r["name"] for r in self.fetchall("PRAGMA table_info(pack_revision_proposals)")}
            if "outcome_node_id" not in proposal_cols:
                self.conn.execute("ALTER TABLE pack_revision_proposals ADD COLUMN outcome_node_id TEXT")

        if "pack_metric_config" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS pack_metric_config ("
                "  pack_id          TEXT NOT NULL,"
                "  metric_key       TEXT NOT NULL,"
                "  computation_kind TEXT NOT NULL,"
                "  source_table     TEXT NOT NULL,"
                "  numerator_sql    TEXT,"
                "  denominator_sql  TEXT,"
                "  window_kind      TEXT NOT NULL,"
                "  cohort_dims_json TEXT NOT NULL,"
                "  active           INTEGER NOT NULL DEFAULT 1,"
                "  PRIMARY KEY (pack_id, metric_key)"
                ")"
            )

        if "curator_threads" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS curator_threads ("
                "  thread_id           TEXT PRIMARY KEY,"
                "  tick_id             TEXT NOT NULL,"
                "  thread_state_json   TEXT NOT NULL,"
                "  turn_count          INTEGER NOT NULL DEFAULT 0,"
                "  max_turns           INTEGER NOT NULL DEFAULT 20,"
                "  packs_reviewed_json TEXT NOT NULL DEFAULT '[]',"
                "  status              TEXT NOT NULL DEFAULT 'active',"
                "  started_at          TEXT NOT NULL,"
                "  last_turn_at        TEXT NOT NULL"
                ")"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_curator_threads_tick "
                "ON curator_threads(tick_id)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_curator_threads_status "
                "ON curator_threads(status)"
            )

        if "curator_pack_holds" not in tables:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS curator_pack_holds ("
                "  pack_id                  TEXT PRIMARY KEY,"
                "  held_at                  TEXT NOT NULL,"
                "  held_reason              TEXT NOT NULL,"
                "  cited_corrections_json   TEXT,"
                "  lift_condition           TEXT,"
                "  lifted_at                TEXT"
                ")"
            )

        self.conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


db = DB()


def lotus_root() -> Path:
    return LOTUS_ROOT
