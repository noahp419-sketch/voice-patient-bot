"""Shared configuration loaded from environment."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = PROJECT_ROOT / "scenarios"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
RECORDINGS_DIR = OUTPUTS_DIR / "recordings"
TRANSCRIPTS_DIR = OUTPUTS_DIR / "transcripts"


def _strip_domain(raw: str) -> str:
    return re.sub(r"(^\w+:|^)\/\/|\/+$", "", raw.strip())


@dataclass(frozen=True)
class Settings:
    twilio_account_sid: str
    twilio_auth_token: str
    phone_number_from: str
    domain: str
    target_phone_number: str
    openai_api_key: str
    realtime_model: str
    realtime_voice: str
    temperature: float
    deepgram_api_key: str
    anthropic_api_key: str
    analysis_model: str
    port: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", ""),
            twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", ""),
            phone_number_from=os.getenv("PHONE_NUMBER_FROM", ""),
            domain=_strip_domain(os.getenv("DOMAIN", "")),
            target_phone_number=os.getenv("TARGET_PHONE_NUMBER", "+18054398008"),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            realtime_model=os.getenv("REALTIME_MODEL", "gpt-realtime-mini"),
            realtime_voice=os.getenv("REALTIME_VOICE", "alloy"),
            temperature=float(os.getenv("TEMPERATURE", "0.7")),
            deepgram_api_key=os.getenv("DEEPGRAM_API_KEY", ""),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", ""),
            analysis_model=os.getenv("ANALYSIS_MODEL", "claude-sonnet-4-20250514"),
            port=int(os.getenv("PORT", "8000")),
        )

    def validate_for_call(self) -> None:
        missing = [
            name
            for name, value in [
                ("TWILIO_ACCOUNT_SID", self.twilio_account_sid),
                ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
                ("PHONE_NUMBER_FROM", self.phone_number_from),
                ("DOMAIN", self.domain),
                ("OPENAI_API_KEY", self.openai_api_key),
            ]
            if not value
        ]
        if missing:
            raise ValueError(
                f"Missing required environment variables: {', '.join(missing)}"
            )

    def validate_for_transcription(self) -> None:
        if not self.deepgram_api_key:
            raise ValueError("DEEPGRAM_API_KEY is required for transcription.")

    def validate_for_analysis(self) -> None:
        if not self.anthropic_api_key and not self.openai_api_key:
            raise ValueError(
                "Set ANTHROPIC_API_KEY or OPENAI_API_KEY for bug analysis."
            )


settings = Settings.from_env()
