"""Content helpers — deduplication, reading-time estimation, feature detection."""

from __future__ import annotations

import math
import random
from collections import deque


class ContentDeduplicator:
    """Detect repeated content in infinite-scroll pages (§6)."""

    def __init__(self, max_history: int = 100):
        self.seen_hashes: deque[str] = deque(maxlen=max_history)

    def is_duplicate_cycle(self, content_hash: str) -> bool:
        is_dup = content_hash in self.seen_hashes
        self.seen_hashes.append(content_hash)
        # Flagged if seen ≥2 times in the last 10 entries
        return list(self.seen_hashes)[-10:].count(content_hash) >= 2


def estimate_reading_time(text_content: str, viewport_height: float = 0) -> float:
    """Estimate reading time from content complexity (§12).
    
    Uses Log-Normal distribution (μ=log(base_time), σ=0.4) for high human-likeness.
    Average human reading speed is ~238 wpm.
    """
    words = text_content.split()
    if not words:
        return 0.5

    # 1. Base time from word count (238 wpm)
    base_wpm = 238
    
    # 2. Complexity adjustment (§12)
    # Average word length > 8 chars indicates high complexity (long scientific/legal words)
    avg_word_length = sum(len(w) for w in words) / len(words)
    complexity_factor = max(1.0, avg_word_length / 5.2) # 5.2 is avg English word length
    
    # Adjusted base time
    base_time_sec = (len(words) / base_wpm) * 60 * complexity_factor

    # 3. Log-Normal variance (§7)
    # Real human reading times are log-normally distributed
    mu = math.log(base_time_sec if base_time_sec > 0 else 0.5)
    reading_time = random.lognormvariate(mu, 0.4)

    return max(0.5, min(reading_time, 15.0))


async def detect_content_features(page) -> list[dict]:
    """Detect content structure (paragraphs, headings, images) via JS (§6)."""
    return await page.evaluate("""() => {
        const features = [];
        document.querySelectorAll('p, h1, h2, h3, img').forEach(el => {
            features.push({ offsetTop: el.offsetTop, type: el.tagName.toLowerCase() });
        });
        return features;
    }""")
