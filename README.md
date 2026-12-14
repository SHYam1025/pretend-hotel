# Pretend Hotel Operations Simulator

![Python](https://img.shields.io/badge/Python-3.x-blue) ![API](https://img.shields.io/badge/Integration-Hotel%20API-informational) ![Dependency](https://img.shields.io/badge/HTTP-client-httpx-lightgrey)

> **At a glance:** An event-driven Python controller for API-backed hotel operations from **06:00–22:00**. It coordinates room assignments, housekeeping, maintenance, guest replies, and operational notices.
>
> **Runtime:** Python 3 · `httpx` · regex/rule-based decisions · `.log` and `.jsonl` traces

This project operates against the configured hotel API; it is **not** a local simulator or API server. See the [engineering report](REPORT.md) for practice-run results, observed edge cases, and hardening recommendations.

## Quick start

From the project root, create and activate a virtual environment, then install the declared dependency:

```sh
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
```

Provide the practice API credential through the environment only. Do not paste a real credential into source code, documentation, or a committed file:

```sh
export HOTEL_API_KEY="<your-practice-credential>"
```

Start the hotel day in the practice interface, then run the controller:

```sh
python hotel_sim.py
```

The controller waits until a day is active and stops when the API reports completion at 22:00. Both `hotel_sim.py` and the optional `manual_cli.py` require `HOTEL_API_KEY`; neither has a code-level fallback. Rotate any credential previously exposed in a working copy, terminal history, or public repository.

## What it does

- Synchronizes hotel status, room inventory, bookings, and event updates.
- Selects rooms using room type/capacity, children, step-free or mobility needs, floor preferences, and related booking comments.
- Schedules room cleaning after checkouts and queues maintenance from room-problem messages.
- Classifies guest messages with regular expressions and multilingual keyword/rule lists, drafts replies, and escalates safety or refund/financial cases.
- Alerts on mid-day notices and applies room/floor blocks, relocation, and priority-cleaning actions when notice text matches the implemented rules.

These are deterministic heuristics, not a general language-understanding or policy engine; ambiguous and safety-critical cases still need human oversight.

## Architecture and state flow

```text
Hotel API
	│  GET /status, /rooms, /bookings, /events?after=cursor
	▼
HotelAPIClient ── throttling, timeout, bounded retries
	▼
HotelController ── synchronize state; deduplicate and handle events
	├── bookings ── parse constraints ── score eligible rooms ── POST /assign
	├── checkouts/notices ── housekeeping queue ── POST /clean
	├── guest messages ── classify/draft ── optional repair queue ── POST /reply, /repair
	└── notice rules ── alert, block inventory, relocate, prioritize cleaning
			 │
			 └── timestamped logs/hotel_run_*.log and logs/trace_*.jsonl
```

`HotelAPIClient` serializes calls with a **0.25-second minimum request interval** and a **15-second HTTP timeout**. The controller polls on a **1.2-second loop**, synchronizes rooms each pass, refreshes bookings every five hotel-time minutes, and advances an event cursor while tracking seen event IDs in process memory. Room scoring ranks candidates after availability and hard-constraint checks; Floor-1 rooms are preferentially preserved for step-free guests. Housekeeping tracks up to two concurrent cleaning jobs; repair scheduling tracks one at a time.

### API routes

| Method and route | Use |
| --- | --- |
| `GET /status` | Detect an active or finished day and read hotel time. |
| `GET /rooms` | Refresh occupancy, cleanliness, and cleaner state. |
| `GET /bookings` | Load and periodically refresh booking records. |
| `GET /events?after=<cursor>` | Read events after the current cursor. Events drive arrival/departure, booking-change, message, notice, and completed-work handling. |
| `POST /assign` | Assign or relocate a booking to a room. |
| `POST /clean` | Request housekeeping for a room. |
| `POST /repair` | Request maintenance for a room. |
| `POST /reply` | Send a drafted message, topic labels, and escalation flag. |

### Reliability, tracing, and known limits

- HTTP 429 responses are retried up to four attempts with a linear wait of one second per attempt number. HTTP 5xx responses are retried up to four attempts with a linear wait of 0.8 seconds per attempt number. Network exceptions are retried up to four attempts with a linear wait of 0.5 seconds per attempt number. Exhausted attempts return an error result; these are bounded retries, not exponential backoff.
- The retry wrapper is also used for state-changing `POST` requests. If a server performs an operation but its response is lost or returned as a 5xx, a retry can repeat the operation; the client does not add idempotency keys.
- Hotel notices are logged and trigger a terminal alert; on macOS, the program also attempts a system notification. Notice parsing is heuristic and only acts on recognized room numbers or explicit floor closure/outage wording. For example, lift-access rules expressed in natural language may not be enforced correctly.
- Room availability and assignment updates are local, in-memory decisions against API state, so concurrent occupancy or rejected assignments can cause contention. Reply de-duplication state is also in memory and does not persist across process restarts.
- Each run creates a timestamped `.log` file and JSON Lines `.jsonl` trace in `logs/`. The `logs/` directory is ignored by Git because traces can contain guest and message data. The final practice run and detailed deadline, occupancy, mobility/capacity, and message-classification edge cases are described in [REPORT.md](REPORT.md).

In the recorded final practice run, the lift notice set a **16:48** move-by deadline; a clean started at **16:26** and finished at **16:56**, and the trace did not establish that this clean was the required relocation. The same run showed room-occupancy contention and classification misses (a lost-ring report was routed to repair, while an indirect bill concern was not classified as a refund). Mobility requirements such as crutches/step-free access must also remain compatible with capacity needs such as additional companions.

## Optional manual API client

`manual_cli.py` provides one-shot `status`, `rooms`, and `bookings` queries, plus `assign`, `clean`, `repair`, and `reply` commands. It uses the same environment-provided `HOTEL_API_KEY`. With the key set, invoke it without arguments to print its usage:

```sh
python manual_cli.py
```

## Project files

- `hotel_sim.py` — event-driven controller and API client
- `manual_cli.py` — optional one-shot command-line client
- `requirements.txt` — third-party Python dependencies
- `REPORT.md` — engineering notes and practice-run findings
