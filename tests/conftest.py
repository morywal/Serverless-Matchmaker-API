import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

# Lambda runs with src/ as the code root, so mirror that for imports.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from handlers import (  # noqa: E402
    create_player,
    get_leaderboard,
    join_queue,
    matchmaker_worker,
    submit_match_result,
)

TABLE_NAME = "MatchmakerTable-test"
QUEUE_NAME = "MatchmakingQueue-test"
DLQ_NAME = "MatchmakingDLQ-test"

HANDLER_MODULES = (create_player, get_leaderboard, join_queue, matchmaker_worker, submit_match_result)


@pytest.fixture(autouse=True)
def aws_env(monkeypatch):
    """Fake credentials so nothing can ever reach a real AWS account."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SECURITY_TOKEN", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("MATCH_SIZE", "4")
    monkeypatch.setenv("MMR_TOLERANCE", "150")


@pytest.fixture(autouse=True)
def reset_handler_clients():
    """Handlers cache boto3 clients at module level; drop them so each test gets fresh moto ones."""
    for module in HANDLER_MODULES:
        for attr in ("_table", "_sqs"):
            if hasattr(module, attr):
                setattr(module, attr, None)
    yield


def create_table():
    """Create the table and LeaderboardIndex exactly as template.yaml defines them."""
    dynamodb = boto3.resource("dynamodb")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "region", "AttributeType": "S"},
            {"AttributeName": "mmr", "AttributeType": "N"},
        ],
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "LeaderboardIndex",
                "KeySchema": [
                    {"AttributeName": "region", "KeyType": "HASH"},
                    {"AttributeName": "mmr", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )


def create_queues():
    """Create MatchmakingQueue with its DLQ redrive exactly as template.yaml defines them. Returns the queue URL."""
    sqs = boto3.client("sqs")
    dlq_url = sqs.create_queue(QueueName=DLQ_NAME, Attributes={"MessageRetentionPeriod": "1209600"})["QueueUrl"]
    dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    return sqs.create_queue(
        QueueName=QUEUE_NAME,
        Attributes={
            "VisibilityTimeout": "180",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"}),
        },
    )["QueueUrl"]


@pytest.fixture
def aws():
    """Everything inside the test talks to moto, never AWS."""
    with mock_aws():
        yield


@pytest.fixture
def table(aws):
    return create_table()


@pytest.fixture
def queue_url(aws, monkeypatch):
    url = create_queues()
    monkeypatch.setenv("QUEUE_URL", url)
    return url


@pytest.fixture
def sqs(aws):
    return boto3.client("sqs")


@pytest.fixture
def make_player(table):
    """Create a player through the real POST /players handler and return its response body."""

    def _make(username, region="NA", mmr=1000):
        resp = create_player.lambda_handler(
            {"body": json.dumps({"username": username, "region": region, "mmr": mmr})}, None
        )
        assert resp["statusCode"] == 201, resp
        return json.loads(resp["body"])

    return _make


def sqs_record(body, message_id=None):
    """Build one SQS event record the way Lambda delivers it to the worker."""
    if not isinstance(body, str):
        body = json.dumps(body)
    return {
        "messageId": message_id or f"msg-{abs(hash(body))}",
        "receiptHandle": "handle",
        "body": body,
        "attributes": {"ApproximateReceiveCount": "1"},
        "messageAttributes": {},
        "eventSource": "aws:sqs",
        "eventSourceARN": f"arn:aws:sqs:us-east-1:123456789012:{QUEUE_NAME}",
        "awsRegion": "us-east-1",
    }


def ticket_for(player, queued_at="2026-12-04T00:00:00Z"):
    """The SQS ticket payload POST /queue/join sends for a player."""
    return {
        "playerId": player["playerId"],
        "username": player["username"],
        "region": player["region"],
        "mmr": player["mmr"],
        "queuedAtUtc": queued_at,
    }
