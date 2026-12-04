import json

import pytest
from boto3.dynamodb.conditions import Attr

from common.elo import calculate_new_mmr
from common.ranks import get_rank_tier
from conftest import sqs_record, ticket_for
from handlers import get_leaderboard, matchmaker_worker, submit_match_result


def _submit(match_id, body):
    raw = body if isinstance(body, str) else json.dumps(body)
    resp = submit_match_result.lambda_handler({"pathParameters": {"matchId": match_id}, "body": raw}, None)
    return resp["statusCode"], json.loads(resp["body"])


def _profile(table, player_id):
    return table.get_item(Key={"PK": f"PLAYER#{player_id}", "SK": "PROFILE"})["Item"]


def _leaderboard(region):
    resp = get_leaderboard.lambda_handler({"queryStringParameters": {"region": region}}, None)
    return [p["username"] for p in json.loads(resp["body"])["leaderboard"]]


@pytest.fixture
def match(make_player, table):
    """Four NA players matched by the real worker.

    Sorted 1190, 1200, 1290, 1330 -> teamA = Low (1190) & Top (1330), teamB = Gold (1200) & High (1290).
    """
    players = {name: make_player(name, "NA", mmr) for name, mmr in [("Low", 1190), ("Gold", 1200), ("High", 1290), ("Top", 1330)]}
    records = [sqs_record(ticket_for(p), message_id=name) for name, p in players.items()]
    assert matchmaker_worker.lambda_handler({"Records": records}, None) == {"batchItemFailures": []}
    (item,) = table.scan(FilterExpression=Attr("PK").begins_with("MATCH#"))["Items"]
    return {"matchId": item["matchId"], "players": players, "item": item}


def test_submit_result_updates_players_match_and_leaderboard(match, table):
    players = match["players"]
    ids = {name: p["playerId"] for name, p in players.items()}
    assert _leaderboard("NA") == ["Top", "High", "Gold", "Low"]
    assert get_rank_tier(1190) == "Silver" and get_rank_tier(1200) == "Gold"

    status, body = _submit(match["matchId"], {"winningTeam": "teamA"})

    assert status == 200
    expected_a, expected_b = calculate_new_mmr([1190, 1330], [1200, 1290], "teamA")
    expected = dict(zip(["Low", "Top", "Gold", "High"], expected_a + expected_b))

    # Response summary
    assert body["matchId"] == match["matchId"]
    assert body["status"] == "COMPLETED"
    assert body["winningTeam"] == "teamA"
    assert body["region"] == "NA"
    assert body["completedAtUtc"].endswith("Z")
    summary = {p["username"]: p for p in body["teamA"] + body["teamB"]}
    assert {p["username"] for p in body["teamA"]} == {"Low", "Top"}
    for name, new_mmr in expected.items():
        assert summary[name]["mmr"] == new_mmr
        assert summary[name]["previousMmr"] == players[name]["mmr"]
        assert summary[name]["mmrChange"] == new_mmr - players[name]["mmr"]
        assert summary[name]["rankTier"] == get_rank_tier(new_mmr)

    # All 4 profiles updated in DynamoDB
    for name, new_mmr in expected.items():
        item = _profile(table, ids[name])
        assert item["mmr"] == new_mmr
        assert item["rankTier"] == get_rank_tier(new_mmr)
    assert expected["Low"] > 1190 and expected["Top"] > 1330
    assert expected["Gold"] < 1200 and expected["High"] < 1290
    # Winners and losers crossed the Silver/Gold line in opposite directions.
    assert _profile(table, ids["Low"])["rankTier"] == "Gold"
    assert _profile(table, ids["Gold"])["rankTier"] == "Silver"

    # Match record completed
    item = table.get_item(Key={"PK": f"MATCH#{match['matchId']}", "SK": "METADATA"})["Item"]
    assert item["status"] == "COMPLETED"
    assert item["winningTeam"] == "teamA"
    assert item["completedAtUtc"] == body["completedAtUtc"]

    # Leaderboard (GSI on mmr) reflects the new order: Low has overtaken Gold.
    assert _leaderboard("NA") == ["Top", "High", "Low", "Gold"]


def test_submit_result_twice_returns_409_and_changes_nothing(match, table):
    first_status, _ = _submit(match["matchId"], {"winningTeam": "teamB"})
    after_first = {pid: _profile(table, p["playerId"])["mmr"] for pid, p in match["players"].items()}

    status, body = _submit(match["matchId"], {"winningTeam": "teamA"})

    assert first_status == 200
    assert status == 409
    assert body == {"error": "Match already completed"}
    assert {pid: _profile(table, p["playerId"])["mmr"] for pid, p in match["players"].items()} == after_first
    item = table.get_item(Key={"PK": f"MATCH#{match['matchId']}", "SK": "METADATA"})["Item"]
    assert item["winningTeam"] == "teamB"


def test_concurrent_submission_loses_race_with_409(match, table, monkeypatch):
    """Another request completes the match between our read and our write."""
    original = submit_match_result._load_profiles

    def racing_load(tbl, player_ids):
        profiles = original(tbl, player_ids)
        tbl.update_item(
            Key={"PK": f"MATCH#{match['matchId']}", "SK": "METADATA"},
            UpdateExpression="SET #s = :c",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": "COMPLETED"},
        )
        return profiles

    monkeypatch.setattr(submit_match_result, "_load_profiles", racing_load)
    before = {name: _profile(table, p["playerId"])["mmr"] for name, p in match["players"].items()}

    status, body = _submit(match["matchId"], {"winningTeam": "teamA"})

    assert status == 409
    assert body == {"error": "Match already completed"}
    assert {name: _profile(table, p["playerId"])["mmr"] for name, p in match["players"].items()} == before


def test_unknown_match_returns_404(table):
    status, body = _submit("no-such-match", {"winningTeam": "teamA"})

    assert status == 404
    assert "error" in body


@pytest.mark.parametrize("payload", [{}, {"winningTeam": "teamC"}, {"winningTeam": None}, "not json", "[]"])
def test_invalid_winning_team_returns_400(match, payload, table):
    status, body = _submit(match["matchId"], payload)

    assert status == 400
    assert "error" in body
    item = table.get_item(Key={"PK": f"MATCH#{match['matchId']}", "SK": "METADATA"})["Item"]
    assert item["status"] == "IN_PROGRESS"


def test_missing_match_id_returns_400(table):
    resp = submit_match_result.lambda_handler({"pathParameters": None, "body": json.dumps({"winningTeam": "teamA"})}, None)

    assert resp["statusCode"] == 400
