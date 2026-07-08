#!/usr/bin/env python3
"""CLI entry point for the voice patient bot."""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
import time
from pathlib import Path

from analysis.bug_report import analyze_transcript, append_bug_report
from bot.brain import list_scenarios
from bot.caller import CallResult, ServerThread, run_call
from bot.config import RECORDINGS_DIR, TRANSCRIPTS_DIR, settings
from bot.recorder import (
    download_dual_channel_mp3,
    process_call_recording,
    wait_for_recording,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("main")


def _validate_setup() -> None:
    """Smoke-test imports, scenario files, and env var presence."""
    scenarios = list_scenarios()
    print(f"OK: loaded {len(scenarios)} scenario(s)")
    for scenario in scenarios:
        from bot.brain import compile_instructions

        instructions = compile_instructions(scenario)
        assert instructions.strip(), scenario["id"]
        print(f"  - {scenario['id']}: instructions compiled ({len(instructions)} chars)")

    optional = []
    for name, value in [
        ("TWILIO_ACCOUNT_SID", settings.twilio_account_sid),
        ("TWILIO_AUTH_TOKEN", settings.twilio_auth_token),
        ("PHONE_NUMBER_FROM", settings.phone_number_from),
        ("DOMAIN", settings.domain),
        ("OPENAI_API_KEY", settings.openai_api_key),
        ("DEEPGRAM_API_KEY", settings.deepgram_api_key),
        ("ANTHROPIC_API_KEY", settings.anthropic_api_key),
    ]:
        status = "set" if value else "MISSING"
        print(f"  {name}: {status}")
        if not value and name not in ("ANTHROPIC_API_KEY",):
            optional.append(name)

    if optional:
        print("\nWarning: missing vars required for live calls:", ", ".join(optional))
    else:
        print("\nAll required env vars present. Ready for live calls.")
    print("Run: python main.py 01_new_patient_schedule")


def _read_transcript_text(txt_path: Path) -> str:
    content = txt_path.read_text(encoding="utf-8")
    # Strip metadata header if present
    if content.startswith("Scenario:"):
        parts = content.split("\n\n", 1)
        return parts[1] if len(parts) > 1 else content
    return content


def _parse_transcript_metadata(txt_path: Path) -> tuple[str | None, float | None]:
    """Parse Duration and End reason from transcript file header."""
    end_reason: str | None = None
    duration_sec: float | None = None

    for line in txt_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Duration:"):
            match = re.search(r"([\d.]+)s?", line)
            if match:
                duration_sec = float(match.group(1))
        elif line.startswith("End reason:"):
            end_reason = line.removeprefix("End reason:").strip()
        elif line.startswith("00:") or line.startswith("01:"):
            break

    return end_reason, duration_sec


def _parse_call_sid(txt_path: Path) -> str | None:
    """Parse the Call SID from a transcript file header."""
    for line in txt_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Call SID:"):
            sid = line.removeprefix("Call SID:").strip()
            return sid or None
        if line.startswith("00:") or line.startswith("01:"):
            break
    return None


def fetch_recordings(scenario_ids: list[str] | None = None) -> None:
    """Re-download MP3 recordings from Twilio using Call SIDs in saved transcripts.

    Does NOT place any new calls; pulls existing recordings Twilio already stored.
    """
    settings.validate_for_call()
    scenarios = _discover_transcript_scenarios(scenario_ids)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)

    logger.info("Fetching recordings for %d scenario(s) from Twilio", len(scenarios))
    recovered = 0
    for index, scenario_id in enumerate(scenarios, start=1):
        txt_path = _transcript_path(scenario_id)
        call_sid = _parse_call_sid(txt_path)
        logger.info("=== Fetch %d/%d: %s ===", index, len(scenarios), scenario_id)
        if not call_sid:
            logger.warning("No Call SID in transcript for %s; skipping", scenario_id)
            continue
        try:
            recording_sid = wait_for_recording(settings, call_sid, timeout_sec=30.0)
            mp3_path = RECORDINGS_DIR / f"call_{scenario_id}.mp3"
            download_dual_channel_mp3(settings, recording_sid, mp3_path)
            recovered += 1
        except Exception as exc:
            logger.exception("Could not fetch recording for %s: %s", scenario_id, exc)

    print(f"\nRecovered {recovered}/{len(scenarios)} recordings to: {RECORDINGS_DIR.resolve()}")
    if recovered < len(scenarios):
        print(
            "Some recordings were missing. Twilio retains recordings for a limited "
            "time; any still missing may need the scenario re-run live."
        )


def _transcript_path(scenario_id: str) -> Path:
    return TRANSCRIPTS_DIR / f"transcript_{scenario_id}.txt"


def _discover_transcript_scenarios(scenario_ids: list[str] | None = None) -> list[str]:
    """Return scenario ids to re-analyze from saved transcript files."""
    if scenario_ids:
        missing = [sid for sid in scenario_ids if not _transcript_path(sid).exists()]
        if missing:
            raise SystemExit(
                f"Transcript not found for: {', '.join(missing)} "
                f"(expected under {TRANSCRIPTS_DIR})"
            )
        return scenario_ids

    paths = sorted(TRANSCRIPTS_DIR.glob("transcript_*.txt"))
    if not paths:
        raise SystemExit(f"No transcripts found in {TRANSCRIPTS_DIR}")
    return [path.stem.removeprefix("transcript_") for path in paths]


def run_reanalyze(scenario_ids: list[str] | None = None) -> None:
    """Regenerate bug reports from saved transcripts without placing calls."""
    settings.validate_for_analysis()
    scenarios = _discover_transcript_scenarios(scenario_ids)

    logger.info("Re-analyzing %d transcript(s) from %s", len(scenarios), TRANSCRIPTS_DIR)

    md_path: Path | None = None
    for index, scenario_id in enumerate(scenarios, start=1):
        txt_path = _transcript_path(scenario_id)
        logger.info("=== Re-analyze %d/%d: %s ===", index, len(scenarios), scenario_id)
        try:
            end_reason, duration_sec = _parse_transcript_metadata(txt_path)
            transcript_text = _read_transcript_text(txt_path)
            analysis = analyze_transcript(
                settings,
                call_id=scenario_id,
                scenario_id=scenario_id,
                transcript_text=transcript_text,
                end_reason=end_reason,
                duration_sec=duration_sec,
            )
            md_path, _ = append_bug_report(analysis, settings)
            logger.info("Bug report updated for %s", scenario_id)
        except Exception as exc:
            logger.exception("Re-analysis failed for %s: %s", scenario_id, exc)

    if md_path is not None:
        print(f"\nBug report written to: {md_path.resolve()}")
    else:
        print(f"\nNo scenarios were successfully analyzed. Expected transcripts in {TRANSCRIPTS_DIR}")


async def run_scenario(scenario: dict, server: ServerThread) -> CallResult:
    scenario_id = scenario["id"]
    logger.info("Starting scenario: %s — %s", scenario_id, scenario.get("title"))

    result = await run_call(settings, scenario)
    call_id = scenario_id

    metadata = {
        "scenario_id": scenario_id,
        "call_sid": result.call_sid,
        "duration_sec": result.duration_sec,
        "end_reason": result.end_reason,
        "title": scenario.get("title"),
    }

    try:
        mp3_path, txt_path, json_path = process_call_recording(
            settings,
            result.call_sid,
            call_id,
            metadata,
        )
        logger.info("Recording: %s", mp3_path)
        logger.info("Transcript: %s", txt_path)

        transcript_text = _read_transcript_text(txt_path)
        analysis = analyze_transcript(
            settings,
            call_id=call_id,
            scenario_id=scenario_id,
            transcript_text=transcript_text,
            end_reason=result.end_reason,
            duration_sec=result.duration_sec,
        )
        append_bug_report(analysis, settings)
        logger.info("Bug report updated for %s", call_id)

    except Exception as exc:
        logger.exception("Post-call processing failed for %s: %s", scenario_id, exc)

    return result


async def run_batch(scenario_ids: list[str] | None = None) -> None:
    settings.validate_for_call()
    scenarios = list_scenarios()

    if scenario_ids:
        id_set = set(scenario_ids)
        scenarios = [s for s in scenarios if s["id"] in id_set]
        if not scenarios:
            raise SystemExit(f"No matching scenarios for: {', '.join(scenario_ids)}")

    server = ServerThread(settings)
    server.start()

    logger.info("Running %d scenario(s). Target: %s", len(scenarios), settings.target_phone_number)
    logger.info("Ensure ngrok is forwarding to port %s: ngrok http %s", settings.port, settings.port)

    for index, scenario in enumerate(scenarios, start=1):
        logger.info("=== Call %d/%d ===", index, len(scenarios))
        await run_scenario(scenario, server)
        if index < len(scenarios):
            logger.info("Waiting 10s before next call...")
            time.sleep(10)

    logger.info("All scenarios complete. See outputs/ for recordings, transcripts, and bug_report.md")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Voice patient bot — calls the PGAI test line with simulated patient scenarios.",
    )
    parser.add_argument(
        "scenario",
        nargs="?",
        help="Scenario id to run (e.g. 01_new_patient_schedule)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run all scenarios sequentially",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available scenarios and exit",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate project setup (imports, scenarios, env keys) without placing calls",
    )
    parser.add_argument(
        "--reanalyze",
        action="store_true",
        help="Regenerate bug report from saved transcripts without placing calls",
    )
    parser.add_argument(
        "--fetch-recordings",
        action="store_true",
        help="Re-download MP3 recordings from Twilio using saved transcript Call SIDs (no new calls)",
    )
    args = parser.parse_args()

    if args.validate:
        _validate_setup()
        return

    if args.fetch_recordings:
        if args.scenario:
            fetch_recordings([args.scenario])
        else:
            fetch_recordings()
        return

    if args.reanalyze:
        if args.all:
            run_reanalyze()
        elif args.scenario:
            run_reanalyze([args.scenario])
        else:
            run_reanalyze()
        return

    if args.list:
        for scenario in list_scenarios():
            print(f"{scenario['id']}: {scenario.get('title', '')}")
        return

    if args.all:
        asyncio.run(run_batch())
        return

    if args.scenario:
        asyncio.run(run_batch([args.scenario]))
        return

    parser.print_help()
    sys.exit(1)


if __name__ == "__main__":
    main()
