"""Writes `backend/openapi.json`, which `make client` turns into the web app's API client."""

import json
from pathlib import Path

from rowbridge.api.app import create_app

OUTPUT = Path(__file__).resolve().parents[1] / "openapi.json"

if __name__ == "__main__":
    OUTPUT.write_text(json.dumps(create_app().openapi(), indent=2) + "\n")
