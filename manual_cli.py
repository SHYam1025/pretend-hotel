import os
import sys
import json
import httpx

BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
API_KEY = os.getenv("HOTEL_API_KEY")
if not API_KEY:
    raise RuntimeError("HOTEL_API_KEY must be set in the environment.")
HEADERS = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}

if len(sys.argv) < 2:
    print("Usage:")
    print("  python manual_cli.py assign <booking_id> <room>")
    print("  python manual_cli.py clean <room>")
    print("  python manual_cli.py repair <room>")
    print("  python manual_cli.py reply <message_id> <escalate:true|false> <topic1,topic2> <text>")
    print("  python manual_cli.py status | rooms | bookings")
    sys.exit(1)

cmd = sys.argv[1].lower()
with httpx.Client(timeout=15.0, headers=HEADERS) as client:
    if cmd in ("status", "rooms", "bookings"):
        r = client.get(f"{BASE_URL}/{cmd}")
    elif cmd == "assign":
        r = client.post(f"{BASE_URL}/assign", json={"booking_id": sys.argv[2], "room": int(sys.argv[3])})
    elif cmd == "clean":
        r = client.post(f"{BASE_URL}/clean", json={"room": int(sys.argv[2])})
    elif cmd == "repair":
        r = client.post(f"{BASE_URL}/repair", json={"room": int(sys.argv[2])})
    elif cmd == "reply":
        esc = sys.argv[3].lower() == "true"
        topics = [t.strip() for t in sys.argv[4].split(",") if t.strip()]
        text = " ".join(sys.argv[5:])
        r = client.post(f"{BASE_URL}/reply", json={"message_id": sys.argv[2], "text": text, "topics": topics, "escalate": esc})
    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)
    print(json.dumps(r.json(), indent=2))