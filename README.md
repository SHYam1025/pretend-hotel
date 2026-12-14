# Pretend Hotel Operations Simulator

`hotel_sim.py` is an event-driven hotel operations controller for a simulated hotel day running from **06:00 to 22:00**. It waits for an active hotel day, synchronizes room and booking state, consumes events, and makes operational decisions against the hotel API. This is an API-connected controller, not a local mock server.

## What it handles

The controller uses these API routes:

| Route | Purpose |
| --- | --- |
| `GET /status` | Check whether a hotel day is active or finished and read hotel time. |
| `GET /rooms` | Synchronize room occupancy, cleanliness, and in-progress cleaning state. |
| `GET /bookings` | Load and periodically refresh booking data. |
| `GET /events` | Poll events using an event cursor, then process arrivals, departures, changes, messages, notices, and completed work. |
| `POST /assign` | Assign or relocate a booking to a room. |
| `POST /clean` | Schedule housekeeping for a room. |
| `POST /repair` | Dispatch maintenance for a room. |
| `POST /reply` | Send a classified, drafted guest-message response, topic labels, and escalation flag. |

Room selection applies booking and comment-derived constraints such as room capacity/type, children, mobility or step-free needs, floor preferences, and specific-room requests. Cleaning and repair are scheduled from event and room state. Messages are classified with regular expressions and rule-based multilingual keyword lists; safety and refund requests are escalated. Notice handling can block rooms/floors, relocate occupants, and prioritize cleaning when the notice wording matches its rules.

## Tech stack

- Python
- `httpx` for HTTP requests, with throttling and retry/backoff handling
- Regular expressions and deterministic rules for booking-constraint parsing and message classification
- Standard-library logging to timestamped `.log` files and structured `.jsonl` event/action traces under `logs/`
- macOS notification alerts for hotel notices (terminal bell/logging remain available if the notification command is unavailable)

## Setup

Use Python 3 and install the single third-party runtime dependency, `httpx`:

```sh
python3 -m venv venv
source venv/bin/activate
python -m pip install httpx
```

Set the API credential in the environment before starting the controller:

```sh
export HOTEL_API_KEY="<your-credential>"
```

Both scripts require `HOTEL_API_KEY` from the environment and do not provide an embedded fallback. Use the endpoint and credentials provided for your practice environment. Do not put credentials in documentation or commit them; avoid placing them in shell history when possible. Rotate any credential that was previously embedded in a working copy or otherwise exposed before sharing or publishing this project. The auxiliary `manual_cli.py` uses the same environment variable.

## Run

Start the practice hotel day in the interview/practice interface, then run the controller from the project root:

```sh
python hotel_sim.py
```

The controller waits when no day is running, then polls and operates until the API reports the day finished at 22:00. It writes one timestamped log and one JSON Lines trace per run in `logs/`. The API-backed simulation must be available; running the script does not create a local hotel simulation.

`manual_cli.py` is a separate, optional one-shot utility for checking status, rooms, and bookings or manually issuing assignment, cleaning, repair, and reply requests. It uses the same `HOTEL_API_KEY` environment variable as the controller.

## What problem it solves

The project automates repetitive front-desk and facilities coordination in a changing hotel day: keeping booking and room state synchronized, choosing rooms that fit guest needs, turning over rooms after checkout, dispatching repairs, replying to common messages, escalating sensitive cases, and reacting to operational notices. The rules-based approach is intentionally inspectable, but it is not a substitute for human judgment in ambiguous or safety-critical situations.
