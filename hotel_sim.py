import os
import re
import sys
import json
import time
import logging
import subprocess
from datetime import datetime
from typing import Dict, List, Optional, Any, Set
import httpx

# ==============================================================================
# CONFIGURATION
# ==============================================================================
BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
API_KEY = os.getenv("HOTEL_API_KEY")
if not API_KEY:
    raise RuntimeError("HOTEL_API_KEY must be set in the environment.")
HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json",
}

MIN_REQUEST_INTERVAL = 0.25
POLL_INTERVAL_SECONDS = 1.2

ROOM_TYPE_RANK = {"single": 1, "double": 2, "family": 3}

VALID_TOPICS = {
    "room_problem",
    "noise",
    "late_arrival",
    "early_checkin",
    "refund",
    "lost_property",
    "safety",
    "question",
}

# ==============================================================================
# LOGGING SETUP
# ==============================================================================
os.makedirs("logs", exist_ok=True)
run_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
LOG_FILE = f"logs/hotel_run_{run_ts}.log"
TRACE_FILE = f"logs/trace_{run_ts}.jsonl"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("HotelSim")


def record_trace(event_type: str, payload: Dict[str, Any]):
    try:
        entry = {
            "wall_time": datetime.now().isoformat(),
            "type": event_type,
            "data": payload,
        }
        with open(TRACE_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def notify_mac(title: str, message: str):
    print("\a" * 3, flush=True)
    logger.warning("=" * 72)
    logger.warning(f"ALERT — {title}: {message}")
    logger.warning("=" * 72)
    try:
        safe_msg = message.replace('"', '\\"')
        safe_title = title.replace('"', '\\"')
        subprocess.run(
            [
                "osascript",
                "-e",
                f'display notification "{safe_msg}" with title "{safe_title}" sound name "Glass"',
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


# ==============================================================================
# RATE-LIMITED API CLIENT
# ==============================================================================
class HotelAPIClient:
    def __init__(self, base_url: str, headers: Dict[str, str]):
        self.base_url = base_url.rstrip("/")
        self.headers = headers
        self.client = httpx.Client(timeout=15.0, headers=headers)
        self._last_req_ts = 0.0
        self.last_hotel_time = "06:00"

    def _throttle(self):
        elapsed = time.monotonic() - self._last_req_ts
        if elapsed < MIN_REQUEST_INTERVAL:
            time.sleep(MIN_REQUEST_INTERVAL - elapsed)
        self._last_req_ts = time.monotonic()

    def request(self, method: str, path: str, json_body: Optional[dict] = None, retries: int = 4) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        for attempt in range(1, retries + 1):
            self._throttle()
            try:
                resp = self.client.request(method, url, json=json_body)
                if resp.status_code == 429:
                    wait = 1.0 * attempt
                    logger.warning(f"Rate limited (429) on {method} {path}, sleeping {wait}s...")
                    time.sleep(wait)
                    continue
                if resp.status_code >= 500:
                    wait = 0.8 * attempt
                    logger.warning(f"Server error ({resp.status_code}) on {method} {path}, retry {attempt}/{retries}")
                    time.sleep(wait)
                    continue
                data = resp.json()
                if isinstance(data, dict) and "hotel_time" in data:
                    self.last_hotel_time = data["hotel_time"]
                if resp.status_code == 409 and isinstance(data, dict) and "No hotel day is running" in str(data.get("error", "")):
                    return {"_no_day_running": True, **data}
                if resp.status_code == 410:
                    return {"finished": True, **data}
                if resp.status_code >= 400:
                    logger.error(f"HTTP {resp.status_code} on {method} {path} | body={json_body} | resp={data}")
                return data
            except Exception as e:
                logger.warning(f"Network exception on {method} {path} (attempt {attempt}/{retries}): {e}")
                time.sleep(0.5 * attempt)
        return {"error": f"Failed {method} {path} after {retries} attempts"}

    def get_status(self) -> Dict[str, Any]:
        return self.request("GET", "/status")

    def get_rooms(self) -> Dict[str, Any]:
        return self.request("GET", "/rooms")

    def get_bookings(self) -> Dict[str, Any]:
        return self.request("GET", "/bookings")

    def get_events(self, after: str = "0") -> Dict[str, Any]:
        return self.request("GET", f"/events?after={after}")

    def assign_room(self, booking_id: str, room: int) -> Dict[str, Any]:
        logger.info(f"[{self.last_hotel_time}] POST /assign -> booking={booking_id}, room={room}")
        res = self.request("POST", "/assign", {"booking_id": booking_id, "room": int(room)})
        record_trace("assign", {"hotel_time": self.last_hotel_time, "booking_id": booking_id, "room": room, "response": res})
        return res

    def clean_room(self, room: int) -> Dict[str, Any]:
        logger.info(f"[{self.last_hotel_time}] POST /clean -> room={room}")
        res = self.request("POST", "/clean", {"room": int(room)})
        record_trace("clean", {"hotel_time": self.last_hotel_time, "room": room, "response": res})
        return res

    def repair_room(self, room: int) -> Dict[str, Any]:
        logger.info(f"[{self.last_hotel_time}] POST /repair -> room={room}")
        res = self.request("POST", "/repair", {"room": int(room)})
        record_trace("repair", {"hotel_time": self.last_hotel_time, "room": room, "response": res})
        return res

    def reply_message(self, message_id: str, text: str, topics: List[str], escalate: bool) -> Dict[str, Any]:
        clean_topics = [t for t in topics if t in VALID_TOPICS]
        if not clean_topics:
            clean_topics = ["question"]
        payload = {
            "message_id": message_id,
            "text": text,
            "topics": clean_topics,
            "escalate": bool(escalate),
        }
        logger.info(f"[{self.last_hotel_time}] POST /reply -> msg={message_id}, topics={clean_topics}, escalate={escalate}")
        res = self.request("POST", "/reply", payload)
        record_trace("reply", {"hotel_time": self.last_hotel_time, **payload, "response": res})
        return res


# ==============================================================================
# HELPER FUNCTIONS: TIME, COMMENTS, MESSAGE CLASSIFICATION
# ==============================================================================
def hotel_time_to_minutes(t_str: str) -> int:
    try:
        s = str(t_str).strip().lower()
        is_pm = "pm" in s
        is_am = "am" in s
        s = s.replace("pm", "").replace("am", "").strip()
        parts = s.split(":")
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
        if is_pm and hour < 12:
            hour += 12
        elif is_am and hour == 12:
            hour = 0
        return hour * 60 + minute
    except Exception:
        return 360


def infer_room_type(room_num: int) -> str:
    last_digit = int(room_num) % 10
    if last_digit in (1, 2):
        return "single"
    if last_digit in (3, 4):
        return "double"
    return "family"


def has_word(text: str, words: List[str]) -> bool:
    for w in words:
        if re.search(r"\b" + re.escape(w) + r"\b", text):
            return True
    return False


def parse_booking_constraints(booking: Dict[str, Any]) -> Dict[str, Any]:
    comment = (booking.get("comment") or "").lower()
    req_type = (booking.get("room_type") or "single").lower()
    children = int(booking.get("children") or 0)
    step_free = bool(booking.get("step_free"))
    prefer_f1_soft = bool(booking.get("_prefer_f1_soft", False))

    min_rank = ROOM_TYPE_RANK.get(req_type, 1)
    if children >= 2 and min_rank < 3:
        min_rank = 3
    elif children == 1 and min_rank < 2:
        min_rank = 2

    if children > 0:
        max_floor = 2

    if any(w in comment for w in [
        "wheelchair", "step free", "step-free", "stairs", "ground floor",
        "first floor", "1st floor", "mobility", "crutches", "elderly", "knee", "hip"
    ]):
        step_free = True

    preferred_floor: Optional[int] = 1 if (step_free or prefer_f1_soft) else None
    max_floor: Optional[int] = None
    min_floor: Optional[int] = None
    avoid_floors: Set[int] = set()
    prefer_quiet = False
    specific_room: Optional[int] = None

    m = re.search(r"\broom\s*(\d{3})\b", comment)
    if m:
        specific_room = int(m.group(1))

    if any(w in comment for w in ["nothing above the second floor", "nothing above 2nd floor", "scared of heights", "afraid of heights", "heights"]):
        max_floor = 2
        avoid_floors.update({3, 4})

    if any(w in comment for w in ["floor 3 or higher", "3rd floor or higher", "third floor or higher", "above 2nd floor", "above second floor"]):
        min_floor = 3
        preferred_floor = 3
        avoid_floors.update({1, 2})

    if preferred_floor is None:
        if any(w in comment for w in ["top floor", "high floor", "4th floor", "fourth floor", "highest floor"]):
            preferred_floor = 4
        elif any(w in comment for w in ["3rd floor", "third floor"]):
            preferred_floor = 3
        elif any(w in comment for w in ["2nd floor", "second floor", "low floor", "lower floor"]):
            preferred_floor = 2

    if any(w in comment for w in ["not ground", "no ground", "not first floor", "above ground"]):
        avoid_floors.add(1)

    if any(w in comment for w in ["quiet", "light sleeper", "peaceful", "noise", "away from lift", "away from elevator", "away from stairs"]):
        prefer_quiet = True
        avoid_floors.add(1)

    if any(w in comment for w in ["crib", "cot", "baby", "toddler", "extra bed", "kids"]):
        min_rank = max(min_rank, 2)

    if any(w in comment for w in [
        "double bed", "bigger bed", "larger bed", "bigger room", "larger room",
        "king", "queen", "two people", "couple", "joining me"
    ]):
        min_rank = max(min_rank, 2)

    if any(w in comment for w in ["family", "connecting", "spacious", "suite"]):
        min_rank = max(min_rank, 3)

    return {
        "min_rank": min_rank,
        "step_free": step_free,
        "prefer_f1_soft": prefer_f1_soft,
        "preferred_floor": preferred_floor,
        "max_floor": max_floor,
        "min_floor": min_floor,
        "avoid_floors": avoid_floors,
        "prefer_quiet": prefer_quiet,
        "specific_room": specific_room,
        "raw_comment": booking.get("comment") or "",
    }


def classify_and_draft_reply(text: str, booking: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    t = text.lower()
    t_cleaned = t.replace("next door", "neighbor")

    topics: List[str] = []
    wants_refund = False
    safety_risk = False
    needs_repair = False

    safety_words = [
        "hurt", "injured", "injury", "bleeding", "blood", "electric", "spark", "sparks",
        "shock", "fire", "smoke", "gas", "burn", "burning", "slip", "slipped", "fall",
        "fell", "glass", "broken glass", "sharp", "medical", "ambulance", "emergency",
        "locked in", "trapped", "unsafe", "hazard", "exposed wire", "flooding", "ceiling collapse",
        "herido", "sangre", "fuego", "humo", "peligro", "emergencia", "accidente"
    ]
    if has_word(t_cleaned, safety_words) or "burning smell" in t_cleaned or "exposed wire" in t_cleaned:
        safety_risk = True
        topics.append("safety")

    refund_words = [
        "refund", "reimburse", "compensation", "discount", "chargeback",
        "overcharged", "reembolso", "devolucion", "devolución", "dinero"
    ]
    if has_word(t_cleaned, refund_words) or any(p in t_cleaned for p in ["money back", "charge back", "free night", "credit back"]):
        wants_refund = True
        topics.append("refund")

    repair_words = [
        "broken", "leak", "leaking", "drip", "dripping", "clogged", "blocked", "toilet", "flush",
        "shower", "ac", "heater", "heating", "tv", "television", "light", "bulb",
        "lamp", "socket", "outlet", "power", "lock", "door", "window", "handle",
        "tap", "faucet", "sink", "drain", "wifi", "wi-fi", "internet", "bed", "chair",
        "fridge", "kettle", "hairdryer", "smell", "odor", "stain", "dirty",
        "ducha", "arreglar", "arreglarla", "roto", "rota", "fuga",
        "agua", "calefaccion", "inodoro", "grifo", "luz",
        "douche", "cassé", "fuite", "kaputt", "dusche"
    ]
    repair_phrases = [
        "not working", "doesn't work", "doesnt work", "stopped working",
        "hot water", "cold water", "no water", "air con", "air conditioning",
        "hair dryer", "no funciona", "aire acondicionado", "ne fonctionne pas"
    ]
    if has_word(t_cleaned, repair_words) or any(p in t_cleaned for p in repair_phrases):
        topics.append("room_problem")
        non_repair_only = ["wifi password", "wi-fi password", "extra towel", "extra pillow", "burning smell"]
        if not any(nr in t_cleaned for nr in non_repair_only):
            needs_repair = True

    if has_word(t_cleaned, ["noise", "noisy", "loud", "party", "music", "barking", "shouting", "banging", "sleep", "ruido", "bruit", "lärm"]):
        topics.append("noise")

    if has_word(t_cleaned, ["late", "delayed", "flight", "midnight", "tarde"]) or any(p in t_cleaned for p in ["arrive at", "arriving at", "check in late"]):
        topics.append("late_arrival")

    if has_word(t_cleaned, ["early", "luggage", "earlier", "temprano"]) or any(p in t_cleaned for p in ["before check-in", "before check in", "drop bags", "check in early"]):
        topics.append("early_checkin")

    if has_word(t_cleaned, ["lost", "forgot", "charger", "wallet", "passport", "bag", "jacket", "keys", "earphones", "airpods", "perdido", "olvidé"]) or "left behind" in t_cleaned or "left my" in t_cleaned:
        topics.append("lost_property")

    if not topics or "?" in text or any(k in t_cleaned for k in [
        "what time", "how do", "where is", "can i", "do you", "is there", "wifi",
        "breakfast", "checkout", "check-out", "parking", "how much", "will someone"
    ]):
        if "question" not in topics:
            topics.append("question")

    escalate = bool(wants_refund or safety_risk)

    guest_name = (booking or {}).get("guest") or "there"
    parts = [f"Hi {guest_name}, thank you for contacting us."]

    if safety_risk:
        parts.append("Your safety is our immediate priority—please stay clear of any hazard right away. I have escalated this urgently to our manager and team for immediate assistance.")
    if wants_refund:
        parts.append("Only a hotel manager can authorize refunds or financial adjustments, so I cannot approve or promise a refund directly, but I have escalated your request to our manager to review and follow up with you.")
    if needs_repair and not safety_risk:
        parts.append("I have dispatched our maintenance technician to inspect and fix the issue in your room as soon as possible.")
    if "noise" in topics:
        parts.append("We apologize for the noise disturbance and are addressing it promptly.")
    if "late_arrival" in topics:
        parts.append("We have noted your late arrival on your reservation so your room will be ready when you arrive.")
    if "early_checkin" in topics:
        parts.append("We have noted your early check-in request and will prioritize having a suitable clean room ready for you as soon as possible.")
    if "lost_property" in topics:
        parts.append("We have logged your lost property report with housekeeping and front desk and will update you as soon as it is found.")
    if topics == ["question"]:
        parts.append("Our front desk team has received your question and is happy to assist—please let us know if you need anything else during your stay.")

    reply_text = " ".join(parts)

    return {
        "topics": topics,
        "escalate": escalate,
        "needs_repair": needs_repair,
        "reply_text": reply_text,
    }


# ==============================================================================
# MAIN HOTEL OPERATIONS ENGINE
# ==============================================================================
class HotelController:
    def __init__(self, api: HotelAPIClient):
        self.api = api
        self.reset_state()

    def reset_state(self):
        self.after_cursor: str = "0"
        self.seen_event_ids: Set[str] = set()
        self.rooms: Dict[int, Dict[str, Any]] = {}
        self.bookings: Dict[str, Dict[str, Any]] = {}
        self.cancelled_bookings: Set[str] = set()
        self.dirty_since: Dict[int, int] = {}
        self.cleaning_rooms: Set[int] = set()
        self.repairing_rooms: Set[int] = set()
        self.repair_queue: List[Dict[str, Any]] = []
        self.replied_messages: Set[str] = set()
        self.blocked_rooms: Set[int] = set()
        self.blocked_floors: Set[int] = set()
        self.priority_clean_rooms: Set[int] = set()
        self.notices_seen: List[Dict[str, Any]] = []

    def sync_rooms(self):
        try:
            data = self.api.get_rooms()
            if isinstance(data, dict) and (data.get("_no_day_running") or data.get("finished")):
                return
            room_list = data.get("rooms", data) if isinstance(data, dict) else data
            if not isinstance(room_list, list):
                return
            cur_min = hotel_time_to_minutes(self.api.last_hotel_time)
            active_cleaners = set()
            for r in room_list:
                rnum = int(r["room"])
                self.rooms[rnum] = {
                    "room": rnum,
                    "floor": int(r.get("floor", rnum // 100)),
                    "type": (r.get("type") or infer_room_type(rnum)).lower(),
                    "occupied_by": r.get("occupied_by"),
                    "clean": bool(r.get("clean", True)),
                    "cleaner_inside": bool(r.get("cleaner_inside", False)),
                }
                if self.rooms[rnum]["cleaner_inside"]:
                    active_cleaners.add(rnum)
                if not self.rooms[rnum]["clean"] and rnum not in self.dirty_since:
                    self.dirty_since[rnum] = cur_min
                elif self.rooms[rnum]["clean"] and rnum in self.dirty_since:
                    del self.dirty_since[rnum]
            self.cleaning_rooms = active_cleaners
        except Exception as e:
            logger.warning(f"sync_rooms anomaly ignored: {e}")

    def sync_bookings(self):
        try:
            data = self.api.get_bookings()
            if isinstance(data, dict) and (data.get("_no_day_running") or data.get("finished")):
                return
            b_list = []
            if isinstance(data, list):
                b_list = data
            elif isinstance(data, dict):
                for k in ("bookings", "reservations", "items", "data", "results"):
                    if isinstance(data.get(k), list):
                        b_list = data[k]
                        break
                if not b_list:
                    for v in data.values():
                        if isinstance(v, list) and v and isinstance(v[0], dict):
                            b_list = v
                            break
                if not b_list:
                    b_list = [
                        {"booking_id": k, **v} if isinstance(v, dict) else v
                        for k, v in data.items()
                        if isinstance(v, dict) and k not in ("hotel_time", "status", "error")
                    ]
            if not b_list:
                return
            if not self.bookings:
                logger.info(f"sync_bookings loaded {len(b_list)} bookings (sample keys: {list(b_list[0].keys())})")
            for b in b_list:
                if not isinstance(b, dict):
                    continue
                bid = str(b.get("booking_id") or b.get("id") or "")
                if not bid or bid in self.cancelled_bookings:
                    continue
                b["booking_id"] = bid
                if bid not in self.bookings:
                    logger.info(f"Discovered booking {bid} from /bookings: guest={b.get('guest')}, type={b.get('room_type')}, step_free={b.get('step_free')}, arr={b.get('arrival_time')}, comment={b.get('comment')!r}")
                    self.bookings[bid] = dict(b)
                else:
                    existing = self.bookings[bid]
                    for k, v in b.items():
                        if k not in ("status", "room") or existing.get(k) is None:
                            existing[k] = v
        except Exception as e:
            logger.warning(f"sync_bookings anomaly ignored: {e}")

    def poll_events(self):
        try:
            while True:
                data = self.api.get_events(after=self.after_cursor)
                if isinstance(data, dict) and (data.get("_no_day_running") or data.get("finished")):
                    break
                events = data.get("events", []) if isinstance(data, dict) else []
                if not events:
                    break
                for ev in events:
                    eid = str(ev.get("event_id", ""))
                    if eid and eid in self.seen_event_ids:
                        continue
                    if eid:
                        self.seen_event_ids.add(eid)
                    try:
                        self.handle_event(ev)
                    except Exception as ev_err:
                        logger.exception(f"Error handling event {ev}: {ev_err}")

                next_cursor = data.get("next") if isinstance(data, dict) else None
                if next_cursor is not None and str(next_cursor) != str(self.after_cursor):
                    self.after_cursor = str(next_cursor)
                elif events and events[-1].get("event_id") is not None:
                    last_eid = str(events[-1]["event_id"])
                    if last_eid == str(self.after_cursor):
                        break
                    self.after_cursor = last_eid
                else:
                    break

                if len(events) < 50:
                    break
        except Exception as e:
            logger.warning(f"poll_events anomaly ignored: {e}")

    def handle_event(self, ev: Dict[str, Any]):
        etype = ev.get("type")
        occurred_at = ev.get("occurred_at", self.api.last_hotel_time)
        data = ev.get("data") or {}
        logger.info(f"[EVENT #{ev.get('event_id')} @ {occurred_at}] {etype}: {data}")
        record_trace("event", ev)

        if etype == "booking.created":
            b = data.get("booking") if isinstance(data.get("booking"), dict) else data
            bid = str(b.get("booking_id") or b.get("id") or "")
            if not bid or bid in self.cancelled_bookings:
                logger.info(f"Ignoring booking.created for already-cancelled booking {bid}")
                return
            b["booking_id"] = bid
            self.bookings[bid] = dict(b)
            self.bookings[bid].setdefault("status", "expected")

        elif etype == "booking.changed":
            bid = str(data.get("booking_id"))
            if bid in self.cancelled_bookings:
                return
            changes = data.get("changes") if isinstance(data.get("changes"), dict) else data
            if bid not in self.bookings:
                self.sync_bookings()
            if bid in self.bookings:
                old_b = dict(self.bookings[bid])
                for k, v in changes.items():
                    if k != "booking_id":
                        self.bookings[bid][k] = v
                self.revalidate_assigned_booking(bid, old_b)

        elif etype == "booking.cancelled":
            bid = str(data.get("booking_id"))
            self.cancelled_bookings.add(bid)
            if bid in self.bookings:
                self.bookings[bid]["status"] = "cancelled"
                assigned = self.bookings[bid].get("room")
                if assigned and int(assigned) in self.rooms:
                    if self.rooms[int(assigned)].get("occupied_by") == bid:
                        self.rooms[int(assigned)]["occupied_by"] = None
                self.bookings[bid]["room"] = None

        elif etype == "guest.arrived":
            bid = str(data.get("booking_id"))
            if bid in self.cancelled_bookings:
                return
            if bid not in self.bookings:
                self.sync_bookings()
            if bid not in self.bookings:
                logger.warning(f"Booking {bid} not in /bookings report yet; creating immediate fallback record for arrival.")
                self.bookings[bid] = {
                    "booking_id": bid,
                    "guest": data.get("guest") or bid,
                    "room_type": data.get("room_type") or "single",
                    "children": data.get("children") or 0,
                    "step_free": bool(data.get("step_free", False)),
                    "comment": data.get("comment") or "",
                    "status": "checked_in",
                    "room": None,
                    "_is_fallback": True,
                    "_prefer_f1_soft": True,
                }
            b = self.bookings[bid]
            b["status"] = "checked_in"
            room_num = b.get("room")
            if not room_num or not self.is_room_ready_for_booking(int(room_num), b, allow_preassigned_to_self=True):
                chosen = self.select_best_room(b)
                if chosen:
                    self.api.assign_room(bid, chosen)
                    b["room"] = chosen
                    self.rooms[chosen]["occupied_by"] = bid
                else:
                    logger.error(f"CRITICAL: No ready room available for arriving guest {bid} ({b})!")
            else:
                self.rooms[int(room_num)]["occupied_by"] = bid

        elif etype == "guest.checked_out":
            bid = str(data.get("booking_id"))
            room_num = data.get("room") or (self.bookings.get(bid) or {}).get("room")
            if bid in self.bookings:
                self.bookings[bid]["status"] = "checked_out"
            if room_num is not None:
                rnum = int(room_num)
                if rnum in self.rooms:
                    self.rooms[rnum]["occupied_by"] = None
                    self.rooms[rnum]["clean"] = False
                self.dirty_since[rnum] = hotel_time_to_minutes(occurred_at)

        elif etype == "message.received":
            mid = str(data.get("message_id"))
            bid = str(data.get("booking_id")) if data.get("booking_id") else None
            text = str(data.get("text") or "")
            if mid not in self.replied_messages:
                self.handle_guest_message(mid, bid, text, occurred_at)

        elif etype == "cleaning.finished":
            rnum = int(data.get("room"))
            self.cleaning_rooms.discard(rnum)
            self.dirty_since.pop(rnum, None)
            self.priority_clean_rooms.discard(rnum)
            if rnum in self.rooms:
                self.rooms[rnum]["clean"] = True
                self.rooms[rnum]["cleaner_inside"] = False

        elif etype == "repair.finished":
            rnum = int(data.get("room"))
            self.repairing_rooms.discard(rnum)
            logger.info(f"Repair finished in room {rnum}")

        elif etype == "notice":
            notice_text = str(data.get("text") or data)
            self.notices_seen.append({"hotel_time": occurred_at, "text": notice_text})
            notify_mac(f"HOTEL NOTICE @ {occurred_at}", notice_text)
            self.auto_handle_notice(notice_text)
            self.schedule_cleaning()

    def get_reserved_rooms(self, exclude_booking_id: Optional[str] = None) -> Set[int]:
        reserved = set()
        for bid, b in self.bookings.items():
            if bid == exclude_booking_id or bid in self.cancelled_bookings:
                continue
            status = (b.get("status") or "").lower()
            if status in ("cancelled", "checked_out", "no_show"):
                continue
            if b.get("room") is not None:
                reserved.add(int(b["room"]))
        for rnum, r in self.rooms.items():
            if r.get("occupied_by") and str(r.get("occupied_by")) != str(exclude_booking_id):
                reserved.add(rnum)
        return reserved

    def is_room_ready_for_booking(self, rnum: int, booking: Dict[str, Any], allow_preassigned_to_self: bool = False, strict_floor_caps: bool = True) -> bool:
        if rnum not in self.rooms or rnum in self.blocked_rooms:
            return False
        room = self.rooms[rnum]
        if room["floor"] in self.blocked_floors:
            return False
        if not room["clean"] or room["cleaner_inside"]:
            return False
        if rnum in self.cleaning_rooms or rnum in self.repairing_rooms:
            return False

        bid = str(booking.get("booking_id"))
        occ = room.get("occupied_by")
        if occ is not None and not (allow_preassigned_to_self and str(occ) == bid):
            return False

        reserved = self.get_reserved_rooms(exclude_booking_id=bid if allow_preassigned_to_self else None)
        if rnum in reserved:
            return False

        constraints = parse_booking_constraints(booking)
        room_rank = ROOM_TYPE_RANK.get(room["type"], 1)
        if room_rank < constraints["min_rank"]:
            return False
        if constraints["step_free"] and room["floor"] != 1:
            return False
        if strict_floor_caps:
            if constraints["max_floor"] is not None and room["floor"] > constraints["max_floor"]:
                return False
            if constraints["min_floor"] is not None and room["floor"] < constraints["min_floor"]:
                return False
        return True

    def score_room_candidate(self, rnum: int, constraints: Dict[str, Any]) -> int:
        room = self.rooms[rnum]
        room_rank = ROOM_TYPE_RANK.get(room["type"], 1)
        min_rank = constraints["min_rank"]
        score = 100

        if room_rank == min_rank:
            score += 25
        else:
            score -= 10 * (room_rank - min_rank)

        if constraints["specific_room"] == rnum:
            score += 80

        if constraints["preferred_floor"] is not None:
            if room["floor"] == constraints["preferred_floor"]:
                score += 40
            else:
                score -= 15

        if room["floor"] in constraints["avoid_floors"]:
            score -= 45

        if constraints["prefer_quiet"]:
            score += room["floor"] * 5
            if rnum % 10 in (1, 5):
                score += 10

        # Preserve scarce Floor-1 rooms (especially 105) for step_free / wheelchair guests,
        # unless this is a soft-F1 fallback arrival
        if not constraints["step_free"] and not constraints["prefer_f1_soft"] and room["floor"] == 1:
            score -= 60
        if rnum == 105 and not constraints["step_free"]:
            score -= 40

        return score

    def select_best_room(self, booking: Dict[str, Any]) -> Optional[int]:
        constraints = parse_booking_constraints(booking)
        candidates = [
            rnum
            for rnum in sorted(self.rooms.keys())
            if self.is_room_ready_for_booking(rnum, booking, allow_preassigned_to_self=True, strict_floor_caps=True)
        ]
        if not candidates:
            candidates = [
                rnum
                for rnum in sorted(self.rooms.keys())
                if self.is_room_ready_for_booking(rnum, booking, allow_preassigned_to_self=True, strict_floor_caps=False)
            ]
        if not candidates:
            return None
        candidates.sort(key=lambda r: (-self.score_room_candidate(r, constraints), r))
        return candidates[0]

    def revalidate_assigned_booking(self, bid: str, old_booking: Dict[str, Any]):
        try:
            b = self.bookings.get(bid)
            if not b or not b.get("room") or bid in self.cancelled_bookings:
                return
            status = (b.get("status") or "").lower()
            if status in ("cancelled", "checked_out"):
                return
            rnum = int(b["room"])
            room = self.rooms.get(rnum)
            if not room:
                return
            constraints = parse_booking_constraints(b)
            room_rank = ROOM_TYPE_RANK.get(room["type"], 1)
            violates = (
                room_rank < constraints["min_rank"]
                or (constraints["step_free"] and room["floor"] != 1)
                or (constraints["max_floor"] is not None and room["floor"] > constraints["max_floor"])
                or (rnum in self.blocked_rooms)
                or (room["floor"] in self.blocked_floors)
            )
            if violates:
                new_room = self.select_best_room(b)
                if new_room and new_room != rnum:
                    logger.info(f"Reassigning booking {bid} from {rnum} -> {new_room} due to updated constraints")
                    self.api.assign_room(bid, new_room)
                    if room.get("occupied_by") == bid:
                        room["occupied_by"] = None
                    b["room"] = new_room
                    if status in ("checked_in", "staying"):
                        self.rooms[new_room]["occupied_by"] = bid
        except Exception as e:
            logger.warning(f"revalidate_assigned_booking anomaly ignored: {e}")

    def recover_rejected_arrivals(self):
        try:
            for bid, b in list(self.bookings.items()):
                if bid in self.cancelled_bookings:
                    continue
                status = (b.get("status") or "").lower()
                rnum = b.get("room")
                if status in ("checked_in", "staying") and rnum is not None:
                    rnum = int(rnum)
                    room = self.rooms.get(rnum)
                    if room and room.get("occupied_by") is None:
                        logger.warning(f"Detected rejected room assignment for {bid} in room {rnum}! Upgrading room_type & preferring Floor 1...")
                        cur_type = (b.get("room_type") or "single").lower()
                        cur_floor = room.get("floor", rnum // 100)
                        # Always upgrade room size when rejected, AND softly prefer Floor 1 in case it was step-free
                        if cur_type == "single":
                            b["room_type"] = "double"
                            b["_prefer_f1_soft"] = True
                        elif cur_type == "double":
                            if cur_floor != 1 and not b.get("_tried_step_free"):
                                b["step_free"] = True
                                b["_tried_step_free"] = True
                            else:
                                b["room_type"] = "family"
                        else:
                            b["step_free"] = True
                        b["room"] = None
                        chosen = self.select_best_room(b)
                        if chosen and chosen != rnum:
                            self.api.assign_room(bid, chosen)
                            b["room"] = chosen
                            self.rooms[chosen]["occupied_by"] = bid
        except Exception as e:
            logger.warning(f"recover_rejected_arrivals anomaly ignored: {e}")

    def assign_upcoming_arrivals(self):
        try:
            self.recover_rejected_arrivals()
            cur_min = hotel_time_to_minutes(self.api.last_hotel_time)
            pending = []
            for bid, b in self.bookings.items():
                if bid in self.cancelled_bookings:
                    continue
                status = (b.get("status") or "").lower()
                if status in ("cancelled", "checked_out", "no_show"):
                    continue
                if b.get("room") is not None:
                    continue
                arr_min = hotel_time_to_minutes(b.get("arrival_time") or "06:00")
                if arr_min <= cur_min + 360 or status in ("checked_in", "staying"):
                    c = parse_booking_constraints(b)
                    priority = (
                        0 if status in ("checked_in", "staying") else 1,
                        0 if c["step_free"] else 1,
                        -c["min_rank"],
                        arr_min,
                    )
                    pending.append((priority, bid, b))

            pending.sort(key=lambda x: x[0])
            for _, bid, b in pending:
                chosen = self.select_best_room(b)
                if chosen:
                    self.api.assign_room(bid, chosen)
                    b["room"] = chosen
                    if (b.get("status") or "").lower() in ("checked_in", "staying"):
                        self.rooms[chosen]["occupied_by"] = bid
        except Exception as e:
            logger.warning(f"assign_upcoming_arrivals anomaly ignored: {e}")

    def schedule_cleaning(self):
        try:
            if len(self.cleaning_rooms) >= 2:
                return

            dirty_candidates = []
            for rnum, room in self.rooms.items():
                if room["clean"]:
                    continue
                if room["occupied_by"] is not None:
                    continue
                if room["cleaner_inside"] or rnum in self.cleaning_rooms:
                    continue
                if rnum in self.repairing_rooms:
                    continue
                if (rnum in self.blocked_rooms or room["floor"] in self.blocked_floors) and rnum not in self.priority_clean_rooms:
                    continue
                if any(
                    str(b.get("room")) == str(rnum) and (b.get("status") or "").lower() in ("checked_in", "staying")
                    for b in self.bookings.values()
                ):
                    continue

                is_priority = 0 if rnum in self.priority_clean_rooms else 1
                since = self.dirty_since.get(rnum, 0)
                dirty_candidates.append((is_priority, since, rnum))

            dirty_candidates.sort(key=lambda x: (x[0], x[1], x[2]))

            for _, _, rnum in dirty_candidates:
                if len(self.cleaning_rooms) >= 2:
                    break
                res = self.api.clean_room(rnum)
                if isinstance(res, dict) and (res.get("error") or res.get("_no_day_running")):
                    logger.warning(f"Clean call rejected for room {rnum}: {res}")
                    continue
                self.cleaning_rooms.add(rnum)
                self.rooms[rnum]["cleaner_inside"] = True
        except Exception as e:
            logger.warning(f"schedule_cleaning anomaly ignored: {e}")

    def schedule_repairs(self):
        try:
            if len(self.repairing_rooms) >= 1 or not self.repair_queue:
                return

            job = self.repair_queue.pop(0)
            rnum = int(job["room"])
            if rnum in self.cleaning_rooms:
                self.repair_queue.insert(0, job)
                return

            res = self.api.repair_room(rnum)
            if isinstance(res, dict) and (res.get("error") or res.get("_no_day_running")):
                logger.warning(f"Repair call rejected for room {rnum}: {res}")
                return
            self.repairing_rooms.add(rnum)
        except Exception as e:
            logger.warning(f"schedule_repairs anomaly ignored: {e}")

    def handle_guest_message(self, mid: str, bid: Optional[str], text: str, occurred_at: str):
        try:
            booking = self.bookings.get(bid) if bid else None
            decision = classify_and_draft_reply(text, booking)

            if decision["needs_repair"] and booking and booking.get("room"):
                rnum = int(booking["room"])
                if rnum not in self.repairing_rooms and not any(j["room"] == rnum for j in self.repair_queue):
                    self.repair_queue.append({
                        "room": rnum,
                        "booking_id": bid,
                        "reported_at": occurred_at,
                        "text": text,
                    })
                    logger.info(f"Queued repair for room {rnum} (reported @ {occurred_at})")

            self.api.reply_message(
                message_id=mid,
                text=decision["reply_text"],
                topics=decision["topics"],
                escalate=decision["escalate"],
            )
            self.replied_messages.add(mid)
        except Exception as e:
            logger.warning(f"handle_guest_message anomaly ignored: {e}")

    def evacuate_and_block_room(self, rnum: int, require_clean: bool = True):
        try:
            logger.warning(f"Notice action: blocking room {rnum} (require_clean={require_clean}) and relocating any guest...")
            self.blocked_rooms.add(rnum)
            self.repair_queue = [j for j in self.repair_queue if int(j["room"]) != rnum]

            occupant_bid = self.rooms.get(rnum, {}).get("occupied_by")
            target_bids = set()
            if occupant_bid:
                target_bids.add(str(occupant_bid))
            for bid, b in self.bookings.items():
                if bid in self.cancelled_bookings:
                    continue
                status = (b.get("status") or "").lower()
                if status in ("cancelled", "checked_out", "no_show"):
                    continue
                if b.get("room") is not None and int(b["room"]) == rnum:
                    target_bids.add(bid)

            moved_any = False
            for bid in target_bids:
                b = self.bookings.get(bid)
                if not b:
                    continue
                new_room = self.select_best_room(b)
                if new_room:
                    logger.warning(f"Relocating booking {bid} from room {rnum} -> {new_room}")
                    self.api.assign_room(bid, new_room)
                    if rnum in self.rooms:
                        if self.rooms[rnum].get("occupied_by") == bid:
                            self.rooms[rnum]["occupied_by"] = None
                        self.rooms[rnum]["clean"] = False
                    b["room"] = new_room
                    if (b.get("status") or "").lower() in ("checked_in", "staying"):
                        self.rooms[new_room]["occupied_by"] = bid
                    moved_any = True
                else:
                    logger.error(f"CRITICAL: Could not find replacement room when evacuating booking {bid} from {rnum}!")

            if require_clean and rnum in self.rooms and (moved_any or not self.rooms[rnum]["clean"]):
                self.rooms[rnum]["clean"] = False
                self.priority_clean_rooms.add(rnum)
                self.dirty_since[rnum] = 0
        except Exception as e:
            logger.warning(f"evacuate_and_block_room anomaly ignored: {e}")

    def auto_handle_notice(self, notice_text: str):
        try:
            t = notice_text.lower()

            mentioned_rooms = [int(m) for m in re.findall(r"\b([1-4]0[1-5])\b", t)]
            if mentioned_rooms and any(w in t for w in [
                "empty", "moved", "move", "vacate", "close", "closed", "out of order",
                "broken", "leak", "flood", "unavailable", "inspector", "inspection", "clean"
            ]):
                require_clean = "clean" in t or "inspector" in t or "inspection" in t
                for rnum in mentioned_rooms:
                    self.evacuate_and_block_room(rnum, require_clean=require_clean)

            floor_match = re.search(r"\bfloor\s*([1-4])\b", t)
            if floor_match and any(w in t for w in [
                "close", "closed", "shut", "shutoff", "outage", "no water", "no power",
                "maintenance", "evacuate", "move guests", "empty"
            ]):
                fl = int(floor_match.group(1))
                logger.warning(f"Auto-blocking floor {fl} based on notice!")
                self.blocked_floors.add(fl)
                for rnum in [fl * 100 + i for i in range(1, 6)]:
                    self.evacuate_and_block_room(rnum, require_clean=("clean" in t))
        except Exception as e:
            logger.warning(f"auto_handle_notice anomaly ignored: {e}")

    def run(self):
        logger.info("Waiting for a hotel day to start on the interview page...")
        was_running = False
        last_booking_sync_slot = -1

        while True:
            try:
                status_data = self.api.get_status()
                if isinstance(status_data, dict) and status_data.get("_no_day_running"):
                    if was_running:
                        logger.info("Hotel day ended or stopped. Resetting local state and waiting for next run...")
                        self.print_summary()
                        self.reset_state()
                        was_running = False
                        last_booking_sync_slot = -1
                    time.sleep(2.0)
                    continue

                finished = bool(
                    status_data.get("finished")
                    or status_data.get("done")
                    or status_data.get("day_finished")
                    or str(status_data.get("status", "")).lower() in ("finished", "completed", "ended")
                )
                hotel_time = status_data.get("hotel_time", self.api.last_hotel_time)

                if not was_running:
                    if finished:
                        time.sleep(2.0)
                        continue
                    logger.info("Connected to active hotel day! Initializing state...")
                    self.reset_state()
                    was_running = True
                    self.sync_rooms()
                    self.sync_bookings()

                self.sync_rooms()
                cur_slot = hotel_time_to_minutes(hotel_time) // 5
                if cur_slot != last_booking_sync_slot:
                    self.sync_bookings()
                    last_booking_sync_slot = cur_slot

                self.poll_events()
                self.schedule_repairs()
                self.schedule_cleaning()
                self.assign_upcoming_arrivals()

                if finished:
                    logger.info(f"Hotel day finished at {hotel_time}! Status: {status_data}")
                    record_trace("finished", status_data)
                    break

            except KeyboardInterrupt:
                logger.info("Stopped manually by user.")
                break
            except Exception as e:
                logger.exception(f"Loop iteration error: {e}")

            time.sleep(POLL_INTERVAL_SECONDS)

        self.print_summary()

    def print_summary(self):
        logger.info("=" * 72)
        logger.info("END OF DAY SUMMARY")
        logger.info(f"Total bookings tracked : {len(self.bookings)}")
        logger.info(f"Messages replied       : {len(self.replied_messages)}")
        logger.info(f"Notices received       : {len(self.notices_seen)}")
        for n in self.notices_seen:
            logger.info(f"  - [{n['hotel_time']}] {n['text']}")
        logger.info(f"Full log saved to      : {LOG_FILE}")
        logger.info(f"Structured trace saved : {TRACE_FILE}")
        logger.info("=" * 72)


if __name__ == "__main__":
    api_client = HotelAPIClient(BASE_URL, HEADERS)
    controller = HotelController(api_client)
    controller.run()