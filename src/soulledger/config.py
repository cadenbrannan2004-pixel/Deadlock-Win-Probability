import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]

load_dotenv(PROJECT_ROOT / ".env")


def env(name: str, default: str) -> str:
    """Read SOULLEDGER_<name>, falling back to the legacy DLWIN_<name>, then default."""
    return os.getenv(f"SOULLEDGER_{name}") or os.getenv(f"DLWIN_{name}") or default


DATA_LAKE_URL = env("DATA_LAKE_URL", "https://data.deadlock-api.com").rstrip("/")
MANIFEST_URL = f"{DATA_LAKE_URL}/v1/manifest.json"

DATA_DIR = (PROJECT_ROOT / env("DATA_DIR", "data")).resolve()
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
CACHE_DIR = DATA_DIR / "cache"

API_BASE_URL = env("API_URL", "https://api.deadlock-api.com").rstrip("/")
API_KEY = env("API_KEY", "").strip() or None
