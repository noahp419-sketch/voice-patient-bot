"""OpenAI Realtime API bridge for Twilio Media Streams."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any

import websockets
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect

from bot.brain import CallDirector
from bot.config import Settings

logger = logging.getLogger(__name__)

LOG_EVENT_TYPES = {
    "error",
    "session.created",
    "session.updated",
    "response.done",
    "response.output_audio.done",
    "input_audio_buffer.committed",
    "input_audio_buffer.speech_started",
    "input_audio_buffer.speech_stopped",
    "conversation.item.input_audio_transcription.completed",
    "response.output_audio_transcript.done",
}


class RealtimeBridge:
    """Bidirectional audio bridge between Twilio Media Streams and OpenAI Realtime."""

    def __init__(
        self,
        twilio_ws: WebSocket,
        settings: Settings,
        instructions: str,
        voice: str,
        director: CallDirector,
        on_end: asyncio.Event,
    ) -> None:
        self.twilio_ws = twilio_ws
        self.settings = settings
        self.instructions = instructions
        self.voice = voice
        self.director = director
        self.on_end = on_end
        self.stream_sid: str | None = None
        self.openai_ws: websockets.ClientConnection | None = None
        self.mark_queue: list[str] = []
        self.response_start_timestamp: int | None = None
        self.latest_media_timestamp: int = 0
        self.last_assistant_item_id: str | None = None
        self.assistant_streamed_ms: int = 0
        self.live_transcript: list[dict[str, Any]] = []

    async def run(self) -> list[dict[str, Any]]:
        url = (
            f"wss://api.openai.com/v1/realtime"
            f"?model={self.settings.realtime_model}"
            f"&temperature={self.settings.temperature}"
        )
        headers = {"Authorization": f"Bearer {self.settings.openai_api_key}"}

        async with websockets.connect(url, additional_headers=headers) as openai_ws:
            self.openai_ws = openai_ws
            await self._initialize_session(openai_ws)

            await asyncio.gather(
                self._receive_from_twilio(openai_ws),
                self._send_to_twilio(openai_ws),
                self._director_loop(openai_ws),
            )

        return self.live_transcript

    async def _initialize_session(self, openai_ws: websockets.ClientConnection) -> None:
        session_update = {
            "type": "session.update",
            "session": {
                "type": "realtime",
                "model": self.settings.realtime_model,
                "output_modalities": ["audio"],
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcmu"},
                        "turn_detection": {
                            "type": "server_vad",
                            "threshold": 0.5,
                            "prefix_padding_ms": 300,
                            "silence_duration_ms": 500,
                            "create_response": True,
                            "interrupt_response": True,
                        },
                        "transcription": {"model": "whisper-1"},
                    },
                    "output": {
                        "format": {"type": "audio/pcmu"},
                        "voice": self.voice,
                    },
                },
                "instructions": self.instructions,
            },
        }
        await openai_ws.send(json.dumps(session_update))

    async def _receive_from_twilio(
        self, openai_ws: websockets.ClientConnection
    ) -> None:
        try:
            while not self.on_end.is_set():
                try:
                    message = await self.twilio_ws.receive_text()
                except WebSocketDisconnect:
                    logger.info("Twilio websocket disconnected")
                    break
                except RuntimeError as exc:
                    if self.on_end.is_set() or "not connected" in str(exc).lower():
                        break
                    raise

                data = json.loads(message)
                event = data.get("event")

                if event == "start":
                    self.stream_sid = data["start"]["streamSid"]
                    logger.info("Media stream started: %s", self.stream_sid)
                    self.response_start_timestamp = None
                    self.latest_media_timestamp = 0
                    self.assistant_streamed_ms = 0
                    self.mark_queue.clear()

                elif event == "media" and openai_ws.state.name == "OPEN":
                    self.latest_media_timestamp = int(data["media"].get("timestamp", 0))
                    audio_append = {
                        "type": "input_audio_buffer.append",
                        "audio": data["media"]["payload"],
                    }
                    await openai_ws.send(json.dumps(audio_append))

                elif event == "mark":
                    if self.mark_queue:
                        self.mark_queue.pop(0)

                elif event == "stop":
                    logger.info("Twilio media stream stopped")
                    break

        finally:
            if openai_ws.state.name == "OPEN":
                await openai_ws.close()
            self.on_end.set()

    async def _send_to_twilio(self, openai_ws: websockets.ClientConnection) -> None:
        try:
            async for openai_message in openai_ws:
                response = json.loads(openai_message)
                event_type = response.get("type", "")

                if event_type == "error":
                    self._log_openai_error(response)
                elif event_type == "session.updated":
                    logger.info("OpenAI session configured successfully")
                elif event_type in LOG_EVENT_TYPES:
                    logger.debug("OpenAI event: %s", event_type)

                if event_type == "input_audio_buffer.speech_started":
                    self.director.on_agent_speech_started()
                    if self.last_assistant_item_id and self.assistant_streamed_ms > 0:
                        await self._handle_interruption(openai_ws)

                elif event_type == "input_audio_buffer.speech_stopped":
                    self.director.on_agent_speech_stopped()

                elif event_type == "response.output_audio.delta" and response.get("delta"):
                    if self.stream_sid:
                        pcm_chunk = base64.b64decode(response["delta"])
                        if self.response_start_timestamp is None:
                            self.response_start_timestamp = self.latest_media_timestamp
                            self.assistant_streamed_ms = 0
                        # g711_ulaw @ 8 kHz: one byte per sample -> 8 bytes per ms.
                        self.assistant_streamed_ms += len(pcm_chunk) // 8
                        audio_payload = base64.b64encode(pcm_chunk).decode("utf-8")
                        await self.twilio_ws.send_json(
                            {
                                "event": "media",
                                "streamSid": self.stream_sid,
                                "media": {"payload": audio_payload},
                            }
                        )

                elif event_type == "response.output_item.done":
                    item = response.get("item", {})
                    if item.get("role") == "assistant":
                        self.last_assistant_item_id = item.get("id")

                elif event_type == "response.output_audio_transcript.done":
                    transcript = response.get("transcript", "").strip()
                    if transcript:
                        self.live_transcript.append(
                            {
                                "speaker": "Patient",
                                "text": transcript,
                                "source": "realtime",
                            }
                        )

                elif event_type == "conversation.item.input_audio_transcription.completed":
                    transcript = response.get("transcript", "").strip()
                    if transcript:
                        self.live_transcript.append(
                            {
                                "speaker": "Agent",
                                "text": transcript,
                                "source": "realtime",
                            }
                        )
                        if self.director.on_agent_transcript(transcript):
                            await self._inject_assertiveness(openai_ws)

                elif event_type == "response.done":
                    self.assistant_streamed_ms = 0
                    if self.stream_sid:
                        await self._send_mark(openai_ws)
                    if self.director.on_response_done():
                        logger.info("Director ending call: %s", self.director.end_reason)
                        await self._drain_playback()
                        self.on_end.set()
                        try:
                            await self.twilio_ws.close()
                        except Exception:
                            pass
                        break

        except Exception as exc:
            logger.exception("Error in OpenAI -> Twilio loop: %s", exc)
            self.on_end.set()

    async def _director_loop(self, openai_ws: websockets.ClientConnection) -> None:
        """Force barge-in for scenarios that test interruption handling."""
        while not self.on_end.is_set():
            await asyncio.sleep(0.5)
            if self.director.should_force_barge_in():
                self.director.mark_barge_in_triggered()
                logger.info("Forcing barge-in response")
                await openai_ws.send(json.dumps({"type": "response.create"}))

    def _log_openai_error(self, response: dict[str, Any]) -> None:
        error = response.get("error", response)
        if isinstance(error, dict):
            message = error.get("message", "")
            code = error.get("code", "")
            if code == "invalid_value" and "already shorter than" in message:
                logger.debug("OpenAI truncate timing (benign): %s", message)
                return
        logger.error("OpenAI Realtime error: %s", error)

    async def _inject_assertiveness(
        self, openai_ws: websockets.ClientConnection
    ) -> None:
        """Nudge the patient persona after repeated hold/wait loops."""
        session_update = {
            "type": "session.update",
            "session": {
                "type": "realtime",
                "model": self.settings.realtime_model,
                "instructions": (
                    f"{self.instructions}\n\n{self.director.assertiveness_addendum()}"
                ),
            },
        }
        await openai_ws.send(json.dumps(session_update))
        logger.info("Injected assertiveness steering after repeated hold/wait turns")

    async def _handle_interruption(
        self, openai_ws: websockets.ClientConnection
    ) -> None:
        """Clear Twilio playback buffer and truncate in-flight assistant audio."""
        if not self.stream_sid:
            return

        await self.twilio_ws.send_json({"event": "clear", "streamSid": self.stream_sid})
        self.mark_queue.clear()

        if self.last_assistant_item_id and self.assistant_streamed_ms > 0:
            truncate_event = {
                "type": "conversation.item.truncate",
                "item_id": self.last_assistant_item_id,
                "content_index": 0,
                "audio_end_ms": self.assistant_streamed_ms,
            }
            try:
                await openai_ws.send(json.dumps(truncate_event))
            except Exception as exc:
                logger.debug("Truncate send failed (non-fatal): %s", exc)

        self.last_assistant_item_id = None
        self.response_start_timestamp = None
        self.assistant_streamed_ms = 0

    async def _send_mark(self, openai_ws: websockets.ClientConnection) -> None:
        if not self.stream_sid:
            return
        mark_name = f"response-part-{len(self.mark_queue)}"
        self.mark_queue.append(mark_name)
        await self.twilio_ws.send_json(
            {
                "event": "mark",
                "streamSid": self.stream_sid,
                "mark": {"name": mark_name},
            }
        )

    async def _drain_playback(self, timeout_sec: float = 6.0) -> None:
        """Wait for Twilio to finish playing buffered audio before hanging up.

        response.done fires when OpenAI finishes generating audio, but Twilio may
        still be playing it out over the phone line. Closing immediately clips the
        final utterance mid-word, so we wait until outstanding play-completion marks
        clear. Bounded by a timeout in case Twilio stops echoing marks.
        """
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout_sec
        while self.mark_queue and loop.time() < deadline:
            await asyncio.sleep(0.05)
