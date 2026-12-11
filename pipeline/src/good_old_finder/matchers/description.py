"""HTML-stripping description similarity verifier (Jaccard + TF/bigram cosine)."""

from __future__ import annotations

import math
import re
from collections import Counter

from bs4 import BeautifulSoup

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")

_STOPWORDS = frozenset(
    {
        "about",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "do",
        "does",
        "each",
        "for",
        "from",
        "get",
        "had",
        "has",
        "have",
        "he",
        "her",
        "here",
        "him",
        "his",
        "how",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "like",
        "more",
        "most",
        "new",
        "no",
        "not",
        "now",
        "of",
        "on",
        "one",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "up",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


def strip_html_and_tokenize(html: str) -> list[str]:
    """Strip HTML tags via BeautifulSoup and return non-stopword alphanumeric tokens."""
    if not html.strip():
        return []
    text = BeautifulSoup(html, "html.parser").get_text(separator=" ").lower()
    return [tok for tok in _TOKEN_RE.findall(text) if tok not in _STOPWORDS]


def _cosine_similarity(counts_a: Counter[str], counts_b: Counter[str]) -> float:
    if not counts_a or not counts_b:
        return 0.0
    common = set(counts_a.keys()) & set(counts_b.keys())
    dot = sum(counts_a[k] * counts_b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in counts_a.values()))
    norm_b = math.sqrt(sum(v * v for v in counts_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _term_features(tokens: list[str]) -> Counter[str]:
    counts: Counter[str] = Counter(tokens)
    for i in range(len(tokens) - 1):
        counts[f"{tokens[i]}_{tokens[i + 1]}"] += 1
    return counts


class DescriptionVerifier:
    """Compares store descriptions using HTML stripping + Jaccard & TF/bigram cosine."""

    name: str = "description"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compute blended Jaccard and TF/bigram cosine similarity of descriptions."""
        gog_tokens = strip_html_and_tokenize(gog.description)
        steam_html = " ".join(
            part
            for part in (
                steam.short_description,
                steam.about_the_game,
                steam.detailed_description,
            )
            if part
        )
        steam_tokens = strip_html_and_tokenize(steam_html)

        if len(gog_tokens) < 3 or len(steam_tokens) < 3:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="insufficient description text",
            )

        gog_set = set(gog_tokens)
        steam_set = set(steam_tokens)
        union = gog_set | steam_set
        jaccard = len(gog_set & steam_set) / len(union) if union else 0.0

        cosine = _cosine_similarity(_term_features(gog_tokens), _term_features(steam_tokens))
        score = max(0.0, min(1.0, 0.35 * jaccard + 0.65 * cosine))
        return VerifierScore(
            name=self.name,
            score=round(score, 4),
            available=True,
            details=f"jaccard={jaccard:.3f}, cosine={cosine:.3f}",
        )
