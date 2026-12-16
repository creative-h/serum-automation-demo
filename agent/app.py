"""FastAPI remote automation agent for Stock Management System."""

from __future__ import annotations

import hmac
import threading
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from agent.config import AgentSettings, load_settings
from agent.desktop_info import collect_desktop_info
from agent.stock_automation import (
    capture_error_screenshot,
    create_user,
    extract_users,
    get_app_status,
    get_dropdown_options,
    logout_or_close_app,
)

app = FastAPI(
    title="Serum Automation Demo - Desktop Agent",
    version="1.0.0",
)

# Serialize UI interactions so concurrent HTTP requests never fight over mouse/focus.
_UI_LOCK = threading.Lock()


class CreateUserRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    user_name: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=128)
    address: str = Field(default="", max_length=256)
    email: str = Field(default="", max_length=128)
    enabled: str = Field(default="Y", pattern="^(Y|N)$")
    role: str = Field(default="Administrator", min_length=1, max_length=64)


def get_settings() -> AgentSettings:
    return load_settings()


def verify_api_key(
    x_api_key: str = Header(default="", alias="X-API-Key"),
    settings: AgentSettings = Depends(get_settings),
) -> AgentSettings:
    if not settings.api_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="AGENT_API_KEY is not configured on the target desktop.",
        )
    if not hmac.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key.",
        )
    return settings


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/app-status")
def app_status(settings: AgentSettings = Depends(verify_api_key)) -> dict[str, Any]:
    with _UI_LOCK:
        try:
            return get_app_status(settings)
        except Exception as exc:
            raise HTTPException(status_code=500, detail={"error": str(exc)}) from exc


@app.post("/app-logout")
def app_logout(settings: AgentSettings = Depends(verify_api_key)) -> dict[str, Any]:
    with _UI_LOCK:
        try:
            return logout_or_close_app(settings)
        except Exception as exc:
            shot = capture_error_screenshot(settings.logs_dir, prefix="app_logout")
            raise HTTPException(
                status_code=500,
                detail={"error": str(exc), "screenshot": shot},
            ) from exc


@app.get("/desktop-info")
def desktop_info(settings: AgentSettings = Depends(verify_api_key)) -> dict[str, Any]:
    with _UI_LOCK:
        return collect_desktop_info(settings)


@app.get("/users")
def list_users(
    refresh: bool = Query(default=True),
    settings: AgentSettings = Depends(verify_api_key),
) -> dict[str, Any]:
    with _UI_LOCK:
        try:
            users = extract_users(settings, refresh=refresh)
            return {"count": len(users), "users": users}
        except Exception as exc:
            shot = capture_error_screenshot(settings.logs_dir, prefix="extract_users")
            raise HTTPException(
                status_code=500,
                detail={"error": str(exc), "screenshot": shot},
            ) from exc


@app.get("/users/dropdowns")
def user_dropdowns(settings: AgentSettings = Depends(verify_api_key)) -> dict[str, list[str]]:
    with _UI_LOCK:
        try:
            return get_dropdown_options(settings)
        except Exception as exc:
            shot = capture_error_screenshot(settings.logs_dir, prefix="dropdowns")
            raise HTTPException(
                status_code=500,
                detail={"error": str(exc), "screenshot": shot},
            ) from exc


@app.post("/users")
def create_desktop_user(
    payload: CreateUserRequest,
    settings: AgentSettings = Depends(verify_api_key),
) -> dict[str, Any]:
    with _UI_LOCK:
        try:
            return create_user(
                settings,
                user_id=payload.user_id,
                user_name=payload.user_name,
                password=payload.password,
                address=payload.address,
                email=payload.email,
                enabled=payload.enabled,
                role=payload.role,
            )
        except Exception as exc:
            shot = capture_error_screenshot(settings.logs_dir, prefix="create_user")
            raise HTTPException(
                status_code=500,
                detail={"error": str(exc), "screenshot": shot},
            ) from exc
