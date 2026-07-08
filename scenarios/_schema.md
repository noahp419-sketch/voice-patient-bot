# Scenario Schema

Each scenario is a JSON file in this directory. The bot compiles these into OpenAI Realtime session instructions at call time.

## Required fields

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Unique scenario identifier (used in output filenames) |
| `title` | string | Human-readable scenario name |
| `persona.name` | string | Patient name used in conversation |
| `persona.voice` | string | OpenAI Realtime voice (`alloy`, `echo`, `shimmer`, `nova`, etc.) |
| `persona.personality` | string | Behavioral tone for the patient |
| `goal` | string | What the patient is trying to accomplish |
| `steering` | string | How to steer the conversation toward the test outcome |
| `max_turns` | int | Max bot speaking turns before hangup |
| `max_duration_sec` | int | Max call duration in seconds |
| `end_when` | string | Natural-language end condition guidance |

## Optional fields

| Field | Type | Description |
|-------|------|-------------|
| `facts` | object | Key-value facts the patient knows (DOB, insurance, etc.) |
| `barge_in` | bool | Enable forced interruption test (default: false) |
| `barge_in_after_sec` | float | Seconds of agent speech before forcing interrupt (default: 8) |

## Running scenarios

```bash
python main.py 01_new_patient_schedule
python main.py --all
python main.py --list
```
