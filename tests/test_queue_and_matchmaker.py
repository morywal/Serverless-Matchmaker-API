import json

import pytest
from boto3.dynamodb.conditions import Attr

from conftest import sqs_record, ticket_for
from handlers import join_queue, matchmaker_worker


def _join(body):
    raw = body if isinstance(body, str) or body is None else json.dumps(body)
    resp = join_queue.lambda_handler({"body": raw}, None)
    return resp["statusCode"], json.loads(resp["body"])


def _matches(table):
    return table.scan(FilterExpression=Attr("PK").begins_with("MATCH#"))["Items"]


def _run_worker(records):
    return matchmaker_worker.lambda_handler({"Records": records}, None)


def _failed_ids(result):
    return sorted(f["itemIdentifier"] for f in result["batchItemFailures"])


# ---------- POST /queue/join ----------


def test_join_queue_enqueues_valid_player(make_player, queue_url, sqs):
    player = make_player("TenZ", "NA", 1200)

    status, body = _join({"playerId": player["playerId"]})

    assert status == 202
    assert body == {"status": "QUEUED", "playerId": player["playerId"], "region": "NA", "mmr": 1200}

    messages = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10)["Messages"]
    assert len(messages) == 1
    ticket = json.loads(messages[0]["Body"])
    assert ticket["playerId"] == player["playerId"]
    assert ticket["username"] == "TenZ"
    assert ticket["region"] == "NA"
    assert ticket["mmr"] == 1200
    assert ticket["queuedAtUtc"].endswith("Z")


def test_join_queue_unknown_player_returns_404(table, queue_url, sqs):
    status, body = _join({"playerId": "does-not-exist"})

    assert status == 404
    assert "error" in body
    assert "Messages" not in sqs.receive_message(QueueUrl=queue_url)


@pytest.mark.parametrize("payload", [{}, {"playerId": ""}, {"playerId": 123}, None, "not json", "[]"])
def test_join_queue_bad_input_returns_400(table, queue_url, sqs, payload):
    status, body = _join(payload)

    assert status == 400
    assert "error" in body
    assert "Messages" not in sqs.receive_message(QueueUrl=queue_url)


# ---------- MatchmakerWorkerFunction ----------


def test_worker_forms_balanced_2v2_in_na(make_player, table):
    players = [make_player(f"P{mmr}", "NA", mmr) for mmr in (1150, 1000, 1100, 1050)]
    records = [sqs_record(ticket_for(p), message_id=f"m{i}") for i, p in enumerate(players)]

    result = _run_worker(records)

    assert result == {"batchItemFailures": []}
    matches = _matches(table)
    assert len(matches) == 1
    match = matches[0]
    assert match["PK"] == f"MATCH#{match['matchId']}"
    assert match["SK"] == "METADATA"
    assert match["region"] == "NA"
    assert match["status"] == "IN_PROGRESS"
    assert match["createdAtUtc"].endswith("Z")
    # Sorted 1000, 1050, 1100, 1150 -> indices 0 & 3 vs 1 & 2.
    assert sorted(p["mmr"] for p in match["teamA"]) == [1000, 1150]
    assert sorted(p["mmr"] for p in match["teamB"]) == [1050, 1100]
    team_avg = lambda team: sum(p["mmr"] for p in team) / len(team)  # noqa: E731
    assert team_avg(match["teamA"]) == team_avg(match["teamB"])
    assert {p["playerId"] for p in match["teamA"] + match["teamB"]} == {p["playerId"] for p in players}
    assert {p["username"] for p in match["teamA"]} == {"P1000", "P1150"}


def test_worker_returns_players_in_different_regions_as_failures(make_player, table):
    players = [make_player("Na1", "NA", 1000), make_player("Na2", "NA", 1010), make_player("Eu1", "EU", 1020), make_player("Ap1", "AP", 1030)]
    records = [sqs_record(ticket_for(p), message_id=f"m{i}") for i, p in enumerate(players)]

    result = _run_worker(records)

    assert _failed_ids(result) == ["m0", "m1", "m2", "m3"]
    assert _matches(table) == []


def test_worker_returns_players_outside_mmr_band_as_failures(make_player, table):
    players = [make_player(f"P{mmr}", "NA", mmr) for mmr in (1000, 1050, 1100, 1151)]
    records = [sqs_record(ticket_for(p), message_id=f"m{i}") for i, p in enumerate(players)]

    result = _run_worker(records)

    assert _failed_ids(result) == ["m0", "m1", "m2", "m3"]
    assert _matches(table) == []


def test_worker_matches_in_band_players_and_retries_only_the_outlier(make_player, table):
    mmrs = (500, 1000, 1050, 1100, 1150)
    players = [make_player(f"P{mmr}", "NA", mmr) for mmr in mmrs]
    records = [sqs_record(ticket_for(p), message_id=f"m{mmr}") for mmr, p in zip(mmrs, players)]

    result = _run_worker(records)

    assert _failed_ids(result) == ["m500"]
    assert len(_matches(table)) == 1


def test_worker_forms_one_match_per_region(make_player, table):
    records = []
    for region in ("NA", "EU"):
        for mmr in (2000, 2020, 2040, 2060):
            p = make_player(f"{region}{mmr}", region, mmr)
            records.append(sqs_record(ticket_for(p), message_id=f"{region}-{mmr}"))

    result = _run_worker(records)

    assert result == {"batchItemFailures": []}
    assert sorted(m["region"] for m in _matches(table)) == ["EU", "NA"]


def test_worker_discards_malformed_tickets_without_retrying(make_player, table):
    players = [make_player(f"P{mmr}", "NA", mmr) for mmr in (1000, 1010, 1020, 1030)]
    records = [sqs_record(ticket_for(p), message_id=f"m{i}") for i, p in enumerate(players)]
    records += [
        sqs_record("{not json", message_id="bad-json"),
        sqs_record("[1, 2]", message_id="bad-shape"),
        sqs_record({"playerId": "x", "region": "SA", "mmr": 1000}, message_id="bad-region"),
        sqs_record({"playerId": "x", "region": "NA", "mmr": "1000"}, message_id="bad-mmr"),
        sqs_record({"region": "NA", "mmr": 1000}, message_id="no-player"),
    ]

    result = _run_worker(records)

    assert result == {"batchItemFailures": []}
    assert len(_matches(table)) == 1


def test_worker_never_matches_a_player_against_themselves(make_player, table):
    a, b, c = (make_player(n, "NA", 1000) for n in ("A", "B", "C"))
    records = [
        sqs_record(ticket_for(a), message_id="a1"),
        sqs_record(ticket_for(a), message_id="a2"),
        sqs_record(ticket_for(b), message_id="b"),
        sqs_record(ticket_for(c), message_id="c"),
    ]

    result = _run_worker(records)

    assert _matches(table) == []
    assert _failed_ids(result) == ["a1", "b", "c"]  # the duplicate a2 is dropped


def test_worker_retries_tickets_when_match_write_fails(make_player, table, monkeypatch):
    players = [make_player(f"P{mmr}", "NA", mmr) for mmr in (1000, 1010, 1020, 1030)]
    records = [sqs_record(ticket_for(p), message_id=f"m{i}") for i, p in enumerate(players)]

    def boom(*args, **kwargs):
        raise RuntimeError("DynamoDB unavailable")

    monkeypatch.setattr(matchmaker_worker, "_write_match", boom)
    result = _run_worker(records)

    assert _failed_ids(result) == ["m0", "m1", "m2", "m3"]


def test_join_queue_to_worker_end_to_end(make_player, queue_url, sqs, table):
    players = [make_player(f"P{mmr}", "AP", mmr) for mmr in (1500, 1540, 1580, 1620)]
    for p in players:
        assert _join({"playerId": p["playerId"]})[0] == 202

    messages = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10)["Messages"]
    records = [sqs_record(m["Body"], message_id=m["MessageId"]) for m in messages]
    result = _run_worker(records)

    assert result == {"batchItemFailures": []}
    (match,) = _matches(table)
    assert match["region"] == "AP"
    assert sorted(p["mmr"] for p in match["teamA"]) == [1500, 1620]
