import pytest

from common.constants import ELO_K_FACTOR
from common.elo import calculate_new_mmr, expected_score


def test_even_match_winners_gain_and_losers_lose_half_k():
    new_a, new_b = calculate_new_mmr([1000, 1000], [1000, 1000], "teamA")

    assert new_a == [1000 + ELO_K_FACTOR // 2] * 2
    assert new_b == [1000 - ELO_K_FACTOR // 2] * 2


def test_team_b_win_is_symmetric():
    new_a, new_b = calculate_new_mmr([1200, 1300], [1250, 1250], "teamB")

    assert all(new < old for new, old in zip(new_a, [1200, 1300]))
    assert all(new > old for new, old in zip(new_b, [1250, 1250]))


def test_upset_win_grants_more_than_expected_win():
    favourite_win_a, _ = calculate_new_mmr([1600, 1600], [1200, 1200], "teamA")
    underdog_win_b, _ = calculate_new_mmr([1200, 1200], [1600, 1600], "teamA")

    expected_gain = favourite_win_a[0] - 1600
    upset_gain = underdog_win_b[0] - 1200
    assert 0 < expected_gain < upset_gain
    assert upset_gain <= ELO_K_FACTOR


def test_uses_team_average_and_gives_every_teammate_the_same_change():
    # Same averages (1100 vs 1100) as an even match, even though the players differ.
    new_a, new_b = calculate_new_mmr([900, 1300], [1050, 1150], "teamA")

    assert [n - o for n, o in zip(new_a, [900, 1300])] == [16, 16]
    assert [n - o for n, o in zip(new_b, [1050, 1150])] == [-16, -16]


def test_mmr_never_drops_below_zero():
    new_a, new_b = calculate_new_mmr([0, 5], [10, 20], "teamB")

    assert new_a == [0, 0]
    assert all(m >= 0 for m in new_a + new_b)


def test_returns_integers():
    new_a, new_b = calculate_new_mmr([1013, 1077], [999, 1101], "teamA")

    assert all(isinstance(m, int) for m in new_a + new_b)


def test_custom_k_factor():
    new_a, new_b = calculate_new_mmr([1000], [1000], "teamA", k_factor=64)

    assert new_a == [1032]
    assert new_b == [968]


def test_expected_score_is_symmetric():
    assert expected_score(1000, 1000) == pytest.approx(0.5)
    assert expected_score(1400, 1000) + expected_score(1000, 1400) == pytest.approx(1.0)
    assert expected_score(1400, 1000) == pytest.approx(10 / 11)


@pytest.mark.parametrize("winner", ["teamC", "", None, "TEAMA"])
def test_invalid_winning_team_raises(winner):
    with pytest.raises(ValueError):
        calculate_new_mmr([1000], [1000], winner)


def test_empty_team_raises():
    with pytest.raises(ValueError):
        calculate_new_mmr([], [1000], "teamA")
