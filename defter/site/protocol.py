"""Read the private supplement, medication, and cycle protocol ledger."""

import json
from pathlib import Path

PROTOCOL_JSON = Path("notes/personal/fitness/protocol.json")


def empty() -> dict:
    return {
        "updated": "",
        "phase": None,
        "daily_active": [],
        "cycle_compounds": [],
        "inventory": [],
        "reactive_ancillaries": [],
        "hard_exclusions": [],
    }


def read(vault: Path) -> dict:
    path = vault / PROTOCOL_JSON
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty()
    if not isinstance(raw, dict):
        raise ValueError("invalid protocol.json")
    return {
        "updated": raw.get("updated", ""),
        "phase": raw.get("phase"),
        "daily_active": raw.get("daily_active") or [],
        "cycle_compounds": raw.get("cycle_compounds") or [],
        "inventory": raw.get("inventory") or [],
        "reactive_ancillaries": raw.get("reactive_ancillaries") or [],
        "hard_exclusions": raw.get("hard_exclusions") or [],
    }
