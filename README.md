# Serverless-Matchmaker-API
A matchmaker AWS project based on Valorant's ranking system.

Phase 1: a serverless player + leaderboard API (Python 3.12, AWS SAM, HTTP API, Lambda, DynamoDB).

Phase 2: an SQS matchmaking queue, a batch matchmaker worker, and Elo-rated match results.

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| POST | `/players` | Create a player. Body: `{"username": "TenZ", "region": "NA", "mmr": 1000}` (`mmr` optional, default 1000). Returns 201. |
| GET | `/leaderboard?region=NA&limit=20` | Top players in a region by MMR, highest first. `region` is required (NA, EU, AP); `limit` defaults to 20 and is capped at 100. |
| POST | `/queue/join` | Queue a player for matchmaking. Body: `{"playerId": "..."}`. Returns 202 `{"status": "QUEUED", ...}`, 404 if the player doesn't exist. |
| POST | `/matches/{matchId}/result` | Record a result. Body: `{"winningTeam": "teamA"}` (or `teamB`). Applies Elo to all players and returns 200 with the summary; 404 for an unknown match, 409 if it was already completed. |

Invalid input returns 400 with `{"error": "..."}`.

## Rank tiers

| MMR | Tier |
| --- | --- |
| 0–399 | Iron |
| 400–799 | Bronze |
| 800–1199 | Silver |
| 1200–1599 | Gold |
| 1600–1999 | Platinum |
| 2000–2399 | Diamond |
| 2400–2799 | Ascendant |
| 2800–3199 | Immortal |
| 3200+ | Radiant |

Thresholds live in `src/common/ranks.py`.

## Matchmaking flow

1. `POST /queue/join` looks up the player and sends a ticket `{playerId, username, region, mmr, queuedAtUtc}` to `MatchmakingQueue`.
2. `MatchmakerWorkerFunction` receives up to 10 tickets (5 s batching window), groups them by region, sorts by MMR and slides a window of `MATCH_SIZE` (4, i.e. 2v2) across them. A window whose MMR spread is at most `MMR_TOLERANCE` (150) becomes a match; teams are snake-drafted (indices 0 & 3 vs 1 & 2) so averages stay close.
3. Unmatched tickets are returned as `batchItemFailures`, so SQS redelivers them after the 180 s visibility timeout. After 3 receives a ticket moves to `MatchmakingDLQ`. Malformed tickets are logged and dropped.
4. `POST /matches/{matchId}/result` applies team-average Elo (K=32, floored at 0, see `src/common/elo.py`) and, in one DynamoDB transaction, marks the match `COMPLETED` and updates every player's `mmr` and `rankTier`. The transaction only succeeds if the match is still `IN_PROGRESS`, so duplicate or concurrent submissions get 409.

## Data model

Single DynamoDB table (`MatchmakerTable`, on-demand):

- Player profile: `PK = PLAYER#<playerId>`, `SK = PROFILE`, plus `username`, `region`, `mmr`, `rankTier`, `createdAtUtc`.
- Match: `PK = MATCH#<matchId>`, `SK = METADATA`, plus `region`, `teamA`, `teamB` (lists of `{playerId, username, mmr}`), `status` (`IN_PROGRESS` / `COMPLETED`), `createdAtUtc`, and after a result `winningTeam`, `completedAtUtc`.
- `LeaderboardIndex` GSI: `region` (HASH) + `mmr` (RANGE, Number), projection ALL. The leaderboard is a descending query on this index, never a scan.

## Run the tests

Tests use moto to fake DynamoDB and SQS in memory, so no AWS account or credentials are needed.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

## Deploy

```bash
sam build
sam deploy --guided
```

Stack outputs: `HttpApiUrl`, `MatchmakerTableName`, `MatchmakingQueueUrl` and `MatchmakingDLQUrl`.
