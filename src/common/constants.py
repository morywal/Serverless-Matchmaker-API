"""Values shared by every handler and the tests."""

VALID_REGIONS = ("NA", "EU", "AP")

# Single-table key layout.
PLAYER_PK_PREFIX = "PLAYER#"
PROFILE_SK = "PROFILE"
MATCH_PK_PREFIX = "MATCH#"
MATCH_SK = "METADATA"

# Match lifecycle.
MATCH_STATUS_IN_PROGRESS = "IN_PROGRESS"
MATCH_STATUS_COMPLETED = "COMPLETED"
TEAM_A = "teamA"
TEAM_B = "teamB"
VALID_TEAMS = (TEAM_A, TEAM_B)

# Matchmaking defaults (overridden by the worker's MATCH_SIZE / MMR_TOLERANCE env vars).
DEFAULT_MATCH_SIZE = 4
DEFAULT_MMR_TOLERANCE = 150

# Elo.
ELO_K_FACTOR = 32
