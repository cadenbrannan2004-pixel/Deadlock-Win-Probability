"""Local SoulLedger API."""

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI, HTTPException, Request

from soulledger import config
from soulledger.api import DeadlockAPIClient, DeadlockAPIError
from soulledger.assets import GameAssets, Hero, Item, load_assets


@dataclass(frozen=True)
class Health:
    status: Literal["ok", "degraded"]
    assets_loaded: bool


@dataclass(frozen=True)
class AssetsUnavailable:
    detail: str


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        # Keep an offline startup short, even if the upstream sends Retry-After.
        with DeadlockAPIClient(timeout=5, max_retries=0) as client:
            assets = load_assets(
                client,
                ttl_s=24 * 60 * 60,
                force_refresh=config.env("REFRESH_ASSETS", "") == "1",
                stale_if_error=True,
                require_catalog=True,
            )
    except (DeadlockAPIError, OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Could not load game assets: %s", exc)
        assets = None
    yield {"assets": assets}


app = FastAPI(title="SoulLedger", lifespan=lifespan)
ASSET_ERRORS = {
    503: {"model": AssetsUnavailable, "description": "Game assets unavailable"}
}


def _assets(request: Request) -> GameAssets:
    assets = request.state.assets
    if assets is None:
        raise HTTPException(
            status_code=503,
            detail="Game assets unavailable. Check the service log and restart SoulLedger.",
        )
    return assets


@app.get("/health", operation_id="getHealth")
def health(request: Request) -> Health:
    """Report service and catalog availability without contacting the Deadlock API."""
    loaded = request.state.assets is not None
    return Health(status="ok" if loaded else "degraded", assets_loaded=loaded)


@app.get("/heroes", operation_id="listHeroes", responses=ASSET_ERRORS)
def heroes(request: Request) -> list[Hero]:
    """All heroes by name, including disabled heroes. Filter on selectable for picks."""
    return _assets(request).heroes.values()


@app.get("/items", operation_id="listItems", responses=ASSET_ERRORS)
def items(request: Request) -> list[Item]:
    """All upgrades by name, including legacy IDs. Filter on shopable for purchases."""
    return _assets(request).items.values()
