from dataclasses import dataclass

# Fixed qualification thresholds for E -> SS; SSS is 97.0+ (uncapped)
RANK_TIERS = [
    ("SSS", 97.0, "APEX STANDARD — Uncapped tier. Ranked by total Apex Rating."),
    ("SS", 92.0, "ELITE — Relentless follow-through (92.0 – 96.9)."),
    ("S", 85.0, "MASTERCLASS — High-tier consistency (85.0 – 91.9)."),
    ("A", 75.0, "PROVEN — Strong command over your standards (75.0 – 84.9)."),
    ("B", 65.0, "DISCIPLINED — Steady upward momentum (65.0 – 74.9)."),
    ("C", 50.0, "BUILDING — Foundation taking shape (50.0 – 64.9)."),
    ("D", 35.0, "AWAKENING — Inconsistent, needs focus (35.0 – 49.9)."),
    ("E", 0.0, "INITIATE — Day one of the standard (0.0 – 34.9)."),
]


@dataclass
class EgoMetrics:
    fulfilment_rate: float      # 0 to 100 (Weight: 35%)
    consistency_rate: float     # 0 to 100 (Weight: 25%)
    goal_progress: float        # 0 to 100 (Weight: 25%)
    improvement_delta: float    # 0 to 100 (Weight: 15%)
    streak_days: int = 0        # Unlocks uncapped Apex bonus once base >= 97
    hard_standards_done: int = 0


def calculate_ego_score(metrics: EgoMetrics) -> float:
    """
    Compute EGO Score:
    - Base score scales from 0.0 to 100.0 across the 4 weighted pillars.
    - Once base >= 97.0 (SSS threshold), streak & high-difficulty standards
      add uncapped Apex points so SSS members rank cleanly against each other.
    """
    base_score = (
        (metrics.fulfilment_rate * 0.35)
        + (metrics.consistency_rate * 0.25)
        + (metrics.goal_progress * 0.25)
        + (metrics.improvement_delta * 0.15)
    )
    base_score = min(max(base_score, 0.0), 100.0)

    if base_score >= 97.0:
        apex_bonus = (metrics.streak_days * 0.25) + (metrics.hard_standards_done * 0.4)
        return round(base_score + apex_bonus, 1)

    return round(base_score, 1)


def get_rank_from_score(score: float) -> tuple[str, str]:
    """Return (Rank Badge, Description) for a given EGO score."""
    for tier, threshold, desc in RANK_TIERS:
        if score >= threshold:
            return tier, desc
    return "E", RANK_TIERS[-1][2]


def get_next_rank_info(score: float) -> tuple[str, float]:
    """Return (Next Rank or Status, Points Needed)."""
    if score >= 97.0:
        return "SSS UNCAPPED", 0.0

    for i in range(len(RANK_TIERS) - 1, -1, -1):
        tier, threshold, _ = RANK_TIERS[i]
        if score < threshold:
            return tier, round(threshold - score, 1)
    return "SSS UNCAPPED", 0.0