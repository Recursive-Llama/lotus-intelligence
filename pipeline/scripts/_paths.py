"""Shared runtime paths for Lotus pipeline scripts.

Production sets LOTUS_ROOT to /root/lotus-pipeline. Tests override LOTUS_ROOT
before importing modules that use these constants.
"""

from __future__ import annotations

import os
from pathlib import Path

LOTUS_ROOT = Path(os.environ.get("LOTUS_ROOT", "/root/lotus-pipeline"))

DATA_DIR = LOTUS_ROOT / "data"
OPS_DIR = LOTUS_ROOT / "ops"
SCHEMA_DIR = LOTUS_ROOT / "schema"
REPORTS_DIR = LOTUS_ROOT / "reports"
DOMAIN_REPORTS_DIR = REPORTS_DIR / "domain-state"
FOREMAN_REPORTS_DIR = REPORTS_DIR / "foreman"   # legacy — use PERFORMANCE_REPORTS_DIR
PERFORMANCE_REPORTS_DIR = REPORTS_DIR / "performance"
CALIBRATION_DIR = REPORTS_DIR / "calibration"
ATLAS_STATE_DIR = REPORTS_DIR / "atlas-state"
LLM_FAILURE_DIR = DATA_DIR / "llm-failures"
LLM_INCIDENTS_PATH = ATLAS_STATE_DIR / "llm-incidents.jsonl"

ESCALATION_PATH = DATA_DIR / "escalation-queue.jsonl"
AUDIT_PATH = DATA_DIR / "resilience-audit.jsonl"
CHECKIN_QUEUE_PATH = DATA_DIR / "checkin-queue.jsonl"
BROKERS_PATH = DATA_DIR / "brokers.jsonl"
LESSONS_PATH = OPS_DIR / "enrichment-lessons.md"
DB_PATH = DATA_DIR / "lotus.db"
