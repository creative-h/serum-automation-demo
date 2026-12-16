"""Configuration loader for the remote desktop automation agent."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DEFAULT_EXE_PATH = (
    r"E:\Virendra_E\Stock Management System_Shanti"
    r"\StockManagementSystem\bin\Release\StockManagementSystem.exe"
)


@dataclass(frozen=True)
class AgentSettings:
    """Runtime settings loaded from environment variables or agent/.env."""

    api_key: str
    exe_path: str
    sms_user: str
    sms_pass: str
    host: str
    port: int
    logs_dir: Path
    auto_logout_after_task: bool = True

    @property
    def app_dir(self) -> Path:
        return Path(self.exe_path).parent

    @property
    def db_path(self) -> Path:
        return self.app_dir / "Database" / "SMSDB.accdb"


def load_settings() -> AgentSettings:
    """Load settings from environment variables."""
    logs_dir = BASE_DIR / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    auto_logout_raw = os.getenv("AUTO_LOGOUT_AFTER_TASK", "true").strip().lower()
    return AgentSettings(
        api_key=os.getenv("AGENT_API_KEY", "").strip(),
        exe_path=os.getenv("SMS_EXE_PATH", DEFAULT_EXE_PATH).strip(),
        sms_user=os.getenv("SMS_USER", "").strip(),
        sms_pass=os.getenv("SMS_PASS", "").strip(),
        host=os.getenv("AGENT_HOST", "0.0.0.0").strip(),
        port=int(os.getenv("AGENT_PORT", "8765")),
        logs_dir=logs_dir,
        auto_logout_after_task=auto_logout_raw in ("1", "true", "yes", "y"),
    )
