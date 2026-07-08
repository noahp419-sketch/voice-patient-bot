# Voice Patient Bot

Automated voice bot that calls the Pretty Good AI test line (`+1-805-439-8008`) as a simulated patient, records both sides of the conversation, transcribes calls, and generates LLM bug reports.

## Prerequisites

- Python 3.10+
- [Twilio account](https://www.twilio.com/try-twilio) with a voice-enabled phone number
- [OpenAI API key](https://platform.openai.com/) with Realtime API access
- [Deepgram API key](https://console.deepgram.com/)
- [Anthropic API key](https://console.anthropic.com/) (or use OpenAI fallback for analysis)
- [ngrok](https://ngrok.com/) (or similar tunnel) to expose your local server to Twilio

## Setup

```bash
cd voice-patient-bot
python -m venv venv

# Windows
venv\Scripts\activate
# macOS/Linux
source venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# Edit .env with your API keys and ngrok domain
```

### ngrok

In a separate terminal:

```bash
ngrok http 8000
```

Copy the ngrok hostname (e.g. `abc123.ngrok-free.app`) into `.env` as `DOMAIN` (no `https://` prefix).

## Run

List scenarios:

```bash
python main.py --list
```

Validate setup without placing calls:

```bash
python main.py --validate
```

Run one scenario:

```bash
python main.py 01_new_patient_schedule
```

Run all scenarios (10+ calls):

```bash
python main.py --all
```

## Outputs

After each call, artifacts are saved under `outputs/`:

| Path | Description |
|------|-------------|
| `outputs/recordings/call_<scenario_id>.mp3` | Dual-channel recording (both legs) |
| `outputs/transcripts/transcript_<scenario_id>.txt` | Speaker-labeled transcript |
| `outputs/transcripts/transcript_<scenario_id>.json` | Structured transcript + metadata |
| `outputs/bug_report.md` | Cumulative bug report (markdown) |
| `outputs/bug_report.json` | Cumulative bug report (JSON) |

## Environment variables

See [`.env.example`](.env.example) for all required variables.

**Important:** Use a single Twilio phone number (`PHONE_NUMBER_FROM`) for all test calls. Only call `+1-805-439-8008`.

## Project structure

```
voice-patient-bot/
  main.py              # CLI entry point
  bot/
    caller.py          # Twilio outbound calls + FastAPI media stream server
    brain.py           # Scenario -> Realtime instructions + call director
    voice.py           # OpenAI Realtime <-> Twilio audio bridge
    recorder.py        # Recording download + Deepgram transcription
  scenarios/           # JSON patient personas and test goals
  analysis/
    bug_report.py      # Post-call LLM bug detection
  outputs/             # Recordings, transcripts, bug reports
```

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for design rationale.

## Estimated cost

Typical total for 10–11 calls: **under $5** (Twilio minutes + OpenAI Realtime mini + Deepgram + analysis LLM), well within the $20 reimbursement cap.

## Submission checklist

- [ ] Public GitHub repo with working code
- [ ] 10+ full conversations (1–3 min each) with MP3 + transcripts in `outputs/`
- [ ] Bug report in `outputs/bug_report.md`
- [ ] Loom walkthrough + AI debugging video
- [ ] Submit your Twilio caller number in E.164 format
