"""Small helpers shared by tests."""

import json
from pathlib import Path
from typing import Any


def incident_records(path: Path) -> list[dict[str, Any]]:
    """Return the raw incident records of a knowledge file in either schema format."""

    document = json.loads(path.read_text(encoding="utf-8"))
    return document["incidents"] if isinstance(document, dict) else document
