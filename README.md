# Run the Hotel for a Day — Autonomous Hotel Operations Agent

A program that runs a 20-room hotel by itself through the hotel system's API:
guests book, cancel, arrive, leave and send messages, and the agent decides
what to do — room assignment, cleaning, repairs, guest replies, and reacting
to an unexpected mid-day notice.

## What it does

- **Room assignment** — every arriving guest gets a free, clean, suitable room.
  Room type is never downgraded (single → double → family upgrades only),
  step-free guests are always on floor 1, and booking comments are parsed and
  honoured: quiet room, near/far from the lift, high/low/top/ground floor,
  adjoining or same-floor-as another guest, extra bed/cot, view, near reception.
  Allocation is planned ahead with scarcity awareness, so a family room or a
  floor-1 room is not given away when a guest who needs it is arriving soon.
- **Cleaning** — dirty rooms are dispatched to the 2 cleaners by urgency:
  rooms needed for imminent arrivals first, then longest-dirty, always inside
  the 4-hour deadline and never into an occupied room.
- **Guest messages** — each message is classified into the API's topics
  (room problem, noise, late arrival, early check-in, refund, lost property,
  safety, question), answered immediately with a specific reply, and escalated
  exactly when a guest wants money back or someone could get hurt. A refund is
  never promised — only a manager can agree to one, and the reply says so.
  Broken items trigger a repair (one repair person, queued by priority);
  a dirty or dangerous room, or a noise complaint asking to move, moves the
  guest to a clean suitable room. Guests are never moved without a good reason.
- **The mid-day notice** — plain-English notices are parsed for affected
  rooms/floors, deadlines and required actions (evacuate/move guests, rooms
  out of order, priority cleaning/repairs, cleaner shortage, lift failure),
  and acted on before the deadline. A supervisor can also intervene by hand
  through `hotelctl.py` or a `directives.json` file the agent re-reads live.
- **Robustness** — the booking report can be stale, so real-time events are
  the source of truth, reconciled against rooms/bookings snapshots. Requests
  are rate-limited under the API's 5/second cap, actions are idempotent
  (no duplicate replies, cleans or repairs), every event and decision is
  logged as JSON lines, and the agent never crashes mid-day.

## Tech stack and why

- **Python 3, standard library only** — zero dependencies, so it runs anywhere
  with `python3 hotel_bot.py`; no install step can break on the day.
- **Rule-based decision engine** — deterministic and auditable: every score,
  classification and escalation can be explained and unit-tested, which matters
  when money (refunds) and safety are involved. The design leaves a clean seam
  to add an LLM for free-text understanding later.
- **Event-driven polling loop** — events for immediacy, snapshots for
  reconciliation, a planner that re-plans allocation every cycle.

## Run it

```bash
cp .env.example .env   # put your API base and key in .env (never commit it)
python3 hotel_bot.py --log logs/run.jsonl
```

Start the program, then start the practice/final day; the program waits for
the API to come alive and connects immediately.

Manual control during a run:

```bash
python3 hotelctl.py status|rooms|bookings|events
python3 hotelctl.py assign BOOKING_ID 205
python3 hotelctl.py clean 205
python3 hotelctl.py repair 205
python3 hotelctl.py reply MESSAGE_ID "text" room_problem,refund --escalate
```

## Tests

```bash
python3 -m unittest
```

Covers comment parsing, message classification/escalation (including the
never-promise-a-refund rule), and notice parsing.

## The business problem

Small hotels lose money and reviews on exactly these operations: guests
waiting for rooms, requests in booking comments being missed, dirty rooms
blocking check-ins, slow replies to complaints, and chaos when something
unexpected happens mid-day. This agent handles the routine 95% instantly and
consistently, and escalates only the decisions a manager must own — refunds
and safety. The same pattern (events in, planned actions out, human escalation
for money/safety) applies to clinics, property management, field service and
any operations desk that runs on messages and exceptions.

## With more time

- LLM-assisted understanding of comments, messages and notices, with the
  rule engine as a guardrail (especially: never promise a refund).
- A proper optimisation pass (matching algorithm) for room allocation instead
  of greedy planning, and forecasting arrivals/cleaning load.
- A live dashboard for the manager: occupancy, waiting guests, escalations.
- Persistence and multi-day operation, payments, and channel-manager sync.
