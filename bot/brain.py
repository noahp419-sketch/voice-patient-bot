"""Scenario loading and LLM instruction compilation for the patient persona."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bot.config import SCENARIOS_DIR

HOLD_PHRASES = (
    "hold",
    "one moment",
    "just a moment",
    "please wait",
    "bear with",
    "stay on the line",
    "let me check",
    "checking",
    "i'll check",
    "give me a moment",
    "moment please",
    "while i",
)


@dataclass
class CallDirector:
    """Tracks call progress and decides when to end or force barge-in."""

    scenario: dict[str, Any]
    start_time: float = field(default_factory=time.time)
    turn_count: int = 0
    agent_speaking: bool = False
    barge_in_triggered: bool = False
    end_reason: str = ""
    hold_streak: int = 0
    assertiveness_injected: bool = False

    @property
    def max_turns(self) -> int:
        return int(self.scenario.get("max_turns", 16))

    @property
    def max_duration_sec(self) -> int:
        return int(self.scenario.get("max_duration_sec", 180))

    @property
    def barge_in_enabled(self) -> bool:
        return bool(self.scenario.get("barge_in", False))

    @property
    def barge_in_after_sec(self) -> float:
        return float(self.scenario.get("barge_in_after_sec", 8.0))

    @property
    def agent_speech_started_at(self) -> float | None:
        return self._agent_speech_started_at

    _agent_speech_started_at: float | None = field(default=None, init=False)

    def elapsed(self) -> float:
        return time.time() - self.start_time

    def on_response_done(self) -> bool:
        """Return True if the call should end after this bot turn."""
        self.turn_count += 1
        if self.turn_count >= self.max_turns:
            self.end_reason = f"max_turns ({self.max_turns}) reached"
            return True
        if self.elapsed() >= self.max_duration_sec:
            self.end_reason = f"max_duration ({self.max_duration_sec}s) reached"
            return True
        return False

    def on_agent_speech_started(self) -> None:
        self.agent_speaking = True
        self._agent_speech_started_at = time.time()

    def on_agent_speech_stopped(self) -> None:
        self.agent_speaking = False
        self._agent_speech_started_at = None

    def should_force_barge_in(self) -> bool:
        if not self.barge_in_enabled or self.barge_in_triggered:
            return False
        if not self.agent_speaking or self._agent_speech_started_at is None:
            return False
        return (time.time() - self._agent_speech_started_at) >= self.barge_in_after_sec

    def mark_barge_in_triggered(self) -> None:
        self.barge_in_triggered = True

    def on_agent_transcript(self, text: str) -> bool:
        """Track consecutive hold/wait turns; return True when assertiveness should inject."""
        lower = text.lower()
        if any(phrase in lower for phrase in HOLD_PHRASES):
            self.hold_streak += 1
        else:
            self.hold_streak = 0

        if self.hold_streak >= 2 and not self.assertiveness_injected:
            self.assertiveness_injected = True
            return True
        return False

    def assertiveness_addendum(self) -> str:
        return (
            "IMPORTANT UPDATE: The receptionist has asked you to wait or hold more than once "
            "without giving a concrete appointment time or next step. On your next response, "
            "politely but firmly ask for a specific date and time — for example, "
            "'Do you have anything Tuesday or Wednesday morning?' — or offer to call back later. "
            "Do not passively agree to wait again."
        )


def load_scenario(scenario_id: str) -> dict[str, Any]:
    """Load a scenario JSON file by id (with or without .json suffix)."""
    name = scenario_id if scenario_id.endswith(".json") else f"{scenario_id}.json"
    path = SCENARIOS_DIR / name
    if not path.exists():
        available = sorted(p.stem for p in SCENARIOS_DIR.glob("*.json"))
        raise FileNotFoundError(
            f"Scenario '{scenario_id}' not found. Available: {', '.join(available)}"
        )
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def list_scenarios() -> list[dict[str, Any]]:
    scenarios: list[dict[str, Any]] = []
    for path in sorted(SCENARIOS_DIR.glob("*.json")):
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
        data["_path"] = str(path)
        scenarios.append(data)
    return scenarios


def compile_instructions(scenario: dict[str, Any]) -> str:
    """Build the Realtime session system prompt from a scenario definition."""
    persona = scenario.get("persona", {})
    facts = scenario.get("facts", {})
    facts_lines = "\n".join(f"- {key}: {value}" for key, value in facts.items())

    barge_in_note = ""
    if scenario.get("barge_in"):
        barge_in_note = (
            "\nBARGE-IN TEST: You are intentionally testing interruption handling. "
            "When the receptionist gives a long explanation, politely interrupt mid-sentence "
            "with a clarifying question or correction. Do this once during the call."
        )

    return f"""You are simulating a patient calling a medical office receptionist AI on the phone.

ROLE
- You are {persona.get('name', 'a patient')}, a {persona.get('personality', 'polite patient')}.
- Speak naturally like a real phone caller: short sentences, occasional fillers ("um", "yeah"), contractions.
- Stay in character for the entire call.

GOAL
{scenario.get('goal', 'Complete the requested task with the receptionist.')}

FACTS YOU KNOW (share when asked; do not invent conflicting details)
{facts_lines or '- Use only details implied by your goal.'}

STEERING
{scenario.get('steering', 'Work toward your goal and confirm key details before ending.')}

END CONDITION
{scenario.get('end_when', 'End politely once your goal is met or the receptionist closes the call.')}

CRITICAL BEHAVIOR RULES
1. You are the CALLER. Do NOT speak until the receptionist has greeted you (hello and how they can help).
2. Your first spoken line must be in-character only — briefly state why you are calling. NEVER say setup, meta, or instruction phrases such as "I'll continue in English", "go ahead and greet the caller", "I'm ready to begin", or anything about tests, simulations, or being an AI.
3. Keep responses concise (1-3 sentences) unless the scenario requires more detail.
4. Answer questions directly; if you do not know something, say so naturally.
5. Do not mention that you are an AI, a bot, or part of a test.
6. If the receptionist puts you on hold or asks you to wait briefly once, acknowledge and stay on the line.
7. If they ask you to wait or say "one moment" twice in a row without giving a concrete appointment or next step, become politely assertive: ask directly for a specific day and time, or offer to call back later. Do not wait passively until the call ends.
8. When your goal is achieved, thank them and say goodbye.
{barge_in_note}
"""


def get_voice(scenario: dict[str, Any], default: str = "alloy") -> str:
    return scenario.get("persona", {}).get("voice", default)
