"""Content helpers — deduplication, reading-time estimation, feature detection."""

from __future__ import annotations

import hashlib
import math
import random
from collections import deque


class ContentDeduplicator:
    """Detect repeated content in infinite-scroll pages.

    Uses a sliding window of content hashes. A hash is flagged as a
    duplicate cycle only when it appears ≥3 times in the last N entries,
    which avoids false-positives on real pages where footers, CTAs, or
    section headers naturally recur within a few viewport hops.
    """

    def __init__(self, max_history: int = 50, threshold: int = 3):
        self.seen_hashes: deque[str] = deque(maxlen=max_history)
        self.threshold = threshold

    def is_duplicate_cycle(self, content_hash: str) -> bool:
        """Return True if content_hash appears ≥threshold times in recent history."""
        count = self.seen_hashes.count(content_hash)
        self.seen_hashes.append(content_hash)
        # Check AFTER appending so the new occurrence is included
        return count + 1 >= self.threshold


def _content_hash(text: str) -> str:
    """Deterministic content hash (truncated SHA-256)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def estimate_reading_time(
    text_content: str, viewport_height: float = 0, wpm: float = 238
) -> float:
    """Estimate reading time from content complexity.

    Uses Log-Normal distribution (μ=log(base_time), σ=0.4) for high
    human-likeness. Default human reading speed is ~238 wpm, but should
    be sampled per-persona (~N(220, 40), clamped to [175, 320]).

    When viewport_height > 0, we estimate how many words are visible
    on screen and only count those — humans don't read text that's
    scrolled off-screen.
    """
    words = text_content.split()
    if not words:
        return 0.5

    # 1. If viewport_height is provided, estimate visible word count.
    #    Rough heuristic: ~14px per line, ~12 words per line at 16px font.
    if viewport_height > 0:
        visible_lines = viewport_height / 14.0
        words_per_line = 12
        visible_words = int(visible_lines * words_per_line)
        visible_words = max(visible_words, 10)  # at least a few words
        words = words[:visible_words]

    # 2. Base time from word count (persona wpm, default 238)
    base_wpm = wpm

    # 3. Complexity adjustment
    #    Average word length > 8 chars indicates high complexity
    average_word_length = sum(len(word) for word in words) / len(words)
    complexity_factor = max(1.0, average_word_length / 5.2)

    # Adjusted base time
    base_time_seconds = (len(words) / base_wpm) * 60 * complexity_factor

    # 4. Log-Normal variance
    mu = math.log(base_time_seconds if base_time_seconds > 0 else 0.5)
    reading_time = random.lognormvariate(mu, 0.4)

    return max(0.5, min(reading_time, 15.0))


async def detect_content_features(page) -> list[dict]:
    """Detect content structure (paragraphs, headings, images) via JS."""
    return await page.evaluate("""() => {
        const features = [];
        document.querySelectorAll('p, h1, h2, h3, img').forEach(el => {
            features.push({ offsetTop: el.offsetTop, type: el.tagName.toLowerCase() });
        });
        return features;
    }""")
