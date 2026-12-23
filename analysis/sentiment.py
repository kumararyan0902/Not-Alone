"""Stdlib-only rule-based sentiment analysis, change summaries, and CLI (Phase 9)."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
import contextlib
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any

MODEL_NAME = "lexicon-v1"
POSITIVE_THRESHOLD = 0.05
NEGATIVE_THRESHOLD = -0.05
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "not_alone.db"
VALID_LABELS: tuple[str, ...] = ("positive", "neutral", "negative")

# Curated general e-commerce and book review lexicons (weights in (0, 3]).
POSITIVE_LEXICON: dict[str, float] = {
    "accurate": 1.2,
    "affordable": 1.4,
    "amazing": 2.4,
    "awesome": 2.3,
    "bargain": 1.5,
    "beautiful": 1.8,
    "best": 2.2,
    "brilliant": 2.2,
    "captivating": 2.0,
    "clean": 1.1,
    "clear": 1.1,
    "compelling": 1.8,
    "crisp": 1.2,
    "delighted": 2.1,
    "durable": 1.5,
    "easy": 1.2,
    "engaging": 1.8,
    "enjoyable": 1.7,
    "enjoyed": 1.8,
    "excellent": 2.4,
    "fantastic": 2.4,
    "fair": 1.0,
    "fast": 1.4,
    "favorite": 2.1,
    "favourite": 2.1,
    "gem": 1.9,
    "good": 1.4,
    "great": 2.0,
    "happy": 1.8,
    "helpful": 1.5,
    "impressed": 1.8,
    "impressive": 1.9,
    "informative": 1.5,
    "insightful": 1.9,
    "intact": 1.0,
    "love": 2.2,
    "loved": 2.2,
    "lovely": 1.8,
    "loving": 1.8,
    "nice": 1.3,
    "outstanding": 2.4,
    "perfect": 2.5,
    "pleased": 1.7,
    "prompt": 1.2,
    "promptly": 1.2,
    "quality": 0.7,
    "quick": 1.3,
    "readable": 1.3,
    "recommend": 1.8,
    "recommended": 1.8,
    "refreshing": 1.6,
    "reliable": 1.5,
    "satisfied": 1.6,
    "smooth": 1.2,
    "solid": 1.3,
    "sturdy": 1.5,
    "superb": 2.4,
    "terrific": 2.2,
    "thoughtful": 1.5,
    "thrilled": 2.2,
    "timely": 1.2,
    "value": 1.3,
    "well-written": 2.0,
    "wonderful": 2.3,
    "worth": 1.5,
}

NEGATIVE_LEXICON: dict[str, float] = {
    "annoying": 1.6,
    "awful": 2.4,
    "bad": 1.6,
    "blurry": 1.5,
    "boring": 1.8,
    "broke": 1.9,
    "broken": 2.0,
    "cheap": 1.4,
    "confusing": 1.5,
    "counterfeit": 2.4,
    "cracked": 1.8,
    "creased": 1.2,
    "damaged": 1.9,
    "defective": 2.1,
    "delayed": 1.4,
    "disappointed": 1.9,
    "disappointing": 1.9,
    "disappointment": 2.0,
    "dislike": 1.6,
    "disliked": 1.6,
    "dull": 1.5,
    "expensive": 1.2,
    "faded": 1.3,
    "failed": 1.9,
    "fails": 1.8,
    "fake": 2.2,
    "flimsy": 1.7,
    "fragile": 1.3,
    "frustrating": 1.8,
    "hate": 2.3,
    "hated": 2.3,
    "horrible": 2.4,
    "issue": 1.1,
    "junk": 2.2,
    "late": 1.3,
    "mediocre": 1.3,
    "messy": 1.4,
    "misleading": 1.9,
    "missing": 1.7,
    "overpriced": 1.7,
    "poor": 1.7,
    "pricey": 1.2,
    "problem": 1.2,
    "refund": 1.6,
    "regret": 1.9,
    "returned": 1.5,
    "ripoff": 2.3,
    "rude": 2.0,
    "scam": 2.5,
    "scratched": 1.4,
    "slow": 1.3,
    "smudged": 1.3,
    "stuck": 1.2,
    "terrible": 2.5,
    "torn": 1.7,
    "trash": 2.3,
    "unacceptable": 2.3,
    "unhappy": 1.8,
    "unhelpful": 1.6,
    "unreadable": 2.0,
    "unreliable": 1.8,
    "unsatisfied": 1.8,
    "useless": 2.2,
    "waste": 2.0,
    "wasted": 2.0,
    "weak": 1.4,
    "worst": 2.5,
    "wrong": 1.6,
}

NEGATIONS: frozenset[str] = frozenset(
    {
        "not",
        "no",
        "never",
        "none",
        "nothing",
        "nowhere",
        "hardly",
        "barely",
        "scarcely",
        "neither",
        "nor",
        "don't",
        "doesn't",
        "didn't",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "won't",
        "wouldn't",
        "can't",
        "cannot",
        "couldn't",
        "shouldn't",
        "haven't",
        "hasn't",
        "hadn't",
        "without",
    }
)

INTENSIFIERS: dict[str, float] = {
    "absolutely": 1.4,
    "completely": 1.35,
    "definitely": 1.25,
    "especially": 1.25,
    "exceptionally": 1.45,
    "extremely": 1.45,
    "highly": 1.3,
    "incredibly": 1.45,
    "quite": 1.2,
    "really": 1.3,
    "remarkably": 1.35,
    "so": 1.25,
    "super": 1.35,
    "totally": 1.35,
    "truly": 1.3,
    "very": 1.3,
}

DIMINISHERS: dict[str, float] = {
    "almost": 0.7,
    "bit": 0.65,
    "fairly": 0.75,
    "little": 0.65,
    "mildly": 0.6,
    "partially": 0.65,
    "slightly": 0.55,
    "somewhat": 0.65,
}

CONTRAST_TOKENS: frozenset[str] = frozenset(
    {"but", "however", "although", "though", "yet", "except", "unfortunately"}
)

_CURRENCY_SYMBOLS: dict[str, str] = {
    "GBP": "£",
    "USD": "$",
    "EUR": "€",
    "INR": "₹",
    "JPY": "¥",
}

_TOKEN_RE = re.compile(r"[a-z]+(?:'[a-z]+)?(?:-[a-z]+)?")
_URL_CREDS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")
_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_text(text: Any) -> str:
    """Normalize input text safely without crashing on non-string values."""
    if not isinstance(text, str):
        return ""
    cleaned = text.replace("\u2019", "'").replace("\u2018", "'").replace("\xa0", " ")
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _score_to_label(score: float) -> str:
    """Map a normalized sentiment score in ``[-1, 1]`` to a discrete label."""
    if score >= POSITIVE_THRESHOLD:
        return "positive"
    if score <= NEGATIVE_THRESHOLD:
        return "negative"
    return "neutral"


def _normalize_score(raw_sum: float) -> float:
    """Squash an unbounded lexicon sum into ``(-1.0, 1.0)`` (VADER-style)."""
    return raw_sum / math.sqrt(raw_sum * raw_sum + 2.5)


def _parse_iso_utc(value: Any) -> datetime | None:
    """Parse an ISO-8601 string into a UTC-aware ``datetime`` or return ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _redact_text(text: str) -> str:
    """Scrub embedded ``scheme://user:pass@`` credentials from warning strings."""
    return _URL_CREDS_RE.sub(r"\1***@", text)


def _safe_float(value: Any) -> float | None:
    """Return ``float(value)`` for finite non-bool numbers, otherwise ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


def _normalize_currency(value: Any) -> str | None:
    """Strip and uppercase an optional currency code."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().upper()
    return cleaned if cleaned else None


def _format_money(amount: float | None, currency: str | None) -> str:
    """Format a price amount with a currency symbol or code."""
    if amount is None:
        return "N/A"
    code = currency or "UNKNOWN"
    symbol = _CURRENCY_SYMBOLS.get(code)
    if symbol is not None:
        return f"{symbol}{amount:.2f}"
    return f"{code} {amount:.2f}"


def _format_signed_delta(delta: float, currency: str | None) -> str:
    """Format a signed currency delta cleanly."""
    sign = "+" if delta > 0 else "-"
    return f"{sign}{_format_money(abs(delta), currency)}"


def analyze_sentiment(text: Any) -> dict[str, Any]:
    """Compute a deterministic rule-based sentiment label and score for ``text``."""
    normalized = _normalize_text(text)
    if not normalized:
        return {
            "label": "neutral",
            "score": 0.0,
            "confidence": 0.0,
            "model": MODEL_NAME,
            "tokens_scored": 0,
            "positive_hits": [],
            "negative_hits": [],
        }

    exclam_count = normalized.count("!")
    exclam_boost = 1.0 + min(exclam_count, 3) * 0.05
    tokens = _TOKEN_RE.findall(normalized.lower())

    contrast_idx: int | None = None
    for idx, tok in enumerate(tokens):
        if tok in CONTRAST_TOKENS:
            contrast_idx = idx
    has_active_contrast = contrast_idx is not None and contrast_idx < len(tokens) - 1

    raw_sum = 0.0
    positive_hits: list[str] = []
    negative_hits: list[str] = []

    for idx, tok in enumerate(tokens):
        if tok in POSITIVE_LEXICON:
            base = POSITIVE_LEXICON[tok]
        elif tok in NEGATIVE_LEXICON:
            base = -NEGATIVE_LEXICON[tok]
        else:
            continue

        negated = False
        for back_idx in range(idx - 1, max(-1, idx - 4), -1):
            prev = tokens[back_idx]
            if prev in CONTRAST_TOKENS:
                break
            if prev in NEGATIONS:
                negated = True
                break

        modifier = 1.0
        for back_idx in range(idx - 1, max(-1, idx - 3), -1):
            prev = tokens[back_idx]
            if prev in CONTRAST_TOKENS:
                break
            if prev in INTENSIFIERS:
                modifier = INTENSIFIERS[prev]
                break
            if prev in DIMINISHERS:
                modifier = DIMINISHERS[prev]
                break

        contrast_weight = 1.0
        if has_active_contrast and contrast_idx is not None:
            if idx > contrast_idx:
                contrast_weight = 1.25
            elif idx < contrast_idx:
                contrast_weight = 0.85

        contribution = base * (-0.75 if negated else 1.0) * modifier * contrast_weight * exclam_boost
        raw_sum += contribution

        hit_label = f"not:{tok}" if negated else tok
        if contribution >= 0:
            positive_hits.append(hit_label)
        else:
            negative_hits.append(hit_label)

    tokens_scored = len(positive_hits) + len(negative_hits)
    score = round(_normalize_score(raw_sum), 4) if tokens_scored > 0 else 0.0
    label = _score_to_label(score)
    confidence = round(min(1.0, abs(score)), 4) if tokens_scored > 0 else 0.0

    return {
        "label": label,
        "score": score,
        "confidence": confidence,
        "model": MODEL_NAME,
        "tokens_scored": tokens_scored,
        "positive_hits": positive_hits,
        "negative_hits": negative_hits,
    }


def score_reviews(reviews: Iterable[Any]) -> list[dict[str, Any]]:
    """Return new review dicts enriched with ``sentiment_label`` and ``sentiment_score``."""
    scored: list[dict[str, Any]] = []
    for item in reviews:
        if isinstance(item, Mapping):
            record = dict(item)
            result = analyze_sentiment(record.get("text"))
            record["sentiment_label"] = result["label"]
            record["sentiment_score"] = result["score"]
            scored.append(record)
        elif isinstance(item, str):
            result = analyze_sentiment(item)
            scored.append(
                {
                    "text": item,
                    "sentiment_label": result["label"],
                    "sentiment_score": result["score"],
                }
            )
    return scored


def summarize_sentiments(reviews: Iterable[Any]) -> dict[str, Any]:
    """Aggregate sentiment counts, percentages, and average score across reviews."""
    counts = {"positive": 0, "neutral": 0, "negative": 0}
    scores: list[float] = []

    for item in reviews:
        if isinstance(item, Mapping):
            existing_label = item.get("sentiment_label")
            existing_score = _safe_float(item.get("sentiment_score"))
            if (
                existing_label in VALID_LABELS
                and existing_score is not None
                and -1.0 <= existing_score <= 1.0
            ):
                label = str(existing_label)
                score = existing_score
            else:
                result = analyze_sentiment(item.get("text"))
                label = result["label"]
                score = result["score"]
        elif isinstance(item, str):
            result = analyze_sentiment(item)
            label = result["label"]
            score = result["score"]
        else:
            continue

        counts[label] += 1
        scores.append(score)

    total = len(scores)
    avg_score = (sum(scores) / total) if total else 0.0
    pos, neu, neg = counts["positive"], counts["neutral"], counts["negative"]

    return {
        "total": total,
        "positive": pos,
        "neutral": neu,
        "negative": neg,
        "positive_pct": round((pos / total) * 100.0, 1) if total else 0.0,
        "neutral_pct": round((neu / total) * 100.0, 1) if total else 0.0,
        "negative_pct": round((neg / total) * 100.0, 1) if total else 0.0,
        "average_score": round(avg_score, 4) if total else 0.0,
        "overall_label": _score_to_label(avg_score) if total else "neutral",
        "model": MODEL_NAME,
    }


def _build_movers_entry(
    row: Mapping[str, Any],
    *,
    currency: str | None,
    previous_price: float | None,
    latest_price: float | None,
    delta: float,
    pct_change: float | None,
) -> dict[str, Any]:
    """Build a compact price-mover entry for summary output."""
    return {
        "title": row.get("title") or row.get("source_url") or "(Untitled)",
        "source_url": row.get("source_url"),
        "country": row.get("country"),
        "currency": currency,
        "previous_price": previous_price,
        "latest_price": latest_price,
        "delta": round(delta, 2),
        "pct_change": round(pct_change, 2) if pct_change is not None else None,
        "latest_captured_at": row.get("latest_captured_at"),
    }


def _format_mover_bullet(entry: Mapping[str, Any]) -> str:
    """Render one top drop or top increase as a readable Markdown bullet."""
    title = str(entry.get("title") or "(Untitled)")
    country = entry.get("country") or "UNKNOWN"
    currency = _normalize_currency(entry.get("currency"))
    prev_str = _format_money(_safe_float(entry.get("previous_price")), currency)
    latest_str = _format_money(_safe_float(entry.get("latest_price")), currency)
    delta_val = _safe_float(entry.get("delta")) or 0.0
    delta_str = _format_signed_delta(delta_val, currency)
    pct_val = _safe_float(entry.get("pct_change"))
    pct_suffix = f", {pct_val:+.1f}%" if pct_val is not None else ""
    return f"- **{title}** ({country}): {prev_str} -> {latest_str} ({delta_str}{pct_suffix})"


def generate_change_summary(
    price_changes: Iterable[Mapping[str, Any]],
    *,
    sentiment_summary: Mapping[str, Any] | None = None,
    window_days: int | None = 7,
    now_utc: datetime | None = None,
    llm_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Generate a deterministic (or ``llm_fn``-backed) summary of recent changes."""
    if window_days is not None and (
        isinstance(window_days, bool) or not isinstance(window_days, int) or window_days <= 0
    ):
        raise ValueError("window_days must be a positive integer or None.")

    if now_utc is None:
        current_utc = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        current_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        current_utc = now_utc.astimezone(timezone.utc)

    cutoff = (
        current_utc - timedelta(days=window_days) if window_days is not None else None
    )
    upper_bound = current_utc + timedelta(minutes=5)

    kept_rows: list[Mapping[str, Any]] = []
    excluded_count = 0
    for row in price_changes:
        if not isinstance(row, Mapping):
            continue
        if cutoff is not None:
            ts = _parse_iso_utc(row.get("latest_captured_at"))
            if ts is None or ts < cutoff or ts > upper_bound:
                excluded_count += 1
                continue
        kept_rows.append(row)

    drops_count = 0
    increases_count = 0
    unchanged_count = 0
    mismatched_count = 0
    drop_entries: list[dict[str, Any]] = []
    increase_entries: list[dict[str, Any]] = []
    currency_stats: dict[str, dict[str, Any]] = {}

    for row in kept_rows:
        prev_cur = _normalize_currency(row.get("previous_currency"))
        latest_cur = _normalize_currency(row.get("latest_currency"))
        if prev_cur != latest_cur:
            mismatched_count += 1
            continue

        cur_key = latest_cur or "UNKNOWN"
        bucket = currency_stats.setdefault(
            cur_key,
            {"pairs": 0, "drops": 0, "increases": 0, "unchanged": 0, "_deltas": []},
        )
        bucket["pairs"] += 1

        delta = _safe_float(row.get("delta"))
        if delta is None:
            continue

        bucket["_deltas"].append(delta)
        prev_price = _safe_float(row.get("previous_price"))
        latest_price = _safe_float(row.get("latest_price"))
        pct_change = _safe_float(row.get("pct_change"))

        if delta < 0:
            drops_count += 1
            bucket["drops"] += 1
            drop_entries.append(
                _build_movers_entry(
                    row,
                    currency=latest_cur,
                    previous_price=prev_price,
                    latest_price=latest_price,
                    delta=delta,
                    pct_change=pct_change,
                )
            )
        elif delta > 0:
            increases_count += 1
            bucket["increases"] += 1
            increase_entries.append(
                _build_movers_entry(
                    row,
                    currency=latest_cur,
                    previous_price=prev_price,
                    latest_price=latest_price,
                    delta=delta,
                    pct_change=pct_change,
                )
            )
        else:
            unchanged_count += 1
            bucket["unchanged"] += 1

    currency_breakdown: dict[str, dict[str, Any]] = {}
    for cur_key in sorted(currency_stats):
        bucket = currency_stats[cur_key]
        deltas = bucket["_deltas"]
        avg_delta = round(sum(deltas) / len(deltas), 2) if deltas else None
        currency_breakdown[cur_key] = {
            "pairs": bucket["pairs"],
            "drops": bucket["drops"],
            "increases": bucket["increases"],
            "unchanged": bucket["unchanged"],
            "avg_delta": avg_delta,
        }

    top_drops = sorted(
        drop_entries,
        key=lambda item: (item["delta"], str(item["title"])),
    )[:3]
    top_increases = sorted(
        increase_entries,
        key=lambda item: (-item["delta"], str(item["title"])),
    )[:3]

    window_header = (
        f"In the last {window_days} days"
        if window_days is not None
        else "Across all recorded history"
    )
    valid_sentiment = (
        dict(sentiment_summary) if isinstance(sentiment_summary, Mapping) else None
    )
    sentiment_total = (
        int(valid_sentiment.get("total", 0))
        if valid_sentiment is not None
        and not isinstance(valid_sentiment.get("total", 0), bool)
        and isinstance(valid_sentiment.get("total", 0), (int, float))
        else 0
    )

    lines: list[str] = [f"**{window_header}:**"]
    if not kept_rows:
        lines.append(
            "No two-snapshot price comparison pairs are available in this window yet. "
            "Run a second scrape to track price changes."
        )
    else:
        counts_line = (
            f"Tracked {len(kept_rows)} comparison pair(s): "
            f"{drops_count} drop(s), {increases_count} increase(s), {unchanged_count} unchanged."
        )
        if mismatched_count:
            counts_line += f" Skipped {mismatched_count} mismatched-currency pair(s)."
        lines.append(counts_line)

        if top_drops:
            lines.append("")
            lines.append("**Top price drops:**")
            lines.extend(_format_mover_bullet(entry) for entry in top_drops)

        if top_increases:
            lines.append("")
            lines.append("**Top price increases:**")
            lines.extend(_format_mover_bullet(entry) for entry in top_increases)

    if valid_sentiment is not None and sentiment_total > 0:
        pos = valid_sentiment.get("positive", 0)
        neu = valid_sentiment.get("neutral", 0)
        neg = valid_sentiment.get("negative", 0)
        overall = valid_sentiment.get("overall_label", "neutral")
        avg_score = _safe_float(valid_sentiment.get("average_score")) or 0.0
        lines.append("")
        lines.append(
            f"**Review sentiment ({sentiment_total} review(s)):** "
            f"{pos} positive, {neu} neutral, {neg} negative "
            f"(overall: {overall}, average score: {avg_score:+.4f})."
        )

    template_text = "\n".join(lines)

    prompt_parts = [
        f"Summarize competitor price and review changes ({window_header}).",
        f"Stats: pairs={len(kept_rows)}, drops={drops_count}, increases={increases_count}, "
        f"unchanged={unchanged_count}, mismatched_currency={mismatched_count}.",
    ]
    if top_drops:
        prompt_parts.append("Top drops: " + "; ".join(_format_mover_bullet(e) for e in top_drops))
    if top_increases:
        prompt_parts.append(
            "Top increases: " + "; ".join(_format_mover_bullet(e) for e in top_increases)
        )
    if valid_sentiment is not None and sentiment_total > 0:
        prompt_parts.append(
            f"Reviews: total={sentiment_total}, positive={valid_sentiment.get('positive', 0)}, "
            f"neutral={valid_sentiment.get('neutral', 0)}, negative={valid_sentiment.get('negative', 0)}, "
            f"overall={valid_sentiment.get('overall_label', 'neutral')}, "
            f"avg_score={(_safe_float(valid_sentiment.get('average_score')) or 0.0):+.4f}."
        )
    prompt = "\n".join(prompt_parts)

    mode = "template"
    summary_text = template_text
    warning: str | None = None

    if llm_fn is not None:
        try:
            llm_output = llm_fn(prompt)
            if isinstance(llm_output, str) and llm_output.strip():
                mode = "llm"
                summary_text = llm_output.strip()
            else:
                mode = "template-fallback"
                warning = "llm_fn returned empty or non-string output; fell back to template."
        except Exception as exc:
            mode = "template-fallback"
            raw_err = _redact_text(str(exc)) or exc.__class__.__name__
            warning = f"llm_fn failed; fell back to template: {raw_err}"

    result: dict[str, Any] = {
        "mode": mode,
        "window_days": window_days,
        "generated_at": current_utc.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "summary_text": summary_text,
        "stats": {
            "total_pairs": len(kept_rows),
            "excluded_outside_window": excluded_count,
            "changed_count": drops_count + increases_count,
            "drops_count": drops_count,
            "increases_count": increases_count,
            "unchanged_count": unchanged_count,
            "mismatched_currency_count": mismatched_count,
        },
        "top_drops": top_drops,
        "top_increases": top_increases,
        "currency_breakdown": currency_breakdown,
        "sentiment_summary": valid_sentiment,
        "prompt_used_chars": len(prompt),
    }
    if warning is not None:
        result["warning"] = warning
    return result


def evaluate_predictions(labeled_samples: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Evaluate ``analyze_sentiment`` against labeled ``{text, expected_label}`` samples."""
    samples = list(labeled_samples)
    if not samples:
        raise ValueError("labeled_samples must contain at least one sample.")

    confusion_matrix: dict[str, dict[str, int]] = {
        expected: {predicted: 0 for predicted in VALID_LABELS}
        for expected in VALID_LABELS
    }
    correct = 0
    misclassified: list[dict[str, Any]] = []

    for idx, sample in enumerate(samples):
        if not isinstance(sample, Mapping):
            raise ValueError(f"Sample at index {idx} must be a mapping.")
        expected = sample.get("expected_label")
        if expected not in VALID_LABELS:
            raise ValueError(
                f"Sample at index {idx} has invalid expected_label: {expected!r}"
            )
        text = sample.get("text")
        prediction = analyze_sentiment(text)
        predicted = prediction["label"]
        confusion_matrix[expected][predicted] += 1
        if predicted == expected:
            correct += 1
        else:
            misclassified.append(
                {
                    "text": text,
                    "expected_label": expected,
                    "predicted_label": predicted,
                    "score": prediction["score"],
                }
            )

    total = len(samples)
    per_class: dict[str, dict[str, Any]] = {}
    for label in VALID_LABELS:
        tp = confusion_matrix[label][label]
        fp = sum(confusion_matrix[exp][label] for exp in VALID_LABELS if exp != label)
        fn = sum(confusion_matrix[label][pred] for pred in VALID_LABELS if pred != label)
        precision = (tp / (tp + fp)) if (tp + fp) else 0.0
        recall = (tp / (tp + fn)) if (tp + fn) else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        per_class[label] = {
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "support": tp + fn,
        }

    return {
        "model": MODEL_NAME,
        "total": total,
        "correct": correct,
        "accuracy": round(correct / total, 4),
        "per_class": per_class,
        "confusion_matrix": confusion_matrix,
        "misclassified": misclassified,
    }


def _read_json_list(path: str | None) -> list[Any]:
    """Read and validate a top-level JSON list from a UTF-8-sig file or stdin."""
    if path is not None:
        raw_text = Path(path).read_text(encoding="utf-8-sig")
    else:
        raw_text = sys.stdin.read()
    payload = json.loads(raw_text)
    if not isinstance(payload, list):
        raise ValueError("Input JSON must be a top-level list of records.")
    return payload


def _db_file_missing(db_path: str) -> bool:
    """Return True when ``db_path`` points to a local filesystem file that does not exist."""
    if db_path == ":memory:" or db_path.startswith("file:"):
        return False
    return not Path(db_path).expanduser().is_file()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for scoring reviews, evaluating fixtures, and summarizing changes."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    default_db_path = os.getenv("DB_PATH") or str(DEFAULT_DB_PATH)

    parser = argparse.ArgumentParser(
        description="Analyze review sentiment and generate deterministic change summaries."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    score_text_parser = subparsers.add_parser(
        "score-text",
        help="Score a single review text string and print JSON.",
    )
    score_text_parser.add_argument("text", help="Review text to score.")

    score_reviews_parser = subparsers.add_parser(
        "score-reviews",
        help="Score a JSON list of review dicts/strings from a file or stdin.",
    )
    score_reviews_parser.add_argument(
        "--input",
        "-i",
        help="Path to a UTF-8 JSON list of reviews (default: stdin).",
    )

    eval_parser = subparsers.add_parser(
        "evaluate",
        help="Evaluate lexicon-v1 accuracy against a labeled JSON fixture.",
    )
    eval_parser.add_argument(
        "--input",
        "-i",
        required=True,
        help="Path to a UTF-8 JSON list with text and expected_label fields.",
    )

    summarize_parser = subparsers.add_parser(
        "summarize",
        help="Generate a price and review change summary from an existing SQLite DB.",
    )
    summarize_parser.add_argument(
        "--db-path",
        default=default_db_path,
        help="SQLite database path (default: DB_PATH env var or data/not_alone.db).",
    )
    summarize_parser.add_argument(
        "--country",
        "-c",
        help="Optional country code filter for price changes.",
    )
    summarize_parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Lookback window in days (0 for all time; default: 7).",
    )
    summarize_parser.add_argument(
        "--all-time",
        action="store_true",
        help="Summarize all recorded price change pairs regardless of age.",
    )
    summarize_parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json).",
    )

    args = parser.parse_args(argv)

    try:
        if args.command == "score-text":
            print(json.dumps(analyze_sentiment(args.text), ensure_ascii=False, indent=2))
            return 0

        if args.command == "score-reviews":
            payload = _read_json_list(args.input)
            scored = score_reviews(payload)
            summary = summarize_sentiments(scored)
            print(
                f"Input reviews: {len(payload)} | Scored reviews: {len(scored)} | "
                f"Overall: {summary['overall_label']}",
                file=sys.stderr,
            )
            print(
                json.dumps(
                    {"summary": summary, "reviews": scored},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if args.command == "evaluate":
            payload = _read_json_list(args.input)
            report = evaluate_predictions(payload)
            print(
                f"Accuracy: {report['accuracy'] * 100:.1f}% "
                f"({report['correct']}/{report['total']})",
                file=sys.stderr,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.command == "summarize":
            if _db_file_missing(args.db_path):
                print(f"Database file not found: {args.db_path}", file=sys.stderr)
                return 1
            if args.days < 0:
                raise ValueError("--days must be >= 0 (use 0 or --all-time for all history).")
            window_days: int | None = None if (args.all_time or args.days == 0) else args.days

            from db.database import get_connection, get_price_changes

            with contextlib.closing(get_connection(args.db_path)) as conn:
                tables = {
                    str(row["name"])
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                if not {"products", "price_snapshots"}.issubset(tables):
                    print(
                        f"Database is missing required schema tables: {args.db_path}",
                        file=sys.stderr,
                    )
                    return 1

                changes = get_price_changes(conn, country=args.country)
                sentiment_summary: dict[str, Any] | None = None
                if "reviews" in tables:
                    review_rows = conn.execute(
                        """
                        SELECT reviewer, rating, text, reviewed_at,
                               sentiment_label, sentiment_score
                        FROM reviews
                        """
                    ).fetchall()
                    if review_rows:
                        sentiment_summary = summarize_sentiments(
                            [dict(row) for row in review_rows]
                        )

            result = generate_change_summary(
                changes,
                sentiment_summary=sentiment_summary,
                window_days=window_days,
            )
            if args.format == "text":
                print(result["summary_text"])
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        print(f"Unsupported command: {args.command}", file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError, ValueError, sqlite3.Error) as exc:
        print(f"Sentiment command failed: {_redact_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
