import json

import httpx

from soulledger import config


def fetch_manifest() -> dict:
    response = httpx.get(config.MANIFEST_URL, timeout=30, follow_redirects=True)
    response.raise_for_status()
    manifest = response.json()
    config.RAW_DIR.mkdir(parents=True, exist_ok=True)
    out_path = config.RAW_DIR / "manifest.json"
    out_path.write_text(json.dumps(manifest, indent=2))
    print(f"Saved the manifest to {out_path}\n")
    return manifest


def describe(value, indent: int = 0, max_keys: int = 20) -> None:
    pad = "  " * indent

    if isinstance(value, dict):
        items = list(value.items())
        for key, child in items[:max_keys]:
            if isinstance(child, (dict, list)):
                print(f"{pad}{key}:")
                describe(child, indent + 1, max_keys)
            else:
                print(f"{pad}{key} = {child!r}"[:120])
        if len(items) > max_keys:
            print(f"{pad}... and {len(items) - max_keys} more keys")

    elif isinstance(value, list):
        print(f"{pad}[{len(value)} items, showing the first]")
        if value:
            describe(value[0], indent + 1, max_keys)

    else:
        print(f"{pad}{value!r}"[:120])


if __name__ == "__main__":
    manifest = fetch_manifest()
    describe(manifest)
