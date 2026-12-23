"""Sentiment analysis helpers for customer review text."""

from __future__ import annotations

from typing import Any


def analyze_sentiment(text: str) -> dict[str, Any]:
    """Compute a sentiment label and score for a single review string.

    Args:
        text: Cleaned review text to evaluate.

    Returns:
        Dictionary containing sentiment details (e.g., ``label`` and ``score``).
    """
    # TODO: Choose a lightweight sentiment approach (rule-based lexicon or library).
    # TODO: Score ``text`` and map it to "positive", "neutral", or "negative".
    raise NotImplementedError("TODO: Implement analyze_sentiment")


def summarize_sentiments(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate sentiment scores across a collection of reviews.

    Args:
        reviews: List of review dicts (with or without precomputed sentiment scores).

    Returns:
        Summary dictionary (e.g., average score, counts by label, total reviews).
    """
    # TODO: Analyze any reviews missing sentiment fields using analyze_sentiment.
    # TODO: Aggregate counts and averages across positive/neutral/negative labels.
    raise NotImplementedError("TODO: Implement summarize_sentiments")
