"""POST /queue/join: put a player's matchmaking ticket on the SQS queue."""

import json
import logging
import os

import boto3

from common.constants import PLAYER_PK_PREFIX, PROFILE_SK
from common.request_parsing import parse_json_body
from common.responses import DecimalEncoder, accepted, bad_request, not_found, server_error
from common.timeutil import utc_now_iso

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_table = None
_sqs = None


def _get_table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _table


def _get_sqs():
    global _sqs
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def lambda_handler(event, context):
    try:
        body = parse_json_body(event)
    except ValueError as exc:
        return bad_request(str(exc))

    player_id = body.get("playerId")
    if not isinstance(player_id, str) or not player_id.strip():
        return bad_request("playerId is required and must be a non-empty string")
    player_id = player_id.strip()

    try:
        item = _get_table().get_item(Key={"PK": f"{PLAYER_PK_PREFIX}{player_id}", "SK": PROFILE_SK}).get("Item")
    except Exception:
        logger.exception("Failed to load player %s", player_id)
        return server_error("Could not load player")
    if item is None:
        return not_found(f"Player {player_id} not found")

    mmr = int(item["mmr"])
    ticket = {
        "playerId": player_id,
        "username": item.get("username"),
        "region": item["region"],
        "mmr": mmr,
        "queuedAtUtc": utc_now_iso(),
    }

    try:
        _get_sqs().send_message(QueueUrl=os.environ["QUEUE_URL"], MessageBody=json.dumps(ticket, cls=DecimalEncoder))
    except Exception:
        logger.exception("Failed to enqueue player %s", player_id)
        return server_error("Could not join queue")

    return accepted({"status": "QUEUED", "playerId": player_id, "region": ticket["region"], "mmr": mmr})
