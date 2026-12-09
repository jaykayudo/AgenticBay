import json
import os
from pathlib import Path

# Provide required settings before any app module is imported
os.environ.setdefault("ORCHESTRATOR_API_KEY", "test-orchestrator-key")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-anthropic-key")
os.environ.setdefault("CMC_API_KEY", "test-cmc-key")
os.environ.setdefault("CMC_KEYLESS", "false")

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> dict:
    """A CoinMarketCap response recorded keyless on 2026-12-09 (listings.json is
    built from the recorded v3 coin object; the anonymous pool was exhausted)."""
    return json.loads((FIXTURES / f"{name}.json").read_text())
