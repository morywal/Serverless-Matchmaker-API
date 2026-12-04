"""SQS-triggered matchmaking worker.

Groups the tickets in a batch by region, sorts each region by MMR and slides a
window of MATCH_SIZE tickets across it. A window whose MMR spread is within
MMR_TOLERANCE becomes a match. Tickets that could not be matched are returned
as batchItemFailures so SQS redelivers them (after the visibility timeout)
when more players may have queued; matched tickets are deleted by SQS.
Malformed tickets are logged and dropped so a poison message never loops.
"""

import json
import logging
import os
import uuid
from collections import defaultdict

import boto3

from common.constants import (
    DEFAULT_MATCH_SIZE,
    DEFAULT_MMR_TOLERANCE,
    MATCH_PK_PREFIX,
    MATCH_SK,
    MATCH_STATUS_IN_PROGRESS,
    VALID_REGIONS,
)
from common.timeutil import utc_now_iso

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_table = None


def _get_table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _table


def _settings():
    match_size = int(os.environ.get("MATCH_SIZE", DEFAULT_MATCH_SIZE))
    tolerance = int(os.environ.get("MMR_TOLERANCE", DEFAULT_MMR_TOLERANCE))
    if match_size < 2 or match_size % 2:
        raise ValueError("MATCH_SIZE must be an even number >= 2")
    if tolerance < 0:
        raise ValueError("MMR_TOLERANCE must be >= 0")
    return match_size, tolerance


def parse_ticket(record: dict):
    """Return a ticket dict, or None if the record is malformed."""
    try:
        ticket = json.loads(record["body"])
    except (KeyError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(ticket, dict):
        return None
    player_id = ticket.get("playerId")
    region = ticket.get("region")
    mmr = ticket.get("mmr")
    if not isinstance(player_id, str) or not player_id:
        return None
    if region not in VALID_REGIONS:
        return None
    if isinstance(mmr, bool) or not isinstance(mmr, int) or mmr < 0:
        return None
    return {
        "messageId": record["messageId"],
        "playerId": player_id,
        "username": ticket.get("username"),
        "region": region,
        "mmr": mmr,
        "queuedAtUtc": ticket.get("queuedAtUtc") or "",
    }


def balance_teams(window: list) -> tuple[list, list]:
    """Snake-draft an MMR-sorted window into two teams (A B B A A B B A ...).

    For 4 players that is indices 0 & 3 vs 1 & 2.
    """
    team_a, team_b = [], []
    for i, ticket in enumerate(window):
        (team_a if i % 4 in (0, 3) else team_b).append(ticket)
    return team_a, team_b


def find_matches(tickets: list, match_size: int, tolerance: int) -> tuple[list, list]:
    """Return (windows, unmatched) for one region's tickets."""
    tickets = sorted(tickets, key=lambda t: (t["mmr"], t["queuedAtUtc"]))
    windows, unmatched = [], []
    i = 0
    while i + match_size <= len(tickets):
        window = tickets[i : i + match_size]
        if window[-1]["mmr"] - window[0]["mmr"] <= tolerance:
            windows.append(window)
            i += match_size
        else:
            unmatched.append(tickets[i])
            i += 1
    unmatched.extend(tickets[i:])
    return windows, unmatched


def _player_summary(ticket: dict) -> dict:
    return {"playerId": ticket["playerId"], "username": ticket["username"], "mmr": ticket["mmr"]}


def _write_match(region: str, window: list) -> str:
    team_a, team_b = balance_teams(window)
    match_id = str(uuid.uuid4())
    _get_table().put_item(
        Item={
            "PK": f"{MATCH_PK_PREFIX}{match_id}",
            "SK": MATCH_SK,
            "matchId": match_id,
            "region": region,
            "teamA": [_player_summary(t) for t in team_a],
            "teamB": [_player_summary(t) for t in team_b],
            "status": MATCH_STATUS_IN_PROGRESS,
            "createdAtUtc": utc_now_iso(),
        },
        ConditionExpression="attribute_not_exists(PK)",
    )
    return match_id


def lambda_handler(event, context):
    match_size, tolerance = _settings()

    by_region = defaultdict(list)
    seen_players = set()
    for record in event.get("Records", []):
        ticket = parse_ticket(record)
        if ticket is None:
            logger.error("Discarding malformed ticket %s: %r", record.get("messageId"), record.get("body"))
            continue
        if ticket["playerId"] in seen_players:
            # A player queued twice in one batch: keep one ticket, drop the copy.
            logger.warning("Discarding duplicate ticket %s for player %s", ticket["messageId"], ticket["playerId"])
            continue
        seen_players.add(ticket["playerId"])
        by_region[ticket["region"]].append(ticket)

    failures = []
    for region, tickets in by_region.items():
        windows, unmatched = find_matches(tickets, match_size, tolerance)
        for window in windows:
            try:
                match_id = _write_match(region, window)
                logger.info("Created match %s in %s with %s", match_id, region, [t["playerId"] for t in window])
            except Exception:
                logger.exception("Failed to write match in %s; retrying its tickets", region)
                unmatched.extend(window)
        failures.extend({"itemIdentifier": t["messageId"]} for t in unmatched)

    return {"batchItemFailures": failures}
