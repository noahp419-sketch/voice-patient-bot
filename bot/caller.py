"""Twilio outbound calling, FastAPI server, and call lifecycle management."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from fastapi import FastAPI, WebSocket
from twilio.rest import Client

from bot.brain import CallDirector, compile_instructions, get_voice
from bot.config import Settings, settings
from bot.voice import RealtimeBridge

logger = logging.getLogger(__name__)

# Active call session populated before each outbound call.
_active_session: dict[str, Any] | None = None
_call_finished = threading.Event()

app = FastAPI(title="Voice Patient Bot")


@dataclass
class CallResult:
    call_sid: str
    scenario_id: str
    duration_sec: float
    end_reason: str
    live_transcript: list[dict[str, Any]] = field(default_factory=list)


def _get_twilio_client(cfg: Settings) -> Client:
    return Client(cfg.twilio_account_sid, cfg.twilio_auth_token)


def set_active_session(scenario: dict[str, Any]) -> CallDirector:
    global _active_session, _call_finished
    director = CallDirector(scenario=scenario)
    _active_session = {
        "scenario": scenario,
        "instructions": compile_instructions(scenario),
        "voice": get_voice(scenario, settings.realtime_voice),
        "director": director,
    }
    _call_finished = threading.Event()
    return director


def get_active_session() -> dict[str, Any]:
    if _active_session is None:
        raise RuntimeError("No active call session configured.")
    return _active_session


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.websocket("/media-stream")
async def media_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    session = get_active_session()
    director: CallDirector = session["director"]
    finished = asyncio.Event()

    bridge = RealtimeBridge(
        twilio_ws=websocket,
        settings=settings,
        instructions=session["instructions"],
        voice=session["voice"],
        director=director,
        on_end=finished,
    )

    live_transcript = await bridge.run()
    session["live_transcript"] = live_transcript
    _call_finished.set()


def _build_outbound_twiml(domain: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        "<Connect>"
        f'<Stream url="wss://{domain}/media-stream" />'
        "</Connect>"
        "</Response>"
    )


def place_outbound_call(cfg: Settings, to_number: str | None = None) -> str:
    """Initiate outbound call with dual-channel recording enabled."""
    cfg.validate_for_call()
    target = to_number or cfg.target_phone_number
    client = _get_twilio_client(cfg)
    twiml = _build_outbound_twiml(cfg.domain)

    call = client.calls.create(
        from_=cfg.phone_number_from,
        to=target,
        twiml=twiml,
        record=True,
        recording_channels="dual",
    )
    logger.info("Outbound call placed: %s -> %s (SID: %s)", cfg.phone_number_from, target, call.sid)
    return call.sid


def wait_for_call_completion(
    cfg: Settings,
    call_sid: str,
    timeout_sec: float = 240.0,
    poll_interval: float = 2.0,
) -> str:
    """Poll Twilio until the call completes or times out."""
    client = _get_twilio_client(cfg)
    deadline = time.time() + timeout_sec
    status = "queued"

    while time.time() < deadline:
        call = client.calls(call_sid).fetch()
        status = call.status
        if status in {"completed", "busy", "failed", "no-answer", "canceled"}:
            logger.info("Call %s finished with status: %s", call_sid, status)
            return status
        time.sleep(poll_interval)

    logger.warning("Call %s timed out; forcing hangup", call_sid)
    try:
        client.calls(call_sid).update(status="completed")
    except Exception as exc:
        logger.warning("Could not force hangup: %s", exc)
    return "timeout"


def hangup_call(cfg: Settings, call_sid: str) -> None:
    client = _get_twilio_client(cfg)
    client.calls(call_sid).update(status="completed")


class ServerThread:
    """Background uvicorn server for Twilio webhooks during calls."""

    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        def _run() -> None:
            uvicorn.run(
                app,
                host="0.0.0.0",
                port=self.cfg.port,
                log_level="info",
            )

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()
        time.sleep(1.0)
        logger.info("Webhook server listening on port %s", self.cfg.port)

    def stop(self) -> None:
        # Daemon thread exits with main process; no explicit shutdown needed.
        pass


async def run_call(cfg: Settings, scenario: dict[str, Any]) -> CallResult:
    """Place call, wait for media stream session to finish, return metadata."""
    director = set_active_session(scenario)
    start = time.time()
    call_sid = place_outbound_call(cfg)
    _active_session["call_sid"] = call_sid
    scenario_id = scenario.get("id", "unknown")

    # Wait for websocket session to finish or poll call status as backup.
    loop = asyncio.get_event_loop()
    max_wait = float(scenario.get("max_duration_sec", 180)) + 60

    wait_task = loop.run_in_executor(None, _call_finished.wait, max_wait)
    poll_task = loop.run_in_executor(
        None,
        wait_for_call_completion,
        cfg,
        call_sid,
        max_wait,
    )

    done, pending = await asyncio.wait(
        [wait_task, poll_task],
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()

    if not _call_finished.is_set():
        hangup_call(cfg, call_sid)

    session = get_active_session()
    live_transcript = session.get("live_transcript", [])
    duration = time.time() - start

    return CallResult(
        call_sid=call_sid,
        scenario_id=scenario_id,
        duration_sec=duration,
        end_reason=director.end_reason or "call_completed",
        live_transcript=live_transcript,
    )
