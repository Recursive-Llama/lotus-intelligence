"""Load pipeline config from YAML."""

from __future__ import annotations

import os
from pathlib import Path

import yaml

def _default_config_path() -> Path:
    # …/pipeline/scripts → …/pipeline/config.yaml (local)
    # …/lotus-pipeline/scripts → …/lotus-pipeline/config.yaml (VPS)
    return Path(__file__).resolve().parents[1] / "config.yaml"


def _resolve_paths(cfg: dict, config_path: Path) -> dict:
    """Override repo_root from LOTUS_PIPELINE_ROOT or pipeline/ next to config."""
    paths = cfg.get("paths") or {}
    root = os.environ.get("LOTUS_PIPELINE_ROOT")
    if root:
        base = Path(root)
    else:
        # config lives in …/pipeline/config.yaml
        base = config_path.resolve().parent
    paths["repo_root"] = str(base)
    paths["data_dir"] = str(base / "data")
    paths["db_path"] = str(base / "data" / "lotus.db")
    paths["reports_dir"] = str(base / "reports")
    paths["raw_events"] = str(base / "data" / "raw_events.jsonl")
    paths["job_postings"] = str(base / "data" / "job_postings.jsonl")
    paths["job_recruiters"] = str(base / "data" / "job_recruiters.jsonl")
    paths["tender_awards"] = str(base / "data" / "tender_awards.jsonl")
    paths["tender_index"] = str(base / "data" / "tender_index.json")
    paths["per_crn_evidence"] = str(base / "data" / "per_crn_evidence.jsonl")
    paths["touched_crns"] = str(base / "data" / "touched_crns.jsonl")
    paths["fusion_state"] = str(base / "data" / "fusion_state.json")
    paths["gazette_state"] = str(base / "data" / "gazette_state.json")
    paths["evidence_packs"] = str(base / "data" / "evidence_packs.jsonl")
    paths["ch_rest_cache"] = str(base / "data" / "ch_rest_cache.json")
    paths["unresolved_jobs"] = str(base / "data" / "unresolved_jobs.jsonl")
    paths["unresolved_tenders"] = str(base / "data" / "unresolved_tenders.jsonl")
    paths["touched_crns_ack"] = str(base / "data" / "touched_crns_ack.jsonl")
    paths["filtered_charges"] = str(base / "data" / "filtered_charges.jsonl")
    paths["digest_html"] = str(base / "reports" / "daily" / "digest-latest.html")
    paths["digest_report"] = str(base / "reports" / "daily" / "digest-latest.md")
    paths["broker_list"] = str(base / "data" / "broker_list.jsonl")
    paths["artifacts"] = str(base / "data" / "artifacts.jsonl")
    paths["outreach_queue"] = str(base / "data" / "outreach_queue.jsonl")
    paths["match_queue"] = str(base / "data" / "match_queue.jsonl")
    paths["outbound_queue"] = str(base / "data" / "outbound_queue.jsonl")
    paths["push_queue"] = str(base / "data" / "push_queue.jsonl")
    paths["push_send_log"] = str(base / "data" / "push_send_log.jsonl")
    paths["push_alerts_dir"] = str(base / "reports" / "daily" / "push-alerts")
    paths["commercial_memory"] = str(base / "data" / "commercial_memory.jsonl")
    paths["stacks_config"] = str(base / "stacks.yaml")
    paths["signal_types_config"] = str(base / "config" / "signal_types.yaml")
    paths["theses_config"] = str(base / "config" / "theses.yaml")
    paths["composite_theses_config"] = str(base / "config" / "composite_theses.yaml")
    paths["thesis_firings_log"] = str(base / "reports" / "atlas-state" / "thesis-firings.jsonl")
    paths["targeted_enrichment_cache"] = str(base / "data" / "targeted_enrichment_cache.jsonl")
    cfg["paths"] = paths
    fetch = cfg.get("fetch") or {}
    if "stream_state_file" in fetch:
        fetch["stream_state_file"] = str(base / fetch["stream_state_file"])
    cfg["fetch"] = fetch
    return cfg


def load_config(path: str | Path | None = None) -> dict:
    config_path = Path(path or os.environ.get("LOTUS_CONFIG") or _default_config_path())
    with open(config_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    return _resolve_paths(cfg, config_path)


def load_env_file(env_path: Path) -> None:
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())
