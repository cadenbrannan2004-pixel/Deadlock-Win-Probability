"""Refresh the small, public asset catalog used by the web demo."""

import json
from dataclasses import asdict
from pathlib import Path

from soulledger.api import DeadlockAPIClient
from soulledger.assets import GameAssets, load_assets

OUTPUT = Path(__file__).resolve().parents[1] / "web/src/mock/assets.json"


def snapshot(assets: GameAssets) -> dict[str, list[dict]]:
    return {
        "heroes": [asdict(hero) for hero in assets.heroes.values() if hero.selectable],
        "items": [asdict(item) for item in assets.items.values() if item.shopable],
    }


if __name__ == "__main__":
    with DeadlockAPIClient() as client:
        data = snapshot(load_assets(client, ttl_s=0))
    OUTPUT.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
