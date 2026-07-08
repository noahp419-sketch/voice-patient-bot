"""Download Twilio recordings and transcribe with Deepgram multichannel STT."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from deepgram import DeepgramClient
from twilio.rest import Client

from bot.config import RECORDINGS_DIR, TRANSCRIPTS_DIR, Settings

logger = logging.getLogger(__name__)


def _twilio_client(cfg: Settings) -> Client:
    return Client(cfg.twilio_account_sid, cfg.twilio_auth_token)


def wait_for_recording(
    cfg: Settings,
    call_sid: str,
    timeout_sec: float = 120.0,
    poll_interval: float = 3.0,
) -> str:
    """Poll Twilio until a completed recording exists for the call."""
    client = _twilio_client(cfg)
    deadline = time.time() + timeout_sec

    while time.time() < deadline:
        recordings = client.recordings.list(call_sid=call_sid, limit=5)
        for recording in recordings:
            if recording.status == "completed":
                logger.info("Recording ready: %s", recording.sid)
                return recording.sid
        time.sleep(poll_interval)

    raise TimeoutError(f"No completed recording found for call {call_sid}")


def download_dual_channel_mp3(
    cfg: Settings,
    recording_sid: str,
    output_path: Path,
) -> Path:
    """Download dual-channel MP3 from Twilio."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    url = (
        f"https://api.twilio.com/2010-04-01/Accounts/{cfg.twilio_account_sid}"
        f"/Recordings/{recording_sid}.mp3?RequestedChannels=2"
    )

    with httpx.Client(timeout=60.0) as client:
        response = client.get(url, auth=(cfg.twilio_account_sid, cfg.twilio_auth_token))
        response.raise_for_status()
        output_path.write_bytes(response.content)

    logger.info("Saved recording to %s", output_path)
    return output_path


def _format_timestamp(seconds: float) -> str:
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes:02d}:{secs:02d}"


def transcribe_recording(cfg: Settings, audio_path: Path) -> dict[str, Any]:
    """Transcribe dual-channel MP3; channel 0 = Agent, channel 1 = Patient (outbound leg)."""
    cfg.validate_for_transcription()
    deepgram = DeepgramClient(api_key=cfg.deepgram_api_key)

    with audio_path.open("rb") as audio_file:
        buffer_data = audio_file.read()

    # Deepgram SDK v7 REST API (keyword args; request is raw bytes)
    response = deepgram.listen.v1.media.transcribe_file(
        request=buffer_data,
        model="nova-2",
        multichannel=True,
        punctuate=True,
        utterances=True,
        smart_format=True,
    )

    channels = response.results.channels
    # Outbound call: channel 0 is typically callee (agent), channel 1 is caller (patient bot).
    # Map conservatively using channel index labels from Deepgram.
    speaker_map = {0: "Agent", 1: "Patient"}

    utterances: list[dict[str, Any]] = []
    lines: list[str] = []

    for idx, channel in enumerate(channels):
        speaker = speaker_map.get(idx, f"Speaker{idx + 1}")
        for alt in channel.alternatives:
            text = (alt.transcript or "").strip()
            if text:
                lines.append(f"[{speaker}] {text}")
                utterances.append({"speaker": speaker, "text": text, "channel": idx})

    # Prefer utterance-level timestamps when available.
    timed_lines: list[dict[str, Any]] = []
    if response.results.utterances:
        for utt in response.results.utterances:
            channel_idx = getattr(utt, "channel", 0)
            speaker = speaker_map.get(channel_idx, f"Speaker{channel_idx + 1}")
            start = getattr(utt, "start", 0.0) or 0.0
            text = (getattr(utt, "transcript", "") or "").strip()
            if text:
                timed_lines.append(
                    {
                        "timestamp": _format_timestamp(start),
                        "start_sec": start,
                        "speaker": speaker,
                        "text": text,
                        "channel": channel_idx,
                    }
                )
        timed_lines.sort(key=lambda item: item["start_sec"])

    transcript_text = "\n".join(
        f"{item['timestamp']} [{item['speaker']}] {item['text']}"
        for item in timed_lines
    ) if timed_lines else "\n".join(lines)

    return {
        "text": transcript_text,
        "utterances": timed_lines or utterances,
        "raw_channel_count": len(channels),
    }


def save_transcript(
    call_id: str,
    transcript_data: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    """Save transcript as .txt and .json."""
    TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    txt_path = TRANSCRIPTS_DIR / f"transcript_{call_id}.txt"
    json_path = TRANSCRIPTS_DIR / f"transcript_{call_id}.json"

    header = ""
    if metadata:
        header = (
            f"Scenario: {metadata.get('scenario_id', 'unknown')}\n"
            f"Call SID: {metadata.get('call_sid', 'unknown')}\n"
            f"Duration: {metadata.get('duration_sec', 0):.1f}s\n"
            f"End reason: {metadata.get('end_reason', 'unknown')}\n\n"
        )

    txt_path.write_text(header + transcript_data["text"], encoding="utf-8")

    payload = {
        "metadata": metadata or {},
        "transcript": transcript_data,
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    logger.info("Saved transcript to %s", txt_path)
    return txt_path, json_path


def process_call_recording(
    cfg: Settings,
    call_sid: str,
    call_id: str,
    metadata: dict[str, Any] | None = None,
) -> tuple[Path, Path, Path]:
    """Full pipeline: wait, download MP3, transcribe, save outputs."""
    recording_sid = wait_for_recording(cfg, call_sid)
    mp3_path = RECORDINGS_DIR / f"call_{call_id}.mp3"
    download_dual_channel_mp3(cfg, recording_sid, mp3_path)
    transcript_data = transcribe_recording(cfg, mp3_path)
    txt_path, json_path = save_transcript(call_id, transcript_data, metadata)
    return mp3_path, txt_path, json_path
