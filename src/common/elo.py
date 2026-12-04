"""Team Elo rating calculator (pure Python, no AWS dependencies).

Each team is rated by the average MMR of its players. Every player on a team
receives the same rating change, computed from the team's expected score:

    expected_a = 1 / (1 + 10 ** ((avg_b - avg_a) / 400))
    delta_a    = k * (score_a - expected_a)

New MMRs are rounded to integers and floored at 0.
"""

from typing import Sequence

from common.constants import ELO_K_FACTOR, TEAM_A, VALID_TEAMS


def expected_score(team_avg: float, opponent_avg: float) -> float:
    """Probability (0..1) that a team with team_avg beats one with opponent_avg."""
    return 1.0 / (1.0 + 10 ** ((opponent_avg - team_avg) / 400.0))


def calculate_new_mmr(
    team_a_mmrs: Sequence[int],
    team_b_mmrs: Sequence[int],
    winning_team: str,
    k_factor: int = ELO_K_FACTOR,
) -> tuple[list[int], list[int]]:
    """Return (new_team_a_mmrs, new_team_b_mmrs), in the same player order as the inputs."""
    if winning_team not in VALID_TEAMS:
        raise ValueError(f"winning_team must be one of {list(VALID_TEAMS)}")
    if not team_a_mmrs or not team_b_mmrs:
        raise ValueError("both teams need at least one player")

    avg_a = sum(team_a_mmrs) / len(team_a_mmrs)
    avg_b = sum(team_b_mmrs) / len(team_b_mmrs)

    expected_a = expected_score(avg_a, avg_b)
    expected_b = 1.0 - expected_a
    score_a = 1.0 if winning_team == TEAM_A else 0.0
    score_b = 1.0 - score_a

    delta_a = k_factor * (score_a - expected_a)
    delta_b = k_factor * (score_b - expected_b)

    def apply(mmrs, delta):
        return [max(0, int(round(mmr + delta))) for mmr in mmrs]

    return apply(team_a_mmrs, delta_a), apply(team_b_mmrs, delta_b)


__all__ = ["calculate_new_mmr", "expected_score"]
