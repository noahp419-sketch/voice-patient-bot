"""Post-call LLM bug detection and structured report generation."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from bot.config import OUTPUTS_DIR, Settings, settings

logger = logging.getLogger(__name__)

METHODOLOGY_CAVEAT = (
    "_Methodology note: All calls originate from a single phone number that the "
    "receptionist has on file as \"Jordan\", which explains the recurring "
    "\"Am I speaking with Jordan?\" opening across scenarios._"
)

BUG_PROMPT = """You are a QA analyst reviewing transcripts of phone calls between simulated patient callers and an AI medical receptionist.

Analyze the transcript for bugs and quality issues in the RECEPTIONIST AGENT's behavior (not the patient caller).

Check specifically for:
1. Incorrect information given (wrong hours, dates, policies)
2. Failure to handle missing information gracefully (should ask clarifying questions)
3. Inappropriate confirmations (e.g., scheduling on a closed day/weekend without caveat)
4. Awkward silences, non-responses, or confusing replies
5. Safety/compliance issues (e.g., casually agreeing to controlled substance refills without proper process)
6. Any other meaningful quality issues

Important constraints:
- Base findings only on what appears in the transcript. Do not use external calendar knowledge.
- Do not infer day-of-week from a date, or infer a year that is not stated in the transcript.
- Only flag date/day conflicts if the transcript itself contradicts (e.g., agent says "Thursday, July 16" and also calls July 16 a Sunday).
- If the agent and patient agree on a date/time and nothing in the transcript shows it is invalid, do not invent calendar errors.
- If the call ended due to a turn/time limit (max_turns / max_duration), do NOT treat an unresolved step that occurs on the final turn as a confirmed failure. Note it as "call ended before resolution" and lower severity accordingly.

Return ONLY valid JSON with this shape:
{
  "call_id": "<call id>",
  "scenario_id": "<scenario id>",
  "issues": [
    {
      "bug": "Short title",
      "severity": "High|Medium|Low",
      "timestamp": "mm:ss or Unknown",
      "details": "What happened, why it is a problem, and what should have happened"
    }
  ],
  "summary": "One paragraph overall assessment"
}

If no issues are found, return an empty issues array with a summary noting the call looked acceptable.
"""

EXECUTIVE_SUMMARY_PROMPT = """You are summarizing QA bug reports from phone-call tests of an AI medical receptionist.

Given the aggregated JSON results below, write a concise executive summary (3-5 short paragraphs or bullet groups) covering:
1. Total scenarios analyzed and overall quality assessment
2. Issue counts by severity (High / Medium / Low)
3. 3-5 cross-cutting themes (e.g., identity/verification handling, scheduling never completing / defaulting to "connect to a representative", controlled-substance compliance)
4. Which scenarios had no issues vs. which had the most serious findings

Be specific and synthesize patterns — do not just list each call. Write in plain markdown (no JSON). Keep it under 350 words.
"""


def _parse_json_response(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        text = "\n".join(line for line in lines if not line.startswith("```"))
    return json.loads(text)


def _build_user_message(
    call_id: str,
    scenario_id: str,
    transcript_text: str,
    *,
    end_reason: str | None = None,
    duration_sec: float | None = None,
) -> str:
    lines = [
        f"Call ID: {call_id}",
        f"Scenario: {scenario_id}",
    ]
    if duration_sec is not None:
        lines.append(f"Duration: {duration_sec}s")
    if end_reason:
        lines.append(f"End reason: {end_reason}")
    lines.extend(["", f"Transcript:\n{transcript_text}"])
    return "\n".join(lines)


def _is_truncated(end_reason: str | None) -> bool:
    if not end_reason:
        return False
    lower = end_reason.lower()
    return "max_turns" in lower or "max_duration" in lower


def analyze_transcript_with_claude(
    cfg: Settings,
    call_id: str,
    scenario_id: str,
    transcript_text: str,
    *,
    end_reason: str | None = None,
    duration_sec: float | None = None,
) -> dict[str, Any]:
    import anthropic

    client = anthropic.Anthropic(api_key=cfg.anthropic_api_key)
    message = client.messages.create(
        model=cfg.analysis_model,
        max_tokens=2000,
        system=BUG_PROMPT,
        messages=[
            {
                "role": "user",
                "content": _build_user_message(
                    call_id,
                    scenario_id,
                    transcript_text,
                    end_reason=end_reason,
                    duration_sec=duration_sec,
                ),
            }
        ],
    )
    content = message.content[0].text if message.content else "{}"
    return _parse_json_response(content)


def analyze_transcript_with_openai(
    cfg: Settings,
    call_id: str,
    scenario_id: str,
    transcript_text: str,
    *,
    end_reason: str | None = None,
    duration_sec: float | None = None,
) -> dict[str, Any]:
    from openai import OpenAI

    client = OpenAI(api_key=cfg.openai_api_key)
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": BUG_PROMPT},
            {
                "role": "user",
                "content": _build_user_message(
                    call_id,
                    scenario_id,
                    transcript_text,
                    end_reason=end_reason,
                    duration_sec=duration_sec,
                ),
            },
        ],
    )
    content = response.choices[0].message.content or "{}"
    return _parse_json_response(content)


def analyze_transcript(
    cfg: Settings,
    call_id: str,
    scenario_id: str,
    transcript_text: str,
    *,
    end_reason: str | None = None,
    duration_sec: float | None = None,
) -> dict[str, Any]:
    cfg.validate_for_analysis()
    try:
        if cfg.anthropic_api_key:
            result = analyze_transcript_with_claude(
                cfg,
                call_id,
                scenario_id,
                transcript_text,
                end_reason=end_reason,
                duration_sec=duration_sec,
            )
        else:
            result = analyze_transcript_with_openai(
                cfg,
                call_id,
                scenario_id,
                transcript_text,
                end_reason=end_reason,
                duration_sec=duration_sec,
            )
    except Exception as exc:
        logger.exception("Primary analysis failed, trying fallback: %s", exc)
        if cfg.anthropic_api_key and cfg.openai_api_key:
            result = analyze_transcript_with_openai(
                cfg,
                call_id,
                scenario_id,
                transcript_text,
                end_reason=end_reason,
                duration_sec=duration_sec,
            )
        else:
            raise

    result.setdefault("call_id", call_id)
    result.setdefault("scenario_id", scenario_id)
    result.setdefault("issues", [])
    result.setdefault("summary", "")
    if end_reason is not None:
        result["end_reason"] = end_reason
    if duration_sec is not None:
        result["duration_sec"] = duration_sec
    return result


def format_markdown_entry(result: dict[str, Any]) -> str:
    lines = [
        f"## Call: {result.get('call_id')} — {result.get('scenario_id')}",
        "",
    ]

    duration = result.get("duration_sec")
    end_reason = result.get("end_reason")
    if duration is not None or end_reason:
        duration_text = f"{duration}s" if duration is not None else "unknown duration"
        end_text = end_reason or "unknown"
        lines.append(f"**Call outcome:** {duration_text}, ended via {end_text}")
        lines.append("")
        if _is_truncated(end_reason):
            lines.append(
                "_Note: call was truncated by a harness limit; findings on the "
                "final turn may be incomplete._"
            )
            lines.append("")

    lines.extend(
        [
            f"**Summary:** {result.get('summary', 'N/A')}",
            "",
        ]
    )
    issues = result.get("issues", [])
    if not issues:
        lines.append("_No issues detected._")
        lines.append("")
        return "\n".join(lines)

    for issue in issues:
        lines.extend(
            [
                f"### {issue.get('bug', 'Issue')}",
                f"- **Severity:** {issue.get('severity', 'Unknown')}",
                f"- **Timestamp:** {issue.get('timestamp', 'Unknown')}",
                f"- **Details:** {issue.get('details', '')}",
                "",
            ]
        )
    return "\n".join(lines)


def _count_severities(results: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"High": 0, "Medium": 0, "Low": 0}
    for entry in results:
        for issue in entry.get("issues", []):
            severity = issue.get("severity", "Unknown")
            if severity in counts:
                counts[severity] += 1
    return counts


def _fallback_executive_summary(results: list[dict[str, Any]]) -> str:
    total = len(results)
    severity_counts = _count_severities(results)
    clean = [entry.get("scenario_id", "?") for entry in results if not entry.get("issues")]
    flagged = [
        entry.get("scenario_id", "?")
        for entry in results
        if entry.get("issues")
    ]
    truncated = sum(1 for entry in results if _is_truncated(entry.get("end_reason")))

    lines = [
        f"- **Scenarios analyzed:** {total}",
        f"- **Issues by severity:** High {severity_counts['High']}, "
        f"Medium {severity_counts['Medium']}, Low {severity_counts['Low']}",
        f"- **Clean passes:** {len(clean)} ({', '.join(clean) if clean else 'none'})",
        f"- **Scenarios with findings:** {len(flagged)}",
        f"- **Truncated calls (harness limit):** {truncated}",
    ]
    return "\n".join(lines)


def generate_executive_summary(
    cfg: Settings,
    results: list[dict[str, Any]],
) -> str:
    """Produce a concise synthesis of all scenario results."""
    if not results:
        return "_No scenarios analyzed yet._"

    if not cfg.openai_api_key:
        return _fallback_executive_summary(results)

    from openai import OpenAI

    compact = []
    for entry in results:
        compact.append(
            {
                "scenario_id": entry.get("scenario_id"),
                "end_reason": entry.get("end_reason"),
                "duration_sec": entry.get("duration_sec"),
                "summary": entry.get("summary"),
                "issues": [
                    {
                        "bug": issue.get("bug"),
                        "severity": issue.get("severity"),
                    }
                    for issue in entry.get("issues", [])
                ],
            }
        )

    try:
        client = OpenAI(api_key=cfg.openai_api_key)
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": EXECUTIVE_SUMMARY_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(compact, indent=2),
                },
            ],
            max_tokens=600,
        )
        text = (response.choices[0].message.content or "").strip()
        if text:
            return text
    except Exception as exc:
        logger.exception("Executive summary generation failed, using fallback: %s", exc)

    return _fallback_executive_summary(results)


def _write_bug_report_files(
    results: list[dict[str, Any]],
    cfg: Settings | None = None,
) -> tuple[Path, Path]:
    """Persist bug report JSON and regenerate markdown from the full result set."""
    cfg = cfg or settings
    md_path = OUTPUTS_DIR / "bug_report.md"
    json_path = OUTPUTS_DIR / "bug_report.json"

    json_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    executive_summary = generate_executive_summary(cfg, results)
    per_call = "\n".join(format_markdown_entry(entry) for entry in results)
    md_path.write_text(
        "\n".join(
            [
                "# Bug Report",
                "",
                METHODOLOGY_CAVEAT,
                "",
                "## Executive Summary",
                "",
                executive_summary,
                "",
                per_call,
            ]
        ),
        encoding="utf-8",
    )
    return md_path, json_path


def append_bug_report(
    result: dict[str, Any],
    cfg: Settings | None = None,
) -> tuple[Path, Path]:
    """Upsert analysis by scenario_id into bug_report.json and regenerate bug_report.md."""
    cfg = cfg or settings
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = OUTPUTS_DIR / "bug_report.json"

    existing: list[dict[str, Any]] = []
    if json_path.exists():
        existing = json.loads(json_path.read_text(encoding="utf-8"))

    scenario_id = result.get("scenario_id", "")
    replaced = False
    for index, entry in enumerate(existing):
        if entry.get("scenario_id") == scenario_id:
            existing[index] = result
            replaced = True
            break

    if not replaced:
        existing.append(result)

    md_path, json_path = _write_bug_report_files(existing, cfg)
    action = "Replaced" if replaced else "Added"
    logger.info("%s bug report entry for scenario %s", action, scenario_id)
    return md_path, json_path
