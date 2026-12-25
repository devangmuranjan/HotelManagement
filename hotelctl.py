#!/usr/bin/env python3
"""Manual control for the hotel API — for intervening by hand during a run.

Examples:
    python3 hotelctl.py status
    python3 hotelctl.py rooms
    python3 hotelctl.py bookings
    python3 hotelctl.py events 0
    python3 hotelctl.py assign BOOKING_ID 205
    python3 hotelctl.py clean 205
    python3 hotelctl.py repair 205
    python3 hotelctl.py reply MESSAGE_ID "text" room_problem,refund --escalate
"""
import argparse
import json
import sys

from hotel_bot import HotelAPI, load_env
import os


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=".env")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("rooms")
    sub.add_parser("bookings")
    p = sub.add_parser("events"); p.add_argument("after", nargs="?", default="0")
    p = sub.add_parser("assign"); p.add_argument("booking_id"); p.add_argument("room", type=int)
    p = sub.add_parser("clean"); p.add_argument("room", type=int)
    p = sub.add_parser("repair"); p.add_argument("room", type=int)
    p = sub.add_parser("reply")
    p.add_argument("message_id"); p.add_argument("text"); p.add_argument("topics")
    p.add_argument("--escalate", action="store_true")
    args = ap.parse_args()

    env = {**load_env(args.env), **os.environ}
    key = env.get("HOTEL_API_KEY")
    if not key:
        print("HOTEL_API_KEY not set", file=sys.stderr)
        return 2
    api = HotelAPI(env.get("HOTEL_API_BASE",
                           "https://ai-interview.azzurrohotels.com/api/hotel/v1"),
                   key, None)
    if args.cmd in ("status", "rooms", "bookings"):
        status, payload = api.request("GET", f"/{args.cmd}")
    elif args.cmd == "events":
        status, payload = api.request("GET", f"/events?after={args.after}")
    elif args.cmd == "assign":
        bid = int(args.booking_id) if args.booking_id.isdigit() else args.booking_id
        status, payload = api.request("POST", "/assign",
                                      {"booking_id": bid, "room": args.room})
    elif args.cmd == "clean":
        status, payload = api.request("POST", "/clean", {"room": args.room})
    elif args.cmd == "repair":
        status, payload = api.request("POST", "/repair", {"room": args.room})
    elif args.cmd == "reply":
        mid = int(args.message_id) if args.message_id.isdigit() else args.message_id
        status, payload = api.request("POST", "/reply", {
            "message_id": mid, "text": args.text,
            "topics": [t.strip() for t in args.topics.split(",") if t.strip()],
            "escalate": args.escalate})
    print(status)
    print(json.dumps(payload, indent=2, default=str))
    return 0 if status in (200, 201) else 1


if __name__ == "__main__":
    raise SystemExit(main())
