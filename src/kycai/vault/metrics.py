"""Prometheus metrics for the Obsidian vault (Phase 8A).

Counters are labelled by `tier` (the KycAI plan) so dashboards can break
down adoption per plan. Histograms are labelled by `op` for operation-level
latency p95/p99.

These are imported lazily at the point of instrumentation — see
`VaultRepository.*` in kycai.vault.repository — so tests that do not
exercise metric emission still work.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

vault_note_create_total = Counter(
    "kycai_vault_note_create_total",
    "Notes created, labelled by tier/plan.",
    ["tier"],
)

vault_note_update_total = Counter(
    "kycai_vault_note_update_total",
    "Notes updated, labelled by tier/plan.",
    ["tier"],
)

vault_note_delete_total = Counter(
    "kycai_vault_note_delete_total",
    "Notes deleted (soft or hard), labelled by tier/plan.",
    ["tier"],
)

vault_note_rename_total = Counter(
    "kycai_vault_note_rename_total",
    "Notes renamed, labelled by tier/plan.",
    ["tier"],
)

vault_note_tags_update_total = Counter(
    "kycai_vault_note_tags_update_total",
    "Notes whose tag list was replaced, labelled by tier/plan.",
    ["tier"],
)

vault_note_conflict_total = Counter(
    "kycai_vault_note_conflict_total",
    "Optimistic-lock revision conflicts on update, labelled by tier/plan.",
    ["tier"],
)

vault_quota_exceeded_total = Counter(
    "kycai_vault_quota_exceeded_total",
    "Vault tier limit hits, labelled by tier/plan + limit type.",
    ["tier", "limit_type"],
)

vault_search_total = Counter(
    "kycai_vault_search_total",
    "Keyword searches executed, labelled by tier/plan.",
    ["tier"],
)

vault_op_latency_seconds = Histogram(
    "kycai_vault_op_latency_seconds",
    "Vault operation latency in seconds, labelled by op.",
    ["op"],
    # Vault ops are mostly DB+disk so a sub-500ms bucket set is plenty.
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# ── Phase 8B — RAG indexing + hybrid search ──────────────────────────────────

vault_rag_index_latency_seconds = Histogram(
    "kycai_vault_rag_index_latency_seconds",
    "End-to-end latency to chunk + embed + upsert a note's chunks.",
    ["tier"],
    # Embedding is the long pole; batch embeds of ~5 chunks on kus-embed
    # land around 0.5–2s. Buckets cover happy path to timeout.
    buckets=(0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
)

vault_rag_index_fail_total = Counter(
    "kycai_vault_rag_index_fail_total",
    "Failed indexing attempts, by tier and error class.",
    ["tier", "error_type"],
)

vault_rag_chunks_indexed_total = Counter(
    "kycai_vault_rag_chunks_indexed_total",
    "Total chunks successfully inserted into note_chunks, by tier.",
    ["tier"],
)

vault_search_latency_seconds = Histogram(
    "kycai_vault_search_latency_seconds",
    "Hybrid search latency (embed + sql + fusion).",
    ["tier", "has_semantic"],
    # P95 budget is 2s per brief. Buckets span fast local to embed-timeout.
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0),
)

vault_search_result_count = Histogram(
    "kycai_vault_search_result_count",
    "How many results a hybrid search returned, by tier.",
    ["tier"],
    buckets=(0, 1, 3, 5, 10, 20),
)

vault_rag_context_injected_total = Counter(
    "kycai_vault_rag_context_injected_total",
    "Times a non-empty <untrusted_notes> block was appended to a prompt.",
    ["tier"],
)


# ── Phase 9C — RAG quality observability ─────────────────────────────────────
# These are complementary to `vault_search_result_count` (a histogram of
# result counts). We surface dedicated empty-search counters so alert rules
# can use a simple ratio expression instead of histogram bucket maths.

vault_search_empty_results_total = Counter(
    "kycai_vault_search_empty_results_total",
    "Hybrid searches that returned zero results, by tier.",
    ["tier"],
)

vault_search_top_score = Histogram(
    "kycai_vault_search_top_score",
    "Top fused+boosted score of each hybrid search result set, by tier. "
    "Empty searches do not observe this histogram. Score drift here is a "
    "leading indicator of embedding quality / index freshness regressions.",
    ["tier"],
    # Post-RRF + boosts scores sit in roughly [0.01, 0.1] for a normal
    # 2-candidate corpus; title-match pushes into [0.12, 0.2]. Buckets span
    # an order of magnitude in each direction to catch drift either way.
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1.0),
)

vault_index_backlog_size = Gauge(
    "kycai_vault_index_backlog_size",
    "Notes with at least one NULL-embedding live chunk (indexer backlog). "
    "Updated by the rag_reindex_repair job on each run.",
)


# ── Phase 8C — LLM tool-calling + conflict resolution ─────────────────────────

vault_tool_call_total = Counter(
    "kycai_vault_tool_call_total",
    "LLM-issued vault tool calls executed, labelled by tool/tier/status.",
    ["tool", "tier", "status"],
)

vault_note_conflict_resolved_total = Counter(
    "kycai_vault_note_conflict_resolved_total",
    "Revision conflicts resolved, labelled by resolution strategy.",
    ["resolution"],
)


# ── Phase 9A — background job telemetry ──────────────────────────────────────

vault_retention_cleanup_runs_total = Counter(
    "kycai_vault_retention_cleanup_runs_total",
    "Retention cleanup job executions, labelled by outcome status.",
    ["status"],
)

vault_retention_cleanup_notes_purged_total = Counter(
    "kycai_vault_retention_cleanup_notes_purged_total",
    "Soft-deleted notes hard-deleted by the retention cleanup job, by tier.",
    ["tier"],
)

vault_retention_cleanup_files_missing_total = Counter(
    "kycai_vault_retention_cleanup_files_missing_total",
    "Retention cleanup runs where the DB row existed but the .md file did not.",
)

# Freshness gauge — set at the end of every successful retention run.
# Counter-based alerts on a daily-cadence job suffer a first-24h false
# positive because increase([window]) extrapolates toward zero until
# the series has ≥ 2 samples in the window. A last-success timestamp is
# immune to that and to counter resets on bot restart, matching the
# pattern used by kycai_backup_last_success_timestamp.
vault_retention_cleanup_last_success_timestamp = Gauge(
    "kycai_vault_retention_cleanup_last_success_timestamp",
    "Unix timestamp of the last successful retention cleanup run.",
)


# ── Phase 10A — folders ──────────────────────────────────────────────────────
#
# Labels are intentionally minimal: per-user / per-folder gauges would
# blow up cardinality the moment there are >1k users. Tier-only keeps
# growth visible without high-cardinality scrape cost.

vault_note_move_total = Counter(
    "kycai_vault_note_move_total",
    "Notes moved between folders (includes inbox↔folder transitions).",
    ["tier"],
)


# ── Phase 10B — wikilinks graph ───────────────────────────────────────────────
#
# Counters are per-tier so dashboards can track adoption without blowing
# up cardinality per user. "resolved" and "broken" are emitted from
# reindex_links(); "auto_resolved" covers the broken→resolved repair
# that fires on create_note.

vault_links_created_total = Counter(
    "kycai_vault_links_created_total",
    "Wikilink rows inserted by the reindex pass, by resolution status.",
    ["tier", "status"],  # status ∈ {"resolved", "broken"}
)

vault_links_auto_resolved_total = Counter(
    "kycai_vault_links_auto_resolved_total",
    "Previously-broken links that resolved when a matching slug was created.",
    ["tier"],
)

vault_link_reindex_seconds = Histogram(
    "kycai_vault_link_reindex_seconds",
    "Wall-clock duration of one link reindex pass.",
    ["tier"],
)


# ── Phase 10C — revision history ──────────────────────────────────────────────
#
# Tracks revision creation, tier-bounded pruning, and rollback events.
# Tier-only labels keep cardinality bounded — per-user counters would not
# be scrape-safe beyond a few thousand users.
#
# ``vault_revisions_per_note`` fires on every rollback with the note's
# current revision count as the observation. Dashboards use it to spot
# "notes with many revisions" (pro/enterprise power users) and the Phase 10
# alert ``RevisionsExplosion`` (>90% of the tier cap on pro).

vault_revisions_created_total = Counter(
    "kycai_vault_revisions_created_total",
    "Pre-update revision snapshots written.",
    ["tier"],
)

vault_revisions_pruned_total = Counter(
    "kycai_vault_revisions_pruned_total",
    "Revision rows deleted by the tier-cap pruner.",
    ["tier"],
)

vault_rollbacks_total = Counter(
    "kycai_vault_rollbacks_total",
    "Note rollbacks executed (restoring a past revision).",
    ["tier"],
)

vault_revisions_per_note = Histogram(
    "kycai_vault_revisions_per_note",
    "Revisions held for a note at rollback time (observed per rollback).",
    ["tier"],
    buckets=(1, 2, 5, 10, 20, 50, 100, 250, 500, 1000),
)


__all__ = [
    "vault_index_backlog_size",
    "vault_note_conflict_resolved_total",
    "vault_note_conflict_total",
    "vault_note_create_total",
    "vault_note_delete_total",
    "vault_link_reindex_seconds",
    "vault_links_auto_resolved_total",
    "vault_links_created_total",
    "vault_note_move_total",
    "vault_note_rename_total",
    "vault_note_tags_update_total",
    "vault_note_update_total",
    "vault_op_latency_seconds",
    "vault_quota_exceeded_total",
    "vault_rag_chunks_indexed_total",
    "vault_rag_context_injected_total",
    "vault_rag_index_fail_total",
    "vault_rag_index_latency_seconds",
    "vault_retention_cleanup_files_missing_total",
    "vault_retention_cleanup_last_success_timestamp",
    "vault_retention_cleanup_notes_purged_total",
    "vault_retention_cleanup_runs_total",
    "vault_revisions_created_total",
    "vault_revisions_per_note",
    "vault_revisions_pruned_total",
    "vault_rollbacks_total",
    "vault_search_empty_results_total",
    "vault_search_latency_seconds",
    "vault_search_result_count",
    "vault_search_top_score",
    "vault_search_total",
    "vault_tool_call_total",
]
