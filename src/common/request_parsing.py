"""Shared parsing for API Gateway HTTP API (payload v2.0) request bodies."""

import base64
import json


def parse_json_body(event: dict) -> dict:
    """Return the request body as a dict, or raise ValueError with a client-facing message."""
    raw = event.get("body")
    if raw is None or raw == "":
        raise ValueError("Request body is required")
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        raise ValueError("Request body must be valid JSON")
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object")
    return body
