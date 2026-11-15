"""API behind the portal's /content page: read and change the Square content settings.

Only non-secret settings are exposed (API keys stay in .env and are reported as
connected / not connected). Writes need the custom X-Hub-Action header and a localhost
Host, the same guard the other local-only hub endpoints use, so a random web page the
user visits cannot flip the portal into live posting.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from .content import runtime_config as rc


class Update(BaseModel):
    values: Dict[str, Any]


def build_router(poller) -> APIRouter:
    router = APIRouter(prefix="/api/content")

    def guard(request: Request, header: Optional[str]) -> None:
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "[::1]") or header != "content-config":
            raise HTTPException(403, "forbidden")

    def need_base():
        if poller._content_base is None:
            raise HTTPException(503, "content subsystem failed to load — see portal log")
        return poller._content_base

    @router.get("/config")
    def get_config() -> Dict[str, Any]:
        base = need_base()
        eff = poller.content
        return {
            "groups": rc.describe(base),
            "accounts": {"acc1": bool(eff.binance_square_api_key), "acc2": bool(eff.binance_square_api_key_2)},
            "keys": {"gemini": bool(eff.gemini_api_key), "openai": bool(eff.openai_api_key)},
            "schedules": {name: poller.content_schedule(name) for name in poller._CONTENT_LOOPS},
        }

    @router.put("/config")
    def put_config(body: Update, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
        guard(request, x_hub_action)
        need_base()
        try:
            rc.save(body.values)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return get_config()

    @router.delete("/config/{key}")
    def reset_config(key: str, request: Request, x_hub_action: Optional[str] = Header(default=None)) -> Dict[str, Any]:
        guard(request, x_hub_action)
        need_base()
        try:
            rc.reset(key)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return get_config()

    return router
