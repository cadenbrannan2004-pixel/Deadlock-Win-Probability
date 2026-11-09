import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]

load_dotenv(PROJECT_ROOT / ".env")

DATA_LAKE_URL = os.getenv(
    "DLWIN_DATA_LAKE_URL", "https://data.deadlock-api.com"
).rstrip("/")
MANIFEST_URL = f"{DATA_LAKE_URL}/v1/manifest.json"

DATA_DIR = (PROJECT_ROOT / os.getenv("DLWIN_DATA_DIR", "data")).resolve()
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
