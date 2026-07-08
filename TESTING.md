# Manual Test Checklist

Run these steps after configuring `.env` and starting ngrok.

## 1. Validate setup (no API calls)

```bash
python main.py --validate
```

Expect 11 scenarios loaded and required env vars marked as set.

## 2. Single test call

```bash
python main.py 01_new_patient_schedule
```

Verify:
- [ ] Call connects to +1-805-439-8008
- [ ] Bot waits for agent greeting before speaking
- [ ] Conversation sounds natural (1–3 minutes)
- [ ] `outputs/recordings/call_01_new_patient_schedule.mp3` exists (dual-channel)
- [ ] `outputs/transcripts/transcript_01_new_patient_schedule.txt` has Agent/Patient labels
- [ ] `outputs/bug_report.md` has an entry for the call

## 3. Barge-in scenario

```bash
python main.py 08_barge_in_test
```

Verify the patient interrupts politely during a long agent explanation.

## 4. Full batch

```bash
python main.py --all
```

Expect 11 calls with 10s pause between each. Total runtime ~30–45 minutes.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Call connects but bot silent | Check ngrok `DOMAIN` matches active tunnel |
| WebSocket errors | Ensure port 8000 matches `PORT` in `.env` and ngrok |
| No recording | Wait up to 2 min; Twilio processes recordings asynchronously |
| Deepgram errors | Confirm `DEEPGRAM_API_KEY` and MP3 downloaded successfully |
