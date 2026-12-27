"""Stage 1 discovery filtering, deduplication, and PostgreSQL persistence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session

from app.core.config import redact_text
from app.db.models import BlockedDomain, Competitor, DiscoveryRun
from app.services.discovery.domains import (
    Region,
    build_search_query,
    evaluate_multi_product,
    normalize_domain,
    normalize_url_for_display,
)
from app.services.discovery.providers import (
    SearchProvider,
    SearchProviderError,
    SearchRequest,
    SearchResponse,
)

MAX_OBSERVED_URLS = 10
MAX_SNIPPET_LENGTH = 500


@dataclass(frozen=True)
class BlockedRule:
    domain: str
    category: str
    reason: str | None = None


@dataclass(frozen=True)
class BlockedHit:
    url: str
    domain: str
    title: str
    matched_rule: str
    category: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "domain": self.domain,
            "title": self.title,
            "matched_rule": self.matched_rule,
            "category": self.category,
            "reason": self.reason,
        }


@dataclass
class CandidateGroup:
    domain: str
    display_name: str
    source_url: str
    source_title: str
    source_snippet: str
    relevance_score: float | None
    first_rank: int
    merged_urls: list[str] = field(default_factory=list)
    duplicate_count: int = 0
    is_multi_product_domain: bool = False
    multi_product_reason: str | None = None


@dataclass
class ProcessedSearch:
    candidates: list[CandidateGroup]
    blocked_hits: list[BlockedHit]
    raw_result_count: int
    invalid_url_count: int
    blocked_count: int
    duplicate_count: int


# Same starter list seeded in migration 0004 (used only for dry-run, fake eval, and unit tests).
DEFAULT_BLOCKLIST: tuple[BlockedRule, ...] = (
    # Review / directory sites
    BlockedRule("g2.com", "review", "Software review directory"),
    BlockedRule("capterra.com", "review", "Software review directory"),
    BlockedRule("capterra.in", "review", "Software review directory (India)"),
    BlockedRule("trustradius.com", "review", "Software review directory"),
    BlockedRule("softwareadvice.com", "review", "Software review directory"),
    BlockedRule("getapp.com", "review", "Software review directory"),
    BlockedRule("softwaresuggest.com", "review", "India software review directory"),
    BlockedRule("techjockey.com", "review", "India software marketplace"),
    BlockedRule("saasworthy.com", "review", "Software review directory"),
    BlockedRule("goodfirms.co", "review", "B2B review directory"),
    BlockedRule("clutch.co", "review", "B2B review directory"),
    BlockedRule("crozdesk.com", "review", "Software review directory"),
    BlockedRule("peerspot.com", "review", "Enterprise software reviews"),
    BlockedRule("gartner.com", "review", "Analyst and review directory"),
    BlockedRule("sourceforge.net", "review", "Software directory and reviews"),
    BlockedRule("slashdot.org", "review", "Software directory and news"),
    BlockedRule("selecthub.com", "review", "Software comparison directory"),
    BlockedRule("spotsaas.com", "review", "SaaS comparison directory"),
    BlockedRule("trustpilot.com", "review", "General review site"),
    BlockedRule("softwareworld.co", "review", "Software review directory"),
    BlockedRule("alternativeto.net", "review", "Software alternatives directory"),
    BlockedRule("producthunt.com", "review", "Product launch directory"),
    # Listicle / tech media sites
    BlockedRule("forbes.com", "listicle", "Editorial listicles and media"),
    BlockedRule("techradar.com", "listicle", "Tech reviews and listicles"),
    BlockedRule("pcmag.com", "listicle", "Tech reviews and listicles"),
    BlockedRule("zdnet.com", "listicle", "Tech news and listicles"),
    BlockedRule("cnet.com", "listicle", "Tech reviews and listicles"),
    BlockedRule("techcrunch.com", "listicle", "Tech news"),
    BlockedRule("yourstory.com", "listicle", "India startup media"),
    BlockedRule("inc42.com", "listicle", "India startup media"),
    BlockedRule("indiatimes.com", "listicle", "News and listicles (incl. Economic Times)"),
    BlockedRule("nerdwallet.com", "listicle", "Comparison listicles"),
    BlockedRule("businessnewsdaily.com", "listicle", "Business comparison listicles"),
    BlockedRule("usnews.com", "listicle", "Editorial rankings and listicles"),
    BlockedRule("entrepreneur.com", "listicle", "Business media and listicles"),
    # Social / community / blogging platforms
    BlockedRule("reddit.com", "social", "Community forum"),
    BlockedRule("quora.com", "social", "Q&A community"),
    BlockedRule("linkedin.com", "social", "Social network"),
    BlockedRule("x.com", "social", "Social network"),
    BlockedRule("twitter.com", "social", "Social network"),
    BlockedRule("facebook.com", "social", "Social network"),
    BlockedRule("instagram.com", "social", "Social network"),
    BlockedRule("medium.com", "social", "Open blogging platform"),
    BlockedRule("substack.com", "social", "Newsletter platform"),
    # Video platforms
    BlockedRule("youtube.com", "video", "Video platform"),
    BlockedRule("youtu.be", "video", "Video shortlink"),
    BlockedRule("tiktok.com", "video", "Short-form video platform"),
    # Other reference sites
    BlockedRule("wikipedia.org", "other", "General encyclopedia"),
)


def default_blocklist_map() -> dict[str, BlockedRule]:
    return {rule.domain: rule for rule in DEFAULT_BLOCKLIST}


def _derive_display_name(domain: str, title: str) -> str:
    cleaned = title.strip()
    if cleaned:
        return cleaned[:255]
    return domain


def _merge_unique_urls(
    existing: Sequence[str],
    incoming: Sequence[str],
    *,
    limit: int,
) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for url in (*existing, *incoming):
        cleaned = url.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        merged.append(cleaned)
        if len(merged) >= limit:
            break
    return merged


def _upgrade_region(existing: str, incoming: Region) -> str:
    if existing == incoming:
        return existing
    if existing == "both":
        return "both"
    return "both"


def process_search_response(
    response: SearchResponse,
    blocked_rules: Mapping[str, BlockedRule],
    *,
    top_n: int = 10,
) -> ProcessedSearch:
    """Normalize, block-filter locally, dedupe by registrable domain, and flag collisions."""
    blocked_hits: list[BlockedHit] = []
    groups: dict[str, CandidateGroup] = {}
    invalid_url_count = 0
    duplicate_count = 0

    for hit in response.hits:
        try:
            domain = normalize_domain(hit.url)
        except ValueError:
            invalid_url_count += 1
            continue

        clean_url = normalize_url_for_display(hit.url) or hit.url.strip()

        rule = blocked_rules.get(domain)
        if rule is not None:
            blocked_hits.append(
                BlockedHit(
                    url=clean_url,
                    domain=domain,
                    title=hit.title[:500],
                    matched_rule=rule.domain,
                    category=rule.category,
                    reason=rule.reason,
                )
            )
            continue

        existing = groups.get(domain)
        if existing is None:
            groups[domain] = CandidateGroup(
                domain=domain,
                display_name=_derive_display_name(domain, hit.title),
                source_url=clean_url,
                source_title=hit.title[:500],
                source_snippet=hit.snippet[:MAX_SNIPPET_LENGTH],
                relevance_score=hit.score,
                first_rank=hit.rank,
                merged_urls=[clean_url],
                duplicate_count=0,
            )
        else:
            duplicate_count += 1
            existing.duplicate_count += 1
            if clean_url not in existing.merged_urls:
                existing.merged_urls.append(clean_url)
            existing_score = (
                existing.relevance_score if existing.relevance_score is not None else -1.0
            )
            hit_score = hit.score if hit.score is not None else -1.0
            if hit_score > existing_score:
                existing.relevance_score = hit.score
                existing.source_url = clean_url
                if hit.title:
                    existing.source_title = hit.title[:500]
                    existing.display_name = _derive_display_name(domain, hit.title)
                if hit.snippet:
                    existing.source_snippet = hit.snippet[:MAX_SNIPPET_LENGTH]

    all_candidates = list(groups.values())
    for candidate in all_candidates:
        is_multi, reason = evaluate_multi_product(candidate.merged_urls)
        candidate.is_multi_product_domain = is_multi
        candidate.multi_product_reason = reason

    all_candidates.sort(
        key=lambda c: (
            c.relevance_score is None,
            -(c.relevance_score if c.relevance_score is not None else 0.0),
            c.first_rank,
        )
    )

    return ProcessedSearch(
        candidates=all_candidates[: max(0, top_n)],
        blocked_hits=blocked_hits,
        raw_result_count=response.raw_result_count,
        invalid_url_count=invalid_url_count,
        blocked_count=len(blocked_hits),
        duplicate_count=duplicate_count,
    )


def load_blocklist_rules(db: Session) -> dict[str, BlockedRule]:
    """Load editable blocklist rows keyed by normalized registrable domain."""
    rows = list(db.execute(select(BlockedDomain)).scalars())
    return {
        row.domain: BlockedRule(domain=row.domain, category=row.category, reason=row.reason)
        for row in rows
    }


def load_blocklist_rules_readonly(db: Session) -> dict[str, BlockedRule]:
    """Load ``blocked_domains`` inside a PostgreSQL read-only transaction and roll back."""
    try:
        db.execute(text("SET LOCAL TRANSACTION READ ONLY"))
        return load_blocklist_rules(db)
    finally:
        db.rollback()


def run_discovery(
    db: Session,
    provider: SearchProvider,
    *,
    category: str,
    region: Region,
    append_saas: bool = True,
    max_results: int = 20,
    top_n: int = 10,
    secrets: tuple[str, ...] = (),
) -> tuple[DiscoveryRun, list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute search, filter locally, persist run & unique competitors, return detail."""
    cleaned_category = " ".join(category.strip().split())
    query = build_search_query(cleaned_category, region, append_saas=append_saas)
    blocked_rules = load_blocklist_rules(db)

    try:
        search_response = provider.search(
            SearchRequest(query=query, region=region, max_results=max_results)
        )
    except SearchProviderError as exc:
        safe_err = redact_text(str(exc), secrets=secrets)[:500]
        failed_run = DiscoveryRun(
            id=uuid4(),
            provider=provider.name,
            category=cleaned_category,
            region=region,
            query=query,
            append_saas=append_saas,
            status="failed",
            raw_result_count=0,
            blocked_count=0,
            duplicate_count=0,
            candidate_count=0,
            result_entries=[],
            blocked_hits=[],
            error_message=safe_err,
        )
        db.add(failed_run)
        db.commit()
        db.refresh(failed_run)
        raise SearchProviderError(
            safe_err, retryable=exc.retryable, status_code=exc.status_code
        ) from None

    processed = process_search_response(search_response, blocked_rules, top_n=top_n)
    now = datetime.now(UTC)

    run_id = uuid4()
    result_entries: list[dict[str, Any]] = []
    for rank, candidate in enumerate(processed.candidates, start=1):
        result_entries.append(
            {
                "domain": candidate.domain,
                "rank": rank,
                "merged_urls": list(candidate.merged_urls),
                "duplicate_count": candidate.duplicate_count,
            }
        )

    blocked_hit_dicts = [hit.to_dict() for hit in processed.blocked_hits]

    run = DiscoveryRun(
        id=run_id,
        provider=search_response.provider,
        category=cleaned_category,
        region=region,
        query=query,
        append_saas=append_saas,
        status="succeeded",
        raw_result_count=processed.raw_result_count,
        blocked_count=processed.blocked_count,
        duplicate_count=processed.duplicate_count,
        candidate_count=len(processed.candidates),
        result_entries=result_entries,
        blocked_hits=blocked_hit_dicts,
        error_message=None,
    )
    db.add(run)
    db.flush()

    candidate_domains = [c.domain for c in processed.candidates]
    existing_by_domain: dict[str, Competitor] = {}
    if candidate_domains:
        existing_rows = list(
            db.execute(
                select(Competitor).where(Competitor.domain.in_(candidate_domains))
            ).scalars()
        )
        existing_by_domain = {row.domain: row for row in existing_rows}

    candidate_payloads: list[dict[str, Any]] = []
    for rank, candidate in enumerate(processed.candidates, start=1):
        row = existing_by_domain.get(candidate.domain)
        if row is None:
            is_multi, multi_reason = evaluate_multi_product(candidate.merged_urls)
            row = Competitor(
                id=uuid4(),
                domain=candidate.domain,
                display_name=candidate.display_name,
                discovered_region=region,
                category=cleaned_category,
                source_url=candidate.source_url,
                source_title=candidate.source_title or None,
                source_snippet=candidate.source_snippet or None,
                relevance_score=candidate.relevance_score,
                is_selected=False,
                selected_at=None,
                is_multi_product_domain=is_multi,
                multi_product_reason=multi_reason,
                observed_urls=_merge_unique_urls(
                    (), candidate.merged_urls, limit=MAX_OBSERVED_URLS
                ),
                first_discovered_run_id=run.id,
                last_discovered_run_id=run.id,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
        else:
            # Never overwrite is_selected or selected_at on re-discovery.
            merged_observed = _merge_unique_urls(
                row.observed_urls or (),
                candidate.merged_urls,
                limit=MAX_OBSERVED_URLS,
            )
            is_multi, multi_reason = evaluate_multi_product(merged_observed)
            row.discovered_region = _upgrade_region(row.discovered_region, region)
            row.observed_urls = merged_observed
            row.is_multi_product_domain = is_multi
            row.multi_product_reason = multi_reason
            row.last_discovered_run_id = run.id
            row.updated_at = now
            if row.relevance_score is None or (
                candidate.relevance_score is not None
                and candidate.relevance_score > row.relevance_score
            ):
                row.relevance_score = candidate.relevance_score
                row.source_url = candidate.source_url
                if candidate.source_title:
                    row.source_title = candidate.source_title
                if candidate.source_snippet:
                    row.source_snippet = candidate.source_snippet

        candidate_payloads.append(
            {
                "competitor": row,
                "rank": rank,
                "merged_urls": list(candidate.merged_urls),
                "duplicate_count": candidate.duplicate_count,
            }
        )

    db.commit()
    db.refresh(run)
    for item in candidate_payloads:
        db.refresh(item["competitor"])

    return (run, candidate_payloads, blocked_hit_dicts)


def list_runs(db: Session, *, limit: int = 10) -> list[DiscoveryRun]:
    capped = max(1, min(limit, 50))
    return list(
        db.execute(
            select(DiscoveryRun).order_by(desc(DiscoveryRun.created_at)).limit(capped)
        ).scalars()
    )


def get_run_detail(
    db: Session, run_id: UUID
) -> tuple[DiscoveryRun, list[dict[str, Any]], list[dict[str, Any]]] | None:
    run = db.get(DiscoveryRun, run_id)
    if run is None:
        return None
    entries = list(run.result_entries or [])
    domains = [str(entry.get("domain") or "") for entry in entries if entry.get("domain")]
    comp_by_domain: dict[str, Competitor] = {}
    if domains:
        rows = list(
            db.execute(select(Competitor).where(Competitor.domain.in_(domains))).scalars()
        )
        comp_by_domain = {row.domain: row for row in rows}

    candidates: list[dict[str, Any]] = []
    for entry in entries:
        dom = str(entry.get("domain") or "")
        comp = comp_by_domain.get(dom)
        if comp is None:
            continue
        candidates.append(
            {
                "competitor": comp,
                "rank": int(entry.get("rank") or (len(candidates) + 1)),
                "merged_urls": list(entry.get("merged_urls") or []),
                "duplicate_count": int(entry.get("duplicate_count") or 0),
            }
        )
    candidates.sort(key=lambda item: item["rank"])
    return (run, candidates, list(run.blocked_hits or []))


def list_competitors(
    db: Session,
    *,
    selected_only: bool = False,
    region: str | None = None,
    limit: int = 100,
) -> list[Competitor]:
    capped = max(1, min(limit, 500))
    stmt = select(Competitor)
    if selected_only:
        stmt = stmt.where(Competitor.is_selected.is_(True))
    if region:
        stmt = stmt.where(Competitor.discovered_region == region)
    stmt = stmt.order_by(desc(Competitor.is_selected), desc(Competitor.updated_at)).limit(capped)
    return list(db.execute(stmt).scalars())


def set_competitor_selected(
    db: Session, competitor_id: UUID, *, is_selected: bool
) -> Competitor | None:
    row = db.get(Competitor, competitor_id)
    if row is None:
        return None
    now = datetime.now(UTC)
    row.is_selected = is_selected
    row.selected_at = now if is_selected else None
    row.updated_at = now
    db.commit()
    db.refresh(row)
    return row


def list_blocklist(db: Session) -> list[BlockedDomain]:
    return list(
        db.execute(
            select(BlockedDomain).order_by(BlockedDomain.category, BlockedDomain.domain)
        ).scalars()
    )


def add_blocklist_entry(
    db: Session,
    *,
    raw_domain: str,
    category: str,
    reason: str | None = None,
) -> BlockedDomain:
    domain = normalize_domain(raw_domain)
    existing = db.execute(
        select(BlockedDomain).where(BlockedDomain.domain == domain)
    ).scalars().first()
    if existing is not None:
        raise FileExistsError(f"Domain {domain!r} is already on the blocklist.")

    cleaned_reason = (reason or "").strip()[:255] or None
    entry = BlockedDomain(
        id=uuid4(),
        domain=domain,
        category=category,
        reason=cleaned_reason,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def delete_blocklist_entry(db: Session, entry_id: UUID) -> bool:
    entry = db.get(BlockedDomain, entry_id)
    if entry is None:
        return False
    db.delete(entry)
    db.commit()
    return True
