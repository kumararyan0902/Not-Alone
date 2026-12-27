"""Stage 1 (Discovery) 20-query evaluation runner and partial-CSV scorer.

Default behavior is ``--dry-run`` (0 credits, 0 network). Pass ``--live`` to call
Tavily using ``TAVILY_API_KEY`` from ``.env`` and read ``blocked_domains`` from
PostgreSQL in a read-only transaction (pass ``--default-blocklist`` to skip DB).
Outputs are written to git-ignored ``data/exports/``.
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from app.core.config import REPO_ROOT, load_settings
from app.core.logging import configure_logging
from app.db.session import build_engine
from app.services.discovery.domains import Region, build_search_query
from app.services.discovery.providers import (
    SearchHit,
    SearchProvider,
    SearchProviderError,
    SearchRequest,
    SearchResponse,
    TavilySearchProvider,
)
from app.services.discovery.service import (
    BlockedRule,
    ProcessedSearch,
    default_blocklist_map,
    load_blocklist_rules_readonly,
    process_search_response,
)

logger = logging.getLogger("not_alone")

SLOTS_PER_QUERY = 10
TARGET_PERCENT = 70.0
QueryMode = Literal["with-saas", "without-saas"]

EVAL_QUERIES: tuple[tuple[int, Region, str], ...] = (
    # 10 India B2B SaaS categories
    (1, "india", "GST billing software"),
    (2, "india", "HRMS and payroll software"),
    (3, "india", "Accounting software for SMBs"),
    (4, "india", "CRM software for SMEs"),
    (5, "india", "Hospital management software"),
    (6, "india", "School ERP software"),
    (7, "india", "WhatsApp business API platform"),
    (8, "india", "Inventory management software"),
    (9, "india", "Payment gateway for SaaS"),
    (10, "india", "Helpdesk ticketing software"),
    # 10 Global B2B SaaS categories
    (11, "global", "Customer support helpdesk software"),
    (12, "global", "Project management software"),
    (13, "global", "Email marketing automation software"),
    (14, "global", "Subscription billing software"),
    (15, "global", "Product analytics software"),
    (16, "global", "SOC 2 compliance automation software"),
    (17, "global", "Feature flag management software"),
    (18, "global", "B2B CRM software"),
    (19, "global", "Observability and log management software"),
    (20, "global", "Applicant tracking system software"),
)

CSV_COLUMNS: tuple[str, ...] = (
    "query_mode",
    "query_id",
    "region",
    "category",
    "query_sent",
    "rank",
    "domain",
    "is_empty_slot",
    "title",
    "url",
    "merged_urls",
    "score",
    "is_multi_product",
    "multi_product_reason",
    "relevant_y_n",
    "notes",
)


class _DeterministicFakeProvider:
    """Offline provider for self-testing the eval script without network or keys."""

    name = "fake"

    def search(self, request: SearchRequest) -> SearchResponse:
        slug = "india" if request.region == "india" else "global"
        tld = "co.in" if request.region == "india" else "com"
        hits = [
            SearchHit(
                url=f"https://www.g2.com/categories/{slug}",
                title="Best Software Reviews",
                snippet="Directory listing",
                score=0.95,
                rank=1,
            ),
            SearchHit(
                url=f"https://www.alpha-vendor.{tld}/",
                title="Alpha Vendor",
                snippet="Primary SaaS platform",
                score=0.92,
                rank=2,
            ),
            SearchHit(
                url=f"https://alpha-vendor.{tld}/pricing",
                title="Alpha Vendor Pricing",
                snippet="Duplicate same domain",
                score=0.80,
                rank=3,
            ),
            SearchHit(
                url=f"https://crm.suite-vendor.{tld}/",
                title="Suite Vendor CRM",
                snippet="CRM product",
                score=0.89,
                rank=4,
            ),
            SearchHit(
                url=f"https://books.suite-vendor.{tld}/",
                title="Suite Vendor Books",
                snippet="Books product",
                score=0.88,
                rank=5,
            ),
            SearchHit(
                url=f"https://www.youtube.com/watch?v=demo-{slug}",
                title="Top 10 video",
                snippet="Video review",
                score=0.82,
                rank=6,
            ),
        ]
        for idx in range(3, 10):
            hits.append(
                SearchHit(
                    url=f"https://vendor{idx}-{slug}.{tld}/",
                    title=f"Vendor {idx}",
                    snippet="Candidate product",
                    score=round(0.85 - idx * 0.03, 2),
                    rank=4 + idx,
                )
            )
        return SearchResponse(
            provider=self.name,
            query=request.query,
            region=request.region,
            hits=hits[: request.max_results],
            raw_result_count=len(hits[: request.max_results]),
        )


@dataclass
class QueryEvalResult:
    query_mode: QueryMode
    query_id: int
    region: Region
    category: str
    query_sent: str
    processed: ProcessedSearch


def _modes_for_arg(query_mode_arg: str) -> list[QueryMode]:
    if query_mode_arg == "both":
        return ["with-saas", "without-saas"]
    if query_mode_arg == "without-saas":
        return ["without-saas"]
    return ["with-saas"]


def _escape_md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def run_eval_queries(
    provider: SearchProvider,
    blocked_rules: Mapping[str, BlockedRule],
    *,
    modes: Sequence[QueryMode],
    max_results: int = 20,
    queries: Sequence[tuple[int, Region, str]] = EVAL_QUERIES,
) -> list[QueryEvalResult]:
    """Run the configured queries across the chosen query modes and filter locally."""
    results: list[QueryEvalResult] = []
    for mode in modes:
        append_saas = mode == "with-saas"
        for query_id, region, category in queries:
            query_text = build_search_query(category, region, append_saas=append_saas)
            logger.info("[%s %02d/20] %s | %s", mode, query_id, region, query_text)
            response = provider.search(
                SearchRequest(query=query_text, region=region, max_results=max_results)
            )
            processed = process_search_response(
                response,
                blocked_rules,
                top_n=SLOTS_PER_QUERY,
            )
            results.append(
                QueryEvalResult(
                    query_mode=mode,
                    query_id=query_id,
                    region=region,
                    category=category,
                    query_sent=query_text,
                    processed=processed,
                )
            )
    return results


def write_eval_reports(
    results: Sequence[QueryEvalResult],
    *,
    output_dir: Path,
    mode_label: str,
    blocklist_source: str,
    provider_name: str,
    timestamp: str | None = None,
) -> tuple[Path, Path]:
    """Write CSV (10 slots per query) and readable Markdown report to ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    csv_path = output_dir / f"stage1_eval_{mode_label}_{stamp}.csv"
    md_path = output_dir / f"stage1_eval_{mode_label}_{stamp}.md"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for res in results:
            for rank in range(1, SLOTS_PER_QUERY + 1):
                if rank <= len(res.processed.candidates):
                    cand = res.processed.candidates[rank - 1]
                    writer.writerow(
                        {
                            "query_mode": res.query_mode,
                            "query_id": res.query_id,
                            "region": res.region,
                            "category": res.category,
                            "query_sent": res.query_sent,
                            "rank": rank,
                            "domain": cand.domain,
                            "is_empty_slot": "false",
                            "title": cand.source_title,
                            "url": cand.source_url,
                            "merged_urls": " | ".join(cand.merged_urls),
                            "score": (
                                f"{cand.relevance_score:.4f}"
                                if cand.relevance_score is not None
                                else ""
                            ),
                            "is_multi_product": "true" if cand.is_multi_product_domain else "false",
                            "multi_product_reason": cand.multi_product_reason or "",
                            "relevant_y_n": "",
                            "notes": "",
                        }
                    )
                else:
                    # Empty slots explicitly count as not relevant ("N").
                    writer.writerow(
                        {
                            "query_mode": res.query_mode,
                            "query_id": res.query_id,
                            "region": res.region,
                            "category": res.category,
                            "query_sent": res.query_sent,
                            "rank": rank,
                            "domain": "",
                            "is_empty_slot": "true",
                            "title": "",
                            "url": "",
                            "merged_urls": "",
                            "score": "",
                            "is_multi_product": "false",
                            "multi_product_reason": "",
                            "relevant_y_n": "N",
                            "notes": "empty slot (counts as not relevant)",
                        }
                    )

    md_lines: list[str] = [
        "# Stage 1 Discovery Evaluation Report",
        "",
        f"- **Generated (UTC):** {stamp}",
        f"- **Provider:** `{provider_name}`",
        f"- **Blocklist source:** {blocklist_source}",
        f"- **Query mode(s):** `{mode_label}`",
        f"- **CSV to score:** `{csv_path.name}` (mark each non-empty row `Y` or `N`)",
        "- **Scoring rule:** Each query is scored out of **10** (empty slots count as **N**). "
        "The **70%** target applies to the total across all 20 queries (`>= 140 / 200`).",
        "",
    ]

    by_mode: dict[QueryMode, list[QueryEvalResult]] = defaultdict(list)
    for res in results:
        by_mode[res.query_mode].append(res)

    if len(by_mode) > 1:
        md_lines.extend(
            [
                "## Mode Comparison Summary",
                "",
                "| Query mode | Queries | Total raw | Total blocked | "
                "Duplicates merged | Empty slots | Duplicate domains inside any query |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for mode, mode_results in by_mode.items():
            raw_sum = sum(r.processed.raw_result_count for r in mode_results)
            blk_sum = sum(r.processed.blocked_count for r in mode_results)
            dup_sum = sum(r.processed.duplicate_count for r in mode_results)
            empty_sum = sum(
                max(0, SLOTS_PER_QUERY - len(r.processed.candidates)) for r in mode_results
            )
            intra_dups = sum(
                len(r.processed.candidates) - len({c.domain for c in r.processed.candidates})
                for r in mode_results
            )
            md_lines.append(
                f"| `{mode}` | {len(mode_results)} | {raw_sum} | {blk_sum} | "
                f"{dup_sum} | {empty_sum} | {intra_dups} |"
            )
        md_lines.append("")

    for mode, mode_results in by_mode.items():
        md_lines.extend([f"## Mode: `{mode}`", ""])
        md_lines.extend(
            [
                "### Per-Query Overview",
                "",
                "| # | Region | Category | Query sent | Raw | Blocked | "
                "Merged dups | Candidates | Empty | Intra-query dups | Score (`/10`) |",
                "| - | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for res in mode_results:
            empty_cnt = max(0, SLOTS_PER_QUERY - len(res.processed.candidates))
            intra_dups = len(res.processed.candidates) - len(
                {c.domain for c in res.processed.candidates}
            )
            md_lines.append(
                f"| {res.query_id} | {res.region} | {_escape_md(res.category)} | "
                f"`{_escape_md(res.query_sent)}` | {res.processed.raw_result_count} | "
                f"{res.processed.blocked_count} | {res.processed.duplicate_count} | "
                f"{len(res.processed.candidates)} | {empty_cnt} | {intra_dups} | __ / 10 |"
            )
        md_lines.append("")

        for res in mode_results:
            md_lines.extend(
                [
                    f"### Q{res.query_id} ({res.region}, `{mode}`): {res.category}",
                    f"- **Query sent:** `{res.query_sent}`",
                    f"- **Counts:** raw={res.processed.raw_result_count}, "
                    f"blocked={res.processed.blocked_count}, "
                    f"duplicates_merged={res.processed.duplicate_count}, "
                    f"shown={len(res.processed.candidates)}/10",
                    "",
                    "| # | Domain | Score | Multi-product | Title | Merged URLs | Relevant (Y/N) |",
                    "| - | --- | --- | --- | --- | --- | --- |",
                ]
            )
            for rank in range(1, SLOTS_PER_QUERY + 1):
                if rank <= len(res.processed.candidates):
                    cand = res.processed.candidates[rank - 1]
                    score_txt = (
                        f"{cand.relevance_score:.3f}" if cand.relevance_score is not None else "—"
                    )
                    mp_txt = (
                        f"YES ({_escape_md(cand.multi_product_reason or '')})"
                        if cand.is_multi_product_domain
                        else "no"
                    )
                    merged_txt = "<br>".join(_escape_md(u) for u in cand.merged_urls)
                    md_lines.append(
                        f"| {rank} | `{cand.domain}` | {score_txt} | {mp_txt} | "
                        f"{_escape_md(cand.source_title)} | {merged_txt} |  |"
                    )
                else:
                    md_lines.append(
                        f"| {rank} | *(empty slot)* | — | — | — | — | N (empty) |"
                    )
            md_lines.append("")

            if res.processed.blocked_hits:
                md_lines.extend(
                    [
                        f"**Blocked locally ({len(res.processed.blocked_hits)}):**",
                        "",
                        "| Domain | Matching rule | Category | URL |",
                        "| --- | --- | --- | --- |",
                    ]
                )
                for hit in res.processed.blocked_hits:
                    md_lines.append(
                        f"| `{hit.domain}` | `{hit.matched_rule}` | `{hit.category}` | "
                        f"{_escape_md(hit.url)} |"
                    )
                md_lines.append("")

    md_lines.extend(
        [
            "## Score Your CSV (Works Partly Filled Too)",
            "",
            "```powershell",
            f".\\.venv\\Scripts\\python.exe -m scripts.eval_discovery --score \"{csv_path}\"",
            "```",
            "",
        ]
    )

    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return (csv_path, md_path)


def score_eval_csv(csv_path: Path) -> dict[str, dict[str, object]]:
    """Score only fully marked queries (all 10 slots Y/N) and report how many remain."""
    grouped: dict[tuple[str, int], list[dict[str, str]]] = defaultdict(list)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            mode = (row.get("query_mode") or "with-saas").strip()
            raw_id = (row.get("query_id") or "").strip()
            if not raw_id.isdigit():
                continue
            grouped[(mode, int(raw_id))].append(row)

    by_mode: dict[str, dict[tuple[str, int], list[dict[str, str]]]] = defaultdict(dict)
    for (mode, qid), rows in grouped.items():
        by_mode[mode][(mode, qid)] = rows

    summary: dict[str, dict[str, object]] = {}
    for mode in sorted(by_mode):
        mode_groups = by_mode[mode]
        completed: list[dict[str, object]] = []
        pending_ids: list[int] = []
        invalid_ids: list[int] = []
        india_rel = 0
        india_slots = 0
        global_rel = 0
        global_slots = 0

        for (_m, qid) in sorted(mode_groups):
            rows = mode_groups[(mode, qid)]
            marks = [(r.get("relevant_y_n") or "").strip().upper() for r in rows]
            has_invalid = any(m not in {"", "Y", "N"} for m in marks)
            if has_invalid:
                invalid_ids.append(qid)
                pending_ids.append(qid)
                continue
            if len(rows) != SLOTS_PER_QUERY or any(m == "" for m in marks):
                pending_ids.append(qid)
                continue

            relevant = sum(1 for m in marks if m == "Y")
            empty_slots = sum(
                1 for r in rows if (r.get("is_empty_slot") or "").strip().lower() == "true"
            )
            region = (rows[0].get("region") or "").strip().lower()
            category = (rows[0].get("category") or "").strip()

            completed.append(
                {
                    "query_id": qid,
                    "region": region,
                    "category": category,
                    "relevant": relevant,
                    "out_of": SLOTS_PER_QUERY,
                    "empty_slots": empty_slots,
                }
            )
            if region == "india":
                india_rel += relevant
                india_slots += SLOTS_PER_QUERY
            else:
                global_rel += relevant
                global_slots += SLOTS_PER_QUERY

        total_queries = len(mode_groups)
        completed_count = len(completed)
        left_count = len(pending_ids)
        total_rel = india_rel + global_rel
        total_slots = completed_count * SLOTS_PER_QUERY
        total_pct = (total_rel / total_slots * 100.0) if total_slots > 0 else None

        summary[mode] = {
            "total_queries": total_queries,
            "completed_queries": completed_count,
            "remaining_queries": left_count,
            "pending_query_ids": pending_ids,
            "invalid_query_ids": invalid_ids,
            "completed": completed,
            "india_relevant": india_rel,
            "india_slots": india_slots,
            "global_relevant": global_rel,
            "global_slots": global_slots,
            "total_relevant": total_rel,
            "total_slots": total_slots,
            "total_percent": total_pct,
            "passed": (
                total_pct >= TARGET_PERCENT
                if (total_pct is not None and left_count == 0)
                else None
            ),
        }
    return summary


def format_score_report(summary: Mapping[str, Mapping[str, object]]) -> str:
    lines: list[str] = []
    for mode, info in summary.items():
        completed_queries = int(info["completed_queries"])  # type: ignore[arg-type]
        total_queries = int(info["total_queries"])  # type: ignore[arg-type]
        remaining_queries = int(info["remaining_queries"])  # type: ignore[arg-type]
        pending_ids = list(info["pending_query_ids"])  # type: ignore[arg-type]
        invalid_ids = list(info["invalid_query_ids"])  # type: ignore[arg-type]
        completed = list(info["completed"])  # type: ignore[arg-type]
        total_rel = int(info["total_relevant"])  # type: ignore[arg-type]
        total_slots = int(info["total_slots"])  # type: ignore[arg-type]
        india_rel = int(info["india_relevant"])  # type: ignore[arg-type]
        india_slots = int(info["india_slots"])  # type: ignore[arg-type]
        global_rel = int(info["global_relevant"])  # type: ignore[arg-type]
        global_slots = int(info["global_slots"])  # type: ignore[arg-type]
        total_pct = info["total_percent"]
        passed = info["passed"]

        lines.append(f"=== Mode: {mode} ===")
        lines.append(
            f"Fully marked queries: {completed_queries} / {total_queries} "
            f"({remaining_queries} left)"
        )
        if pending_ids:
            lines.append(f"Not yet fully marked query IDs: {pending_ids}")
        if invalid_ids:
            lines.append(
                f"WARNING: Query IDs with values other than Y/N: {invalid_ids}"
            )
        if completed:
            for item in completed:
                qid = item["query_id"]
                reg = item["region"]
                cat = item["category"]
                rel = item["relevant"]
                empty = item["empty_slots"]
                lines.append(
                    f"  Q{qid:02d} [{reg:6s}] {cat}: {rel}/10 (empty slots: {empty})"
                )
            if india_slots > 0:
                lines.append(
                    f"India (marked only):  {india_rel}/{india_slots} "
                    f"({india_rel / india_slots * 100.0:.1f}%)"
                )
            if global_slots > 0:
                lines.append(
                    f"Global (marked only): {global_rel}/{global_slots} "
                    f"({global_rel / global_slots * 100.0:.1f}%)"
                )
            assert isinstance(total_pct, float)
            if remaining_queries == 0:
                verdict = "PASS (>= 70%)" if passed else "BELOW TARGET (< 70%)"
            else:
                verdict = f"PROVISIONAL ({remaining_queries} query/queries left)"
            lines.append(
                f"Total (marked only):  {total_rel}/{total_slots} "
                f"({total_pct:.1f}%) — {verdict}"
            )
        else:
            lines.append("No fully marked queries yet.")
        lines.append("")
    return "\n".join(lines).rstrip()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run or score the Stage 1 (Discovery) 20-query evaluation."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Call Tavily using TAVILY_API_KEY from .env (default is --dry-run).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print queries and estimated Tavily credit cost without making HTTP calls.",
    )
    parser.add_argument(
        "--provider",
        choices=("tavily", "fake"),
        default="tavily",
        help="Search provider to use ('fake' runs offline with sample hits).",
    )
    parser.add_argument(
        "--query-mode",
        choices=("with-saas", "without-saas", "both"),
        default="with-saas",
        help="Append 'SaaS', omit it, or run both (~40 credits live).",
    )
    parser.add_argument(
        "--default-blocklist",
        action="store_true",
        help="Use the starter blocklist instead of reading blocked_domains from PostgreSQL.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "data" / "exports",
        help="Directory for generated CSV and Markdown files (default: data/exports).",
    )
    parser.add_argument(
        "--score",
        type=Path,
        default=None,
        help="Score a full or partly filled eval CSV instead of running searches.",
    )
    return parser.parse_args(argv)


def _load_live_blocklist_readonly() -> tuple[dict[str, BlockedRule], str]:
    settings = load_settings()
    configure_logging(settings.log_level, secrets=settings.secret_values())
    engine = build_engine(settings.database_url.get_secret_value())
    try:
        from sqlalchemy.orm import Session

        with Session(engine) as session:
            rules = load_blocklist_rules_readonly(session)
        return (rules, f"PostgreSQL blocked_domains (read-only, {len(rules)} rules)")
    finally:
        engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.score is not None:
        if not args.score.is_file():
            print(f"CSV file not found: {args.score}", file=sys.stderr)
            return 1
        summary = score_eval_csv(args.score)
        print(format_score_report(summary))
        return 0

    modes = _modes_for_arg(args.query_mode)
    total_calls = len(EVAL_QUERIES) * len(modes)

    # Default to dry-run unless --live or --provider fake is explicitly requested.
    if args.dry_run or (not args.live and args.provider != "fake"):
        print(
            f"Dry run — {total_calls} queries ({', '.join(modes)}), "
            f"estimated Tavily cost: ~{total_calls} credits (basic depth, max_results=20)."
        )
        print("No HTTP calls made and no database accessed.")
        print("Pass --live to run against Tavily (reads DB blocklist read-only by default).")
        print("")
        for mode in modes:
            append_saas = mode == "with-saas"
            print(f"[{mode}]")
            for qid, region, category in EVAL_QUERIES:
                q_text = build_search_query(category, region, append_saas=append_saas)
                print(f"  Q{qid:02d} [{region:6s}] {q_text}")
            print("")
        return 0

    if args.provider == "fake":
        configure_logging("INFO")
        provider: SearchProvider = _DeterministicFakeProvider()
        blocked_rules = default_blocklist_map()
        blocklist_source = f"starter default blocklist ({len(blocked_rules)} rules)"
        max_results = 20
    else:
        settings = load_settings()
        configure_logging(settings.log_level, secrets=settings.secret_values())
        if settings.tavily_api_key is None:
            print(
                "TAVILY_API_KEY is not set in .env. Add your key locally and retry.",
                file=sys.stderr,
            )
            return 1
        provider = TavilySearchProvider(
            api_key=settings.tavily_api_key.get_secret_value(),
            timeout_seconds=settings.tavily_timeout_seconds,
        )
        max_results = settings.tavily_max_results
        if args.default_blocklist:
            blocked_rules = default_blocklist_map()
            blocklist_source = f"starter default blocklist ({len(blocked_rules)} rules)"
        else:
            blocked_rules, blocklist_source = _load_live_blocklist_readonly()

    try:
        results = run_eval_queries(
            provider,
            blocked_rules,
            modes=modes,
            max_results=max_results,
        )
    except SearchProviderError as exc:
        print(f"Evaluation stopped: {exc}", file=sys.stderr)
        return 1

    csv_path, md_path = write_eval_reports(
        results,
        output_dir=args.output_dir,
        mode_label=args.query_mode,
        blocklist_source=blocklist_source,
        provider_name=provider.name,
    )
    print(f"Saved CSV:      {csv_path}")
    print(f"Saved Markdown: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
