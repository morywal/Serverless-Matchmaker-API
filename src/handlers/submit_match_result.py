"""POST /matches/{matchId}/result: record the winner and apply Elo to every player."""

import logging
import os

import boto3
from botocore.exceptions import ClientError

from common.constants import (
    MATCH_PK_PREFIX,
    MATCH_SK,
    MATCH_STATUS_COMPLETED,
    MATCH_STATUS_IN_PROGRESS,
    PLAYER_PK_PREFIX,
    PROFILE_SK,
    TEAM_A,
    TEAM_B,
    VALID_TEAMS,
)
from common.elo import calculate_new_mmr
from common.ranks import get_rank_tier
from common.request_parsing import parse_json_body
from common.responses import bad_request, conflict, not_found, ok, server_error
from common.timeutil import utc_now_iso

logger = logging.getLogger()
logger.setLevel(logging.INFO)

ALREADY_COMPLETED = "Match already completed"

_table = None


def _get_table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _table


def _match_key(match_id: str) -> dict:
    return {"PK": f"{MATCH_PK_PREFIX}{match_id}", "SK": MATCH_SK}


def _player_key(player_id: str) -> dict:
    return {"PK": f"{PLAYER_PK_PREFIX}{player_id}", "SK": PROFILE_SK}


def _load_profiles(table, player_ids):
    """Return {playerId: profile}; raises LookupError if any profile is missing."""
    profiles = {}
    for player_id in player_ids:
        item = table.get_item(Key=_player_key(player_id), ConsistentRead=True).get("Item")
        if item is None:
            raise LookupError(player_id)
        profiles[player_id] = item
    return profiles


def lambda_handler(event, context):
    match_id = ((event.get("pathParameters") or {}).get("matchId") or "").strip()
    if not match_id:
        return bad_request("matchId path parameter is required")

    try:
        body = parse_json_body(event)
    except ValueError as exc:
        return bad_request(str(exc))
    winning_team = body.get("winningTeam")
    if winning_team not in VALID_TEAMS:
        return bad_request(f"winningTeam must be one of {list(VALID_TEAMS)}")

    table = _get_table()
    try:
        match = table.get_item(Key=_match_key(match_id), ConsistentRead=True).get("Item")
    except Exception:
        logger.exception("Failed to load match %s", match_id)
        return server_error("Could not load match")
    if match is None:
        return not_found(f"Match {match_id} not found")
    if match.get("status") != MATCH_STATUS_IN_PROGRESS:
        return conflict(ALREADY_COMPLETED)

    team_ids = {team: [p["playerId"] for p in match[team]] for team in VALID_TEAMS}

    try:
        profiles = _load_profiles(table, team_ids[TEAM_A] + team_ids[TEAM_B])
    except LookupError as exc:
        logger.error("Match %s references missing player %s", match_id, exc)
        return server_error("A player in this match no longer exists")
    except Exception:
        logger.exception("Failed to load players for match %s", match_id)
        return server_error("Could not load players")

    old_mmrs = {pid: int(profile["mmr"]) for pid, profile in profiles.items()}
    new_a, new_b = calculate_new_mmr(
        [old_mmrs[pid] for pid in team_ids[TEAM_A]],
        [old_mmrs[pid] for pid in team_ids[TEAM_B]],
        winning_team,
    )
    new_mmrs = dict(zip(team_ids[TEAM_A] + team_ids[TEAM_B], new_a + new_b))
    completed_at = utc_now_iso()

    # One transaction: the match flips to COMPLETED only if it is still IN_PROGRESS,
    # and every player's MMR only changes if nobody else changed it since we read it.
    # This makes concurrent/duplicate submissions safe, not just sequential ones.
    transact_items = [
        {
            "Update": {
                "TableName": table.name,
                "Key": _match_key(match_id),
                "UpdateExpression": "SET #status = :completed, winningTeam = :winner, completedAtUtc = :at",
                "ConditionExpression": "#status = :in_progress",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {
                    ":completed": MATCH_STATUS_COMPLETED,
                    ":in_progress": MATCH_STATUS_IN_PROGRESS,
                    ":winner": winning_team,
                    ":at": completed_at,
                },
            }
        }
    ]
    for pid, new_mmr in new_mmrs.items():
        transact_items.append(
            {
                "Update": {
                    "TableName": table.name,
                    "Key": _player_key(pid),
                    "UpdateExpression": "SET mmr = :new, rankTier = :tier",
                    "ConditionExpression": "attribute_exists(PK) AND mmr = :old",
                    "ExpressionAttributeValues": {
                        ":new": new_mmr,
                        ":tier": get_rank_tier(new_mmr),
                        ":old": old_mmrs[pid],
                    },
                }
            }
        )

    try:
        table.meta.client.transact_write_items(TransactItems=transact_items)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "TransactionCanceledException":
            logger.exception("Failed to record result for match %s", match_id)
            return server_error("Could not record match result")
        current = table.get_item(Key=_match_key(match_id), ConsistentRead=True).get("Item") or {}
        if current.get("status") != MATCH_STATUS_IN_PROGRESS:
            return conflict(ALREADY_COMPLETED)
        logger.warning("Result for match %s cancelled by a concurrent player update", match_id)
        return conflict("A player's MMR changed while recording this result; please retry")

    def team_summary(team):
        return [
            {
                "playerId": pid,
                "username": profiles[pid].get("username"),
                "previousMmr": old_mmrs[pid],
                "mmr": new_mmrs[pid],
                "mmrChange": new_mmrs[pid] - old_mmrs[pid],
                "rankTier": get_rank_tier(new_mmrs[pid]),
            }
            for pid in team_ids[team]
        ]

    return ok(
        {
            "matchId": match_id,
            "region": match.get("region"),
            "status": MATCH_STATUS_COMPLETED,
            "winningTeam": winning_team,
            "createdAtUtc": match.get("createdAtUtc"),
            "completedAtUtc": completed_at,
            "teamA": team_summary(TEAM_A),
            "teamB": team_summary(TEAM_B),
        }
    )
