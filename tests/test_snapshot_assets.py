from pathlib import Path

from soulledger.assets import AssetTable, GameAssets, Hero, Item, Slot


def test_snapshot_filters_unavailable_assets(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from snapshot_assets import snapshot

    assets = GameAssets(
        heroes=AssetTable(
            [
                Hero(1, "Playable", "card", "icon", True),
                Hero(2, "Hidden", None, None, False),
            ]
        ),
        items=AssetTable(
            [
                Item(3, "Shop", Slot.SPIRIT, 9999, 5, "image", True),
                Item(4, "Legacy", Slot.WEAPON, 800, 1, None, False),
            ]
        ),
        build_tags=AssetTable([]),
    )
    data = snapshot(assets)
    assert [hero["id"] for hero in data["heroes"]] == [1]
    assert [item["id"] for item in data["items"]] == [3]
    assert data["items"][0]["image_url"] == "image"
