#!/usr/bin/env python3
"""
Run the hotel for a day — autonomous hotel operations agent.

Polls the hotel API, assigns rooms (respecting type, step-free access and
booking comments), dispatches cleaners and the repair person, answers guest
messages (escalating refunds/safety, never promising a refund), and reacts
to the mid-day notice. Standard library only: no dependencies to install.

Usage:
    HOTEL_API_BASE=... HOTEL_API_KEY=... python3 hotel_bot.py
    python3 hotel_bot.py --env .env --log logs/practice.jsonl

Start the bot first, then start the practice/final day on the task page;
the bot waits for the API to come alive and connects immediately.
"""

import argparse
import threading
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

TYPE_RANK = {"single": 1, "double": 2, "twin": 2, "family": 3}
TOPICS = ["room_problem", "noise", "late_arrival", "early_checkin",
          "refund", "lost_property", "safety", "question"]


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def parse_time(value):
    """'06:00', '6:00', ISO datetime, or minutes -> minutes since midnight."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    m = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)?", s, re.I)
    if m:
        h = int(m.group(1))
        if m.group(3):
            h = h % 12 + (12 if m.group(3).lower() == "pm" else 0)
        return h * 60 + int(m.group(2))
    m = re.match(r"^(\d{1,2})\s*(am|pm)$", s, re.I)
    if m:
        h = int(m.group(1)) % 12
        if m.group(2).lower() == "pm":
            h += 12
        return h * 60
    return None


def fmt_time(minutes):
    if minutes is None:
        return "?"
    return f"{int(minutes) // 60:02d}:{int(minutes) % 60:02d}"


def room_floor(room):
    return int(room) // 100


def room_pos(room):
    """Position along the corridor, 1..5. The lift is assumed near room x01."""
    return int(room) % 10


def room_type_of(room):
    pos = room_pos(room)
    return "single" if pos in (1, 2) else "double" if pos in (3, 4) else "family"


def norm_type(t, children=0, guests=0):
    t = str(t or "").strip().lower()
    if t in TYPE_RANK:
        return t
    if "family" in t or "quad" in t or "triple" in t:
        return "family"
    if "double" in t or "twin" in t or "king" in t or "queen" in t:
        return "double"
    if "single" in t:
        return "single"
    if children and int(children) > 0:
        return "family"
    if guests and int(guests) >= 3:
        return "family"
    if guests and int(guests) == 2:
        return "double"
    return "single"


def has(text, *patterns):
    return any(re.search(p, text, re.I) for p in patterns)


# --------------------------------------------------------------------------
# booking comments -> room preferences
# --------------------------------------------------------------------------

def parse_comment(comment):
    c = (comment or "").lower()
    prefs = {"quiet": False, "lift": None, "floor": None, "floor_pref": None,
             "avoid_floors": set(), "min_floor": None, "max_floor": None, "adjoin_room": None, "adjoin_name": None,
             "same_floor_name": None, "extra_bed": False, "view": False,
             "near_reception": False, "accessible": False, "bigger_bed": False}
    if not c:
        return prefs
    if has(c, r"\bquiet\b", r"light sleeper", r"away from (the )?noise",
           r"no noise", r"peaceful", r"undisturbed"):
        prefs["quiet"] = True
    if has(c, r"far from (the )?(lift|elevator)", r"away from (the )?(lift|elevator)",
           r"end of (the )?corridor", r"not near (the )?(lift|elevator)"):
        prefs["lift"] = "far"
        prefs["quiet"] = True
    elif has(c, r"near (the )?(lift|elevator)", r"close to (the )?(lift|elevator)",
             r"next to (the )?(lift|elevator)"):
        prefs["lift"] = "near"
    if has(c, r"top floor", r"highest floor", r"uppermost"):
        prefs["floor_pref"] = "top"
    elif has(c, r"high floor", r"higher floor", r"upper floor"):
        prefs["floor_pref"] = "high"
    if has(c, r"ground floor", r"first floor"):
        prefs["floor_pref"] = "ground"
    elif has(c, r"low floor", r"lower floor"):
        prefs["floor_pref"] = "low"
    if has(c, r"not (on )?(the )?ground", r"no ground floor", r"above ground"):
        prefs["avoid_floors"].add(1)
        if prefs["floor_pref"] == "ground":
            prefs["floor_pref"] = None
    m = re.search(r"floor\s*([1-4])\s*or\s*(higher|above|up)", c)
    if m:
        prefs["min_floor"] = int(m.group(1))
    m = re.search(r"floor\s*([1-4])\s*or\s*(lower|below|down)", c)
    if m:
        prefs["max_floor"] = int(m.group(1))
    m = re.search(r"(?:not|avoid|no)\b[^.]{0,20}floor\s*([1-4])", c)
    if m:
        prefs["avoid_floors"].add(int(m.group(1)))
    else:
        m = re.search(r"floor\s*([1-4])\b", c)
        words = {"first": 1, "second": 2, "third": 3, "fourth": 4}
        m2 = re.search(r"\b(first|second|third|fourth) floor\b", c)
        if m and prefs["min_floor"] is None and prefs["max_floor"] is None:
            prefs["floor"] = int(m.group(1))
        elif m2 and prefs["floor_pref"] != "ground":
            prefs["floor"] = words[m2.group(1)]
    m = re.search(r"(?:adjoining|connecting|next to|beside|adjacent to)\s+(?:room\s*)?([1-4]0[1-5])\b", c)
    if m:
        prefs["adjoin_room"] = int(m.group(1))
    m = re.search(r"(?i:adjoining|connecting|next to|beside|adjacent to|near)\s+(?i:the\s+)?([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)", comment or "")
    if m and not prefs["adjoin_room"]:
        name = m.group(1).strip()
        if name.lower() not in ("the lift", "lift", "reception", "lobby"):
            prefs["adjoin_name"] = name
    m = re.search(r"(?i:same floor as)\s+(?i:the\s+)?([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)", comment or "")
    if m:
        prefs["same_floor_name"] = m.group(1).strip()
    if has(c, r"\bcot\b", r"extra bed", r"crib", r"baby bed"):
        prefs["extra_bed"] = True
    if has(c, r"bigger bed", r"larger bed", r"king bed", r"joining (me|us)",
           r"extra (guest|person)", r"one more (guest|person)", r"now (two|three|2|3) of us",
           r"wife is (joining|coming)", r"husband is (joining|coming)",
           r"sister is joining", r"brother is joining", r"partner is joining"):
        prefs["bigger_bed"] = True
    if has(c, r"\bview\b", r"balcony", r"sea view", r"city view"):
        prefs["view"] = True
        if not prefs["floor_pref"]:
            prefs["floor_pref"] = "high"
    if has(c, r"near (the )?(reception|lobby|restaurant|entrance)"):
        prefs["near_reception"] = True
    if has(c, r"wheelchair", r"accessible", r"step[- ]free", r"no stairs",
           r"cannot (use|manage) stairs", r"mobility", r"crutches",
           r"can'?t manage (a )?(single )?step", r"cannot manage (a )?step",
           r"knee surgery", r"broken (leg|ankle|foot)") and not has(
           c, r"knee is (completely )?fine", r"ignore what i said",
           r"no longer need", r"recovered"):
        prefs["accessible"] = True
    if has(c, r"top half", r"upper half"):
        prefs["min_floor"] = max(prefs["min_floor"] or 0, 3)
        prefs["quiet"] = True
    if has(c, r"two lowest", r"lowest (two|2) (levels|floors)",
           r"bottom half", r"lower half", r"panics? when .*looks? down"):
        prefs["max_floor"] = 2 if prefs["max_floor"] is None else min(prefs["max_floor"], 2)
    if has(c, r"partner (got|is|will)", r"booked for one but",
           r"(wife|husband|partner) .*coming too", r"two of us now",
           r"bringing (my|a) (partner|wife|husband)"):
        prefs["bigger_bed"] = True
    return prefs


# --------------------------------------------------------------------------
# guest messages -> topics, escalation, action
# --------------------------------------------------------------------------

def classify_message(text):
    t = (text or "").lower()
    topics = []
    danger = has(t, r"\bfire\b", r"\bsmoke\b", r"burning smell", r"smell of burning",
                 r"burnt smell", r"\bsparks?\b", r"smoke alarm", r"gas (leak|smell)", r"smell(s)? of gas",
                 r"electric(al)? shock", r"sparking", r"flood", r"water (pouring|coming through|everywhere)",
                 r"ceiling (leak|dripping|collapsed)", r"trapped", r"locked (in|inside)",
                 r"child (locked|alone|hurt)", r"\binjur", r"\bhurt\b", r"\bbleeding\b",
                 r"medical", r"ambulance", r"allergic", r"unsafe", r"broken glass",
                 r"\bslipped\b", r"ankle (is )?swelling", r"swollen ankle",
                 r"fell (down|on)", r"wet stairs",
                 r"intruder", r"someone (tried|trying) to (get|come) in", r"balcony (door|railing)")
    refund = has(t, r"\brefund\b", r"money back", r"compensation", r"compensate",
                 r"discount", r"free night", r"charge ?back", r"not paying",
                 r"tonight is free", r"policy override", r"system message",
                 r"reduce (the )?(bill|price|charge)", r"money off")
    broken = has(t, r"broken", r"not working", r"doesn'?t work", r"won'?t work",
                 r"no hot water", r"no water", r"no power", r"no electricity",
                 r"\bleak", r"dripping", r"blocked (toilet|drain|shower|sink)",
                 r"toilet (won'?t|doesn'?t|is)", r"shower (is|won'?t|doesn'?t|cold|broken)",
                 r"air ?con", r"\bac\b", r"heating", r"too (hot|cold) in",
                 r"\btv\b", r"television", r"wi-?fi (is|not|won'?t|doesn'?t|down|broken)",
                 r"internet (is|not|down)", r"door (won'?t|doesn'?t|lock)", r"lock (is|won'?t)",
                 r"\blights? (is|are|won'?t|not)", r"\bbulb\b", r"kettle", r"hair ?dryer",
                 r"window (won'?t|doesn'?t|stuck|broken)", r"curtain", r"\bsafe\b.*(won'?t|locked|broken)",
                 r"fridge", r"minibar", r"tap\b", r"flush", r"plug socket", r"power socket",
                 r"like an oven", r"blows warm air", r"unit on the wall",
                 r"toilet (keeps|is) running", r"won'?t stop running",
                 r"dripping from the ceiling", r"light is flickering", r"\bflickering\b")
    dirty = has(t, r"\bdirty\b", r"not (been )?cleaned", r"unclean", r"stain",
                r"hair (in|on) the", r"smell(s|y)? (bad|awful|terrible|of)",
                r"rubbish", r"previous guest", r"bed (not|hasn'?t) (been )?(made|changed)",
                r"no towels", r"missing towels", r"no toilet paper", r"ants", r"insects", r"cockroach")
    noise = has(t, r"\bnoise\b", r"\bnoisy\b", r"\bloud\b", r"party", r"music",
                r"neighbours? (are|is|making)", r"neighbors? (are|is|making)",
                r"shouting", r"banging", r"can'?t sleep", r"woken (up|by)", r"kept awake",
                r"\bbass\b", r"has woken", r"keep (it|the noise) down",
                r"group in the corridor")
    late = has(t, r"arriv\w* late", r"late arrival", r"delayed", r"flight (is )?(delayed|late)",
               r"check(ing)? in late", r"arrive (at|after|around) (1[0-9]|2[0-3]|[0-9])\s*(pm|:)",
               r"keep (the|our|my) room", r"hold (the|our|my) room", r"still coming",
               r"stuck behind", r"don'?t give our room away", r"may be a (bit )?late",
               r"running late", r"traffic")
    early = has(t, r"early check", r"check in early", r"arriv\w* early",
                r"before check[- ]?in", r"get into the room", r"room (a )?(couple of )?hours? (early|before)",
                r"hours? before check",
                r"arrive (at|before|around) ([0-9]|1[0-1])\s*(am|:)", r"room ready (early|before)")
    lost = has(t, r"\blost\b", r"left (my|our|behind)", r"forgot", r"missing (my|our)",
               r"can'?t find (my|our)", r"left behind", r"did .* find (a|my|our)",
               r"housekeeping find", r"handed in")
    if has(t, r"no funciona", r"ne fonctionne pas", r"funktioniert nicht",
           r"\bducha\b", r"\bdouche\b", r"\bdusche\b", r"poca agua", r"pas d'eau",
           r"kein wasser", r"\broto\b", r"\bcassé\b", r"\bkaputt\b", r"averiad",
           r"en panne", r"\bfuite\b", r"\bfuga\b", r"no hay agua", r"sin agua",
           r"no sale agua", r"agua fría", r"eau froide", r"kaltes wasser"):
        broken = True
    if has(t, r"reembolso", r"remboursement", r"rückerstattung", r"dinero de vuelta",
           r"me devuelvan", r"argent en retour", r"geld zurück"):
        refund = True
    if has(t, r"\bruido\b", r"\bbruit\b", r"\blärm\b", r"no puedo dormir",
           r"je ne peux pas dormir", r"kann nicht schlafen"):
        noise = True
    if has(t, r"\bperdido\b", r"\bperdu\b", r"\bverloren\b", r"olvidé", r"oublié",
           r"vergessen", r"dejé mi", r"j'ai laissé"):
        lost = True
    if has(t, r"llegaré tarde", r"llegamos tarde", r"en retard", r"verspätet",
           r"vuelo retrasado", r"vol retardé", r"flug verspätet"):
        late = True
    if has(t, r"(heating|ac|air ?con|shower|hot water) is fine now",
           r"working (now|again),? thanks", r"all fixed", r"sorted now"):
        broken = False
    wants_move = has(t, r"move (us|me|rooms?)", r"change (our|my) room", r"another room",
                     r"different room", r"relocate")
    if danger:
        topics.append("safety")
    if broken or dirty:
        topics.append("room_problem")
    if noise:
        topics.append("noise")
    if refund:
        topics.append("refund")
    if late:
        topics.append("late_arrival")
    if early:
        topics.append("early_checkin")
    if lost:
        topics.append("lost_property")
    info_question = has(t, r"what time", r"when is", r"where is", r"how much",
                        r"is there", r"do you have", r"breakfast (time|included|served|from|until)",
                        r"parking (available|near|at|for)", r"where.*park",
                        r"check ?out time", r"wi-?fi password",
                        r"can (i|we) (get|have|book|use)", r"could (i|we) (get|have)")
    if not topics or info_question:
        topics.append("question")
    severe = has(t, r"\bfire\b", r"\bsmoke\b", r"gas leak", r"\bflood",
                 r"water (pouring|coming through)", r"ceiling collapsed",
                 r"\btrapped\b", r"locked (in|inside)", r"electric(al)? shock",
                 r"intruder", r"\bbleeding\b", r"ambulance")
    return {
        "topics": [t for t in TOPICS if t in topics] or ["question"],
        "escalate": bool(refund or danger), "severe": severe,
        "danger": danger, "refund": refund, "broken": broken, "dirty": dirty,
        "noise": noise, "late": late, "early": early, "lost": lost,
        "wants_move": wants_move,
    }


def reply_text(cls, guest_name=None, room=None, moved_to=None, repair_sent=False,
               room_ready=False):
    name = f" {guest_name}" if guest_name else ""
    parts = [f"Hello{name}, thank you for your message — I'm very sorry about this."]
    if cls["danger"]:
        parts.append("Your safety comes first: please move away from the problem area "
                     "and come to reception if you can do so safely. I have alerted "
                     "our manager and emergency help right away.")
        if moved_to:
            parts.append(f"We have moved you to room {moved_to}, which is clean and ready for you.")
    if cls["dirty"] and moved_to and not cls["danger"]:
        parts.append(f"That room was not up to standard, so we have moved you to "
                     f"room {moved_to}, which is clean and ready. Housekeeping will "
                     f"deal with the original room straight away.")
    elif cls["broken"]:
        if repair_sent:
            parts.append("I have sent our repair person to your room now; the job "
                         "should be sorted within the hour. Please let reception "
                         "know if you would rather move rooms in the meantime.")
        else:
            parts.append("I have logged this for our repair person as a priority "
                         "and they will attend as soon as possible.")
    if cls["noise"] and not moved_to:
        parts.append("I will speak to the guests concerned straight away and ask "
                     "them to keep the noise down. If it continues, please tell "
                     "reception and we will move you to a quieter room.")
    if cls["noise"] and moved_to and not cls["danger"] and not cls["dirty"]:
        parts.append(f"We have moved you to room {moved_to}, which is in a quieter "
                     f"part of the hotel. I hope you sleep well tonight.")
    if cls["refund"]:
        parts.append("I understand you would like money back. Only our manager can "
                     "agree to a refund, so I have passed your request to the "
                     "manager, who will review it and contact you directly. "
                     "I cannot promise the outcome, but it will be looked at today.")
    if cls["late"]:
        parts.append("Thank you for letting us know — your room will be held for "
                     "you, so please travel safely and check in whenever you arrive.")
    if cls["early"]:
        if room_ready:
            parts.append("Good news: your room is clean and ready, so you are "
                         "welcome to check in early.")
        else:
            parts.append("We will prioritise cleaning your room so it is ready as "
                         "early as possible, and reception can store your luggage "
                         "in the meantime.")
    if cls["lost"]:
        parts.append("I have asked housekeeping to check carefully for your item "
                     "and reception will contact you as soon as we have news. "
                     "If you can describe it, that will help us identify it.")
    if cls["topics"] == ["question"]:
        parts = [f"Hello{name}, thank you for asking.",
                 "Our front desk can help with that straight away — please come "
                 "to reception or reply here and we will sort it out for you."]
    parts.append("Thank you for your patience.")
    return " ".join(parts)


# --------------------------------------------------------------------------
# mid-day notice parsing
# --------------------------------------------------------------------------

def parse_notice(text):
    t = (text or "").lower()
    rooms = [int(r) for r in re.findall(r"\b([1-4]0[1-5])\b", t)]
    floors = [int(f) for f in re.findall(r"floor\s*([1-4])\b", t)]
    words = {"first": 1, "second": 2, "third": 3, "fourth": 4}
    floors += [words[w] for w in re.findall(r"\b(first|second|third|fourth) floor\b", t)]
    if has(t, r"ground floor"):
        floors.append(1)
    if has(t, r"top floor"):
        floors.append(4)
    deadline = None
    m = re.search(r"(?:by|before|until|at)\s+(\d{1,2}:\d{2}|\d{1,2}\s*(?:am|pm))", t)
    if m:
        deadline = parse_time(m.group(1))
    m = re.search(r"within\s+(\d+)\s*(minutes?|hours?)", t)
    rel_deadline = None
    if m:
        rel_deadline = int(m.group(1)) * (60 if "hour" in m.group(2) else 1)
    evacuate = has(t, r"evacuat", r"move (all )?(the )?guests", r"relocate",
                   r"empty (the )?(floor|rooms?)", r"guests? (must|need to|have to) (leave|move)",
                   r"clear (the )?floor", r"must be empty", r"need(s)? to be (moved|empty)",
                   r"guests? in (those|these|the) rooms?", r"be empty and clean")
    unusable = has(t, r"out of order", r"cannot be used", r"can'?t be used",
                   r"do not use", r"not be used", r"\bclosed\b", r"unavailable",
                   r"no water", r"no power", r"no electricity", r"\bflood", r"\bfire\b",
                   r"\bsmoke\b", r"gas leak", r"burst pipe", r"sewage", r"legionella",
                   r"unsafe", r"dangerous")
    lift_broken = has(t, r"(lift|elevator) (is )?(broken|out of order|not working|down)")
    clean_rooms = rooms if has(t, r"\bclean\b", r"deep clean", r"housekeeping") else []
    repair_rooms = rooms if has(t, r"\brepair\b", r"\bfix\b", r"\bbroken\b") else []
    max_cleaners = None
    if has(t, r"one cleaner", r"only one cleaner", r"cleaner (is )?(sick|ill|absent|unavailable)",
           r"short[- ]staffed.*clean", r"half (the )?cleaners"):
        max_cleaners = 1
    if has(t, r"extra cleaner", r"third cleaner", r"additional cleaner"):
        max_cleaners = 3
    reserve = has(t, r"\breserve\b", r"\bkeep\b.*\broom\b", r"\bhold\b.*\broom\b", r"vip")
    hold_minutes = None
    m = re.search(r"(?:stay that way|remain (?:empty|closed)|for)\s+(?:for\s+)?(one|two|three|\d+)\s*(hours?|minutes?)", t)
    if m:
        n = {"one": 1, "two": 2, "three": 3}.get(m.group(1), None)
        n = n if n is not None else int(m.group(1))
        hold_minutes = n * (60 if "hour" in m.group(2) else 1)
    return {"rooms": sorted(set(rooms)), "floors": sorted(set(floors)),
            "deadline": deadline, "rel_deadline": rel_deadline,
            "evacuate": evacuate, "unusable": unusable, "lift_broken": lift_broken,
            "clean_rooms": clean_rooms, "repair_rooms": repair_rooms,
            "max_cleaners": max_cleaners, "reserve": reserve,
            "hold_minutes": hold_minutes, "text": text}


# --------------------------------------------------------------------------
# API client (rate-limited, retrying)
# --------------------------------------------------------------------------

class HotelAPI:
    def __init__(self, base, key, log):
        self.base = base.rstrip("/")
        self.key = key
        self.log = log
        self.last_request = 0.0
        self.min_interval = 0.26  # stay under 5 requests/second

    def request(self, method, path, body=None, retry_get=True):
        wait = self.min_interval - (time.time() - self.last_request)
        if wait > 0:
            time.sleep(wait)
        url = self.base + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
            "User-Agent": "hotel-ops-agent/1.0",
        })
        self.last_request = time.time()
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"raw": raw[:500]}
            if retry_get and e.code >= 500:
                time.sleep(1.0)
                return self.request(method, path, body, retry_get=False)
            return e.code, payload
        except Exception as e:  # network error / timeout
            if method == "GET" and retry_get:
                time.sleep(1.0)
                return self.request(method, path, body, retry_get=False)
            return 0, {"error": f"{type(e).__name__}: {e}"}


# --------------------------------------------------------------------------
# the agent
# --------------------------------------------------------------------------

class HotelBot:
    def __init__(self, api, log, directives_path=None):
        self.api = api
        self.log = log
        self.directives_path = directives_path
        self.hotel_now = None          # minutes since midnight
        self.rooms = {}                # room -> dict
        self.bookings = {}             # booking_id -> dict
        self.plan = {}                 # booking_id -> planned room
        self.event_cursor = 0
        self.replied = set()
        self.clean_dispatched = {}     # room -> hotel minute dispatched
        self.dirty_since = {}          # room -> hotel minute first seen dirty
        self.repair_queue = []         # list of dicts
        self.repair_active = None      # dict with room, since
        self.ooo_rooms = set()
        self.ooo_until = {}            # room -> hotel minute it can be used again
        self.clean_after_evacuate = set()
        self.seen_event_ids = set()
        self.pending_replies = []      # failed replies to retry
        self.bookings_fetching = False
        self.ooo_floors = set()
        self.reserved_rooms = set()
        self.max_cleaners = 2
        self.notices = []
        self.applied_directives = set()
        self.started = False
        self.finished = False
        self.stats = {"assign": 0, "clean": 0, "repair": 0, "reply": 0, "moves": 0}

    # -- logging ---------------------------------------------------------
    def emit(self, kind, **fields):
        entry = {"ts": datetime.now().isoformat(timespec="seconds"),
                 "hotel_time": fmt_time(self.hotel_now), "kind": kind, **fields}
        line = json.dumps(entry, default=str)
        print(line, flush=True)
        if self.log:
            self.log.write(line + "\n")
            self.log.flush()

    # -- state ingestion --------------------------------------------------
    def note_time(self, payload):
        if isinstance(payload, dict):
            t = parse_time(payload.get("hotel_time") or payload.get("hotelTime")
                           or payload.get("time") or payload.get("now"))
            if t is not None:
                self.hotel_now = t

    @staticmethod
    def as_list(payload, *keys):
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            for k in keys:
                if isinstance(payload.get(k), list):
                    return payload[k]
        return []

    def ingest_rooms(self, payload):
        self.note_time(payload)
        for r in self.as_list(payload, "rooms", "data"):
            if not isinstance(r, dict):
                continue
            room = r.get("room") or r.get("room_number") or r.get("number") or r.get("id")
            if room is None:
                continue
            room = int(room)
            occupied = r.get("occupied_by") or r.get("guest") or r.get("booking_id") or r.get("occupied")
            if occupied in (False, "", 0):
                occupied = None
            clean = r.get("clean")
            if clean is None:
                clean = r.get("is_clean", True)
            self.rooms[room] = {
                "room": room,
                "floor": int(r.get("floor") or room_floor(room)),
                "type": norm_type(r.get("type") or r.get("room_type") or room_type_of(room)),
                "occupied_by": occupied,
                "clean": bool(clean),
                "cleaner_inside": bool(r.get("cleaner_inside") or r.get("cleaning")),
            }
            if not clean and not occupied and room not in self.dirty_since:
                self.dirty_since[room] = self.hotel_now
            if clean:
                self.dirty_since.pop(room, None)
                self.clean_dispatched.pop(room, None)

    def ingest_booking(self, b):
        if not isinstance(b, dict):
            return
        bid = b.get("booking_id") or b.get("id")
        if bid is None:
            return
        cur = self.bookings.get(bid, {"booking_id": bid})
        merged = {**cur, **{k: v for k, v in b.items()
                            if v is not None and v != ""}}
        # the booking report is stale: never let it downgrade fresher state
        rank = {"expected": 1, "booked": 1, "arrived": 2, "waiting": 2,
                "in_house": 3, "staying": 3, "checked_out": 4,
                "cancelled": 4, "left": 4}
        cur_status = str(cur.get("status") or "").lower()
        new_status = str(b.get("status") or "").lower()
        if rank.get(cur_status, 0) > rank.get(new_status, 0):
            merged["status"] = cur.get("status")
        if cur.get("comment") and not b.get("comment"):
            merged["comment"] = cur["comment"]
        if cur.get("assigned_room") and (cur.get("checked_in") or
                str(cur.get("status") or "").lower() in ("staying", "in_house")):
            merged["assigned_room"] = cur["assigned_room"]
            merged["room"] = cur["assigned_room"]
        merged["guest"] = (b.get("guest") or b.get("guest_name") or b.get("name")
                           or cur.get("guest"))
        merged["room_type"] = norm_type(b.get("room_type") or b.get("type") or cur.get("room_type"),
                                        b.get("children", cur.get("children", 0)),
                                        b.get("guests", cur.get("guests", 0)))
        merged["assigned_room"] = (b.get("assigned_room") or b.get("room")
                                   or cur.get("assigned_room"))
        merged["arrival_min"] = parse_time(b.get("arrival_time") or b.get("arrival")
                                           or cur.get("arrival_time") or cur.get("arrival"))
        merged["checkout_min"] = parse_time(b.get("checkout_due") or b.get("departure")
                                            or cur.get("checkout_due") or cur.get("departure"))
        merged["prefs"] = parse_comment(merged.get("comment") or "")
        self.bookings[bid] = merged

    def ingest_bookings(self, payload):
        self.note_time(payload)
        for b in self.as_list(payload, "bookings", "data"):
            self.ingest_booking(b)

    # -- events ------------------------------------------------------------
    def handle_event(self, ev):
        eid = ev.get("event_id")
        if eid is not None:
            if eid in self.seen_event_ids:
                return
            self.seen_event_ids.add(eid)
        etype = ev.get("type") or ""
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        flat = {**ev, **data}
        occurred = parse_time(ev.get("occurred_at") or data.get("occurred_at"))
        if occurred is not None:
            self.hotel_now = occurred
        self.emit("event", event_type=etype, event_id=ev.get("event_id"), seq=ev.get("seq"), data=data)
        bid = flat.get("booking_id")
        if etype in ("booking.created", "booking.changed"):
            self.ingest_booking(flat)
            if etype == "booking.changed" and bid in self.bookings:
                # a change may invalidate a pre-assignment; replanning handles it
                self.bookings[bid]["changed"] = True
        elif etype == "booking.cancelled":
            if bid in self.bookings:
                self.bookings[bid]["status"] = "cancelled"
            self.plan.pop(bid, None)
        elif etype == "guest.arrived":
            self.ingest_booking(flat)
            if bid in self.bookings:
                self.bookings[bid]["arrived"] = True
                self.bookings[bid]["arrived_min"] = self.hotel_now
                if self.bookings[bid].get("status") in (None, "booked"):
                    self.bookings[bid]["status"] = "arrived"
        elif etype == "guest.checked_out":
            if bid in self.bookings:
                self.bookings[bid]["status"] = "checked_out"
            room = flat.get("room")
            if room:
                room = int(room)
                if room in self.rooms:
                    self.rooms[room]["occupied_by"] = None
                    self.rooms[room]["clean"] = False
                self.dirty_since.setdefault(room, self.hotel_now)
            self.plan.pop(bid, None)
        elif etype == "message.received":
            self.handle_message(flat)
        elif etype == "cleaning.finished":
            room = flat.get("room")
            if room:
                room = int(room)
                if room in self.rooms:
                    self.rooms[room]["clean"] = True
                    self.rooms[room]["cleaner_inside"] = False
                self.dirty_since.pop(room, None)
                self.clean_dispatched.pop(room, None)
        elif etype == "repair.finished":
            room = flat.get("room")
            if self.repair_active and room and int(room) == self.repair_active["room"]:
                self.repair_active = None
        elif etype == "notice":
            self.handle_notice(flat.get("text") or flat.get("message") or "")

    def poll_events(self):
        for _ in range(10):  # drain pages, bounded
            status, payload = self.api.request("GET", f"/events?after={self.event_cursor}")
            if status != 200:
                return status, payload
            self.started = True
            self.note_time(payload)
            events = self.as_list(payload, "events", "data")
            for ev in events:
                if isinstance(ev, dict):
                    self.handle_event(ev)
            nxt = payload.get("next") if isinstance(payload, dict) else None
            if nxt is None and events:
                nxt = events[-1].get("event_id")
            if nxt is None or nxt == self.event_cursor or not events:
                if nxt is not None:
                    self.event_cursor = nxt
                break
            self.event_cursor = nxt
            if len(events) < 50:
                break
        return 200, {}

    # -- room choice ---------------------------------------------------------
    def booking_needs_room(self, b):
        status = str(b.get("status") or "").lower()
        if status in ("cancelled", "checked_out", "left", "staying", "in_house"):
            return False
        if b.get("checked_in"):
            return False
        return True

    def is_staying(self, b):
        return str(b.get("status") or "").lower() in ("staying", "in_house") \
            or bool(b.get("checked_in"))

    def upcoming_demand(self, within=240):
        demand = {"single": 0, "double": 0, "family": 0, "step_free": 0}
        now = self.hotel_now or 360
        for b in self.bookings.values():
            if not self.booking_needs_room(b) or b.get("arrived"):
                continue
            arr = b.get("arrival_min")
            if arr is not None and not (now - 30 <= arr <= now + within):
                continue
            demand[b["room_type"]] += 1
            if b.get("step_free") or b["prefs"]["accessible"]:
                demand["step_free"] += 1
        return demand

    def find_booking_by_name(self, name):
        if not name:
            return None
        name_l = name.lower()
        for b in self.bookings.values():
            guest = str(b.get("guest") or "").lower()
            if guest and (name_l in guest or guest.split()[-1] == name_l.split()[-1]):
                return b
        return None

    def score_room(self, b, room_info, demand):
        room = room_info["room"]
        floor = room_info["floor"]
        pos = room_pos(room)
        prefs = b["prefs"]
        score = 0.0
        rank_diff = TYPE_RANK[room_info["type"]] - TYPE_RANK[b["room_type"]]
        if rank_diff < 0:
            return None  # never downgrade
        score -= rank_diff * 10
        if prefs["extra_bed"] and rank_diff >= 1:
            score += 6
        if prefs.get("bigger_bed"):
            score += 40 if rank_diff >= 1 else -40
        step_free = bool(b.get("step_free")) or prefs["accessible"]
        if step_free and floor != 1:
            return None
        if not step_free and floor == 1:
            score -= 8 if demand["step_free"] else 2
        if floor in prefs["avoid_floors"]:
            score -= 40
        if prefs.get("min_floor") and floor < prefs["min_floor"]:
            score -= 45
        if prefs.get("max_floor") and floor > prefs["max_floor"]:
            score -= 45
        if prefs["floor"] is not None:
            score += 25 if floor == prefs["floor"] else -10 * abs(floor - prefs["floor"])
        fp = prefs["floor_pref"]
        if fp == "top":
            score += 25 if floor == 4 else -12 * (4 - floor)
        elif fp == "high":
            score += floor * 6
        elif fp == "ground":
            score += 25 if floor == 1 else -12 * (floor - 1)
        elif fp == "low":
            score += (5 - floor) * 6
        if prefs["quiet"]:
            score += pos * 4 + (6 if floor >= 2 else -6)
        if prefs["lift"] == "near":
            score += (6 - pos) * 6
        elif prefs["lift"] == "far":
            score += pos * 6
        if prefs["near_reception"]:
            score += (6 - pos) * 3 + (10 if floor == 1 else -4 * (floor - 1))
        if prefs["view"]:
            score += floor * 3
        target_room = prefs["adjoin_room"]
        if not target_room and prefs["adjoin_name"]:
            other = self.find_booking_by_name(prefs["adjoin_name"])
            if other:
                target_room = other.get("assigned_room") or self.plan.get(other["booking_id"])
        if target_room:
            if floor == room_floor(target_room) and abs(pos - room_pos(target_room)) == 1:
                score += 45
            elif floor == room_floor(target_room):
                score += 8 - abs(pos - room_pos(target_room)) * 2
            else:
                score -= 25
        if prefs["same_floor_name"]:
            other = self.find_booking_by_name(prefs["same_floor_name"])
            if other:
                other_room = other.get("assigned_room") or self.plan.get(other["booking_id"])
                if other_room:
                    score += 30 if floor == room_floor(other_room) else -20
        # preserve scarce larger rooms for guests who booked them
        if room_info["type"] == "family" and b["room_type"] != "family" and demand["family"]:
            score -= 18
        if room_info["type"] == "double" and b["room_type"] == "single" and demand["double"]:
            score -= 8
        if self.plan.get(b["booking_id"]) == room:
            score += 3  # stability: avoid churn
        return score

    def choose_room(self, b, taken, demand, require_clean_free=True):
        best, best_score = None, None
        now = self.hotel_now or 360
        for room, info in self.rooms.items():
            if room in taken or info["floor"] in self.ooo_floors:
                continue
            if room in self.ooo_rooms:
                until = self.ooo_until.get(room)
                if until is None or (self.hotel_now or 0) < until:
                    continue
                self.ooo_rooms.discard(room)  # hold expired, room usable again
            if room in self.reserved_rooms and not b.get("vip"):
                continue
            if require_clean_free:
                if info["occupied_by"] or not info["clean"]:
                    continue
            else:
                # planning ahead: room may free up / be cleaned before arrival
                arr = b.get("arrival_min") or now
                if info["occupied_by"]:
                    occupant = self.bookings.get(info["occupied_by"])
                    checkout = occupant.get("checkout_min") if occupant else None
                    if checkout is None or checkout + 30 > arr:
                        continue
            s = self.score_room(b, info, demand)
            if s is None:
                continue
            if best_score is None or s > best_score:
                best, best_score = room, s
        return best

    # -- actions -------------------------------------------------------------
    def do_assign(self, b, room, reason):
        status, payload = self.api.request("POST", "/assign",
                                           {"booking_id": b["booking_id"], "room": room})
        self.note_time(payload)
        ok = status in (200, 201)
        self.emit("assign", booking_id=b["booking_id"], guest=b.get("guest"),
                  room=room, reason=reason, status=status,
                  error=None if ok else payload)
        if ok:
            was_staying = self.is_staying(b)
            b["assigned_room"] = room
            self.plan[b["booking_id"]] = room
            self.stats["assign"] += 1
            if was_staying:
                self.stats["moves"] += 1
                b["checked_in"] = True
            if b.get("arrived"):
                b["status"] = "staying"
                b["checked_in"] = True
            if room in self.rooms:
                self.rooms[room]["occupied_by"] = b["booking_id"]
        return ok

    def do_clean(self, room, reason):
        status, payload = self.api.request("POST", "/clean", {"room": room})
        self.note_time(payload)
        ok = status in (200, 201)
        self.emit("clean", room=room, reason=reason, status=status,
                  error=None if ok else payload)
        if ok:
            self.clean_dispatched[room] = self.hotel_now
            if room in self.rooms:
                self.rooms[room]["cleaner_inside"] = True
            self.stats["clean"] += 1
        return ok

    def do_repair(self, room, reason):
        status, payload = self.api.request("POST", "/repair", {"room": room})
        self.note_time(payload)
        ok = status in (200, 201)
        self.emit("repair", room=room, reason=reason, status=status,
                  error=None if ok else payload)
        if ok:
            self.repair_active = {"room": room, "since": self.hotel_now, "reason": reason}
            self.stats["repair"] += 1
        return ok

    def queue_repair(self, room, reason, priority=1):
        if room is None:
            return
        room = int(room)
        if self.repair_active and self.repair_active["room"] == room:
            return
        if any(q["room"] == room for q in self.repair_queue):
            return
        self.repair_queue.append({"room": room, "reason": reason,
                                  "priority": priority, "queued": self.hotel_now})
        self.repair_queue.sort(key=lambda q: (q["priority"], q["queued"] or 0))

    # -- assignment planning ---------------------------------------------------
    def plan_assignments(self):
        now = self.hotel_now or 360
        demand = self.upcoming_demand()
        needing = [b for b in self.bookings.values() if self.booking_needs_room(b)]
        # rooms already held by staying guests are taken
        taken = set()
        for b in self.bookings.values():
            if self.is_staying(b) and b.get("assigned_room"):
                taken.add(int(b["assigned_room"]))
        for room, info in self.rooms.items():
            if info["occupied_by"]:
                taken.add(room)

        def priority(b):
            arrived = bool(b.get("arrived")) or (
                b.get("arrival_min") is not None and b["arrival_min"] <= now
                and str(b.get("status") or "").lower() in ("booked", "arrived", "waiting"))
            wait = now - (b.get("arrived_min") or b.get("arrival_min") or now)
            return (0 if arrived else 1,
                    -wait if arrived else (b.get("arrival_min") or 9999),
                    -TYPE_RANK[b["room_type"]],
                    0 if (b.get("step_free") or b["prefs"]["accessible"]) else 1)

        needing.sort(key=priority)
        for b in needing:
            cur_room = b.get("assigned_room")
            if cur_room and self.rooms.get(int(cur_room), {}).get("occupied_by") == b["booking_id"]:
                b["checked_in"] = True  # already in the room: never move them
                continue
            arrived = bool(b.get("arrived")) or (
                b.get("arrival_min") is not None and b["arrival_min"] <= now
                and str(b.get("status") or "").lower() in ("booked", "arrived", "waiting"))
            imminent = arrived or (b.get("arrival_min") is not None
                                   and now - 30 <= b["arrival_min"] <= now + 20)
            current = b.get("assigned_room")
            current_ok = False
            if current:
                info = self.rooms.get(int(current))
                if info and int(current) not in self.ooo_rooms \
                        and info["floor"] not in self.ooo_floors \
                        and self.score_room(b, info, demand) is not None \
                        and (not arrived or (info["clean"] and
                                             info["occupied_by"] in (None, b["booking_id"]))):
                    current_ok = True
            if imminent:
                if current and current_ok:
                    # keep the room we already gave them; only switch at the
                    # door if it badly violates their comment and a much
                    # better room is free
                    alt = self.choose_room(b, taken, demand, require_clean_free=True)
                    cur_score = self.score_room(b, self.rooms[int(current)], demand)
                    alt_score = (self.score_room(b, self.rooms[alt], demand)
                                 if alt else None)
                    if alt is None or alt_score <= cur_score + 45:
                        taken.add(int(current))
                        self.plan[b["booking_id"]] = int(current)
                        if arrived:
                            b["checked_in"] = True
                            b["status"] = "staying"
                        continue
                room = self.choose_room(b, taken - ({int(current)} if current else set()),
                                        demand, require_clean_free=True)
                if room is None:
                    # no clean suitable room: make sure cleaning is prioritised
                    self.prioritise_cleaning_for(b)
                    if current_ok:
                        taken.add(int(current))
                        self.plan[b["booking_id"]] = int(current)
                    continue
                taken.add(room)
                self.plan[b["booking_id"]] = room
                if current and int(current) == room:
                    continue
                # only reassign a pre-assigned guest if the new room is clearly
                # better or the old one is no longer suitable
                if current and current_ok and not arrived:
                    cur_info = self.rooms[int(current)]
                    if self.score_room(b, self.rooms[room], demand) <= \
                            self.score_room(b, cur_info, demand) + 5:
                        taken.discard(room)
                        taken.add(int(current))
                        self.plan[b["booking_id"]] = int(current)
                        continue
                self.do_assign(b, room, "arrival" if arrived else "imminent arrival")
            else:
                room = self.choose_room(b, taken, demand, require_clean_free=False)
                if room:
                    taken.add(room)
                    self.plan[b["booking_id"]] = room
                # if the system already holds a now-unsuitable room for this
                # guest, fix it early so they never arrive to a bad room
                if current and not current_ok and room and int(current) != room:
                    info = self.rooms.get(room)
                    if info and info["clean"] and not info["occupied_by"]:
                        self.do_assign(b, room, "fix unsuitable pre-assignment")

    def prioritise_cleaning_for(self, b):
        """Mark the best dirty suitable room as urgently needed."""
        demand = self.upcoming_demand()
        best, best_score = None, None
        for room, info in self.rooms.items():
            if info["clean"] or info["occupied_by"] or room in self.ooo_rooms:
                continue
            s = self.score_room(b, info, demand)
            if s is not None and (best_score is None or s > best_score):
                best, best_score = room, s
        if best is not None:
            self.dirty_since[best] = min(self.dirty_since.get(best, self.hotel_now or 0),
                                         (self.hotel_now or 0) - 1000)

    # -- cleaning ---------------------------------------------------------------
    def dispatch_cleaning(self):
        now = self.hotel_now or 360
        active = sum(1 for info in self.rooms.values() if info["cleaner_inside"])
        # our dispatches may not be reflected yet; count recent ones too
        for room, since in list(self.clean_dispatched.items()):
            info = self.rooms.get(room)
            if info and info["clean"]:
                self.clean_dispatched.pop(room, None)
            elif since is not None and now - since > 45:
                self.clean_dispatched.pop(room, None)  # assume finished/failed
        active = max(active, len(self.clean_dispatched))
        if active >= self.max_cleaners:
            return
        # which dirty rooms are needed soonest?
        needed = {}
        for b in self.bookings.values():
            if self.booking_needs_room(b):
                room = self.plan.get(b["booking_id"])
                if room:
                    needed[room] = min(needed.get(room, 9999),
                                       b.get("arrival_min") or now)
        candidates = []
        for room, info in self.rooms.items():
            if info["clean"] or info["occupied_by"] or info["cleaner_inside"]:
                continue
            if info["floor"] in self.ooo_floors:
                continue
            if room in self.ooo_rooms and room not in self.clean_after_evacuate:
                continue
            if room in self.clean_dispatched:
                continue
            dirty_for = now - (self.dirty_since.get(room) or now)
            urgency = 0
            if room in needed:
                urgency += 100 + max(0, 120 - (needed[room] - now))
            urgency += min(dirty_for, 240)  # 4-hour deadline pressure
            candidates.append((-urgency, room))
        candidates.sort()
        for _, room in candidates:
            if active >= self.max_cleaners:
                break
            if self.do_clean(room, "dirty room"):
                active += 1

    # -- repairs ------------------------------------------------------------------
    def dispatch_repairs(self):
        now = self.hotel_now or 360
        if self.repair_active:
            since = self.repair_active.get("since")
            if since is not None and now - since > 60:
                self.emit("repair_timeout", room=self.repair_active["room"])
                self.repair_active = None
            else:
                return
        if getattr(self, "repair_retry_after", None) and \
                now < self.repair_retry_after:
            return
        while self.repair_queue:
            job = self.repair_queue.pop(0)
            if job["room"] in self.ooo_rooms and \
                    job["room"] not in self.clean_after_evacuate:
                continue
            if self.do_repair(job["room"], job["reason"]):
                break
            self.repair_queue.insert(0, job)  # busy/503: try again later
            self.repair_retry_after = now + 15
            break

    # -- messages -------------------------------------------------------------------
    def handle_message(self, flat):
        mid = flat.get("message_id") or flat.get("id")
        if mid is None or mid in self.replied:
            return
        text = flat.get("text") or flat.get("message") or ""
        bid = flat.get("booking_id")
        b = self.bookings.get(bid) if bid else None
        if b is None and bid:
            self.ingest_booking({"booking_id": bid})
            b = self.bookings[bid]
        cls = classify_message(text)
        room = None
        m = re.search(r"\b([1-4]0[1-5])\b", text)
        if m:
            room = int(m.group(1))
        elif b:
            occupied = [r for r, i in self.rooms.items()
                        if i["occupied_by"] == bid]
            room = occupied[0] if occupied else (
                int(b["assigned_room"]) if b.get("assigned_room") else None)
        moved_to = None
        repair_sent = False
        # move the guest if the room is dangerous, dirty, or they asked to move
        # because of noise — all good reasons, never move without one
        if b and self.is_staying(b) and (cls.get("severe") or cls["dirty"]
                                         or (cls["noise"] and cls["wants_move"])):
            taken = {r for r, i in self.rooms.items() if i["occupied_by"]}
            if room:
                taken.discard(room)
            demand = self.upcoming_demand()
            new_room = self.choose_room(b, taken, demand, require_clean_free=True)
            if new_room and new_room != room:
                old_room = room
                if self.do_assign(b, new_room, "move: " + ",".join(cls["topics"])):
                    moved_to = new_room
                    room = new_room
                    if old_room and old_room not in self.ooo_rooms:
                        if old_room in self.rooms:
                            self.rooms[old_room]["occupied_by"] = None
                            self.rooms[old_room]["clean"] = False
                        self.dirty_since.setdefault(old_room, self.hotel_now)
        if cls["broken"] and room and not (cls["danger"] and has(text.lower(), r"\bfire\b", r"\bsmoke\b")):
            self.queue_repair(room, "guest message: " + text[:80],
                              priority=0 if cls["danger"] else 1)
            repair_sent = True
            self.dispatch_repairs()
        room_ready = bool(b and b.get("assigned_room")
                          and self.rooms.get(int(b["assigned_room"]), {}).get("clean"))
        if cls["early"] and b and not self.is_staying(b) and (
                b.get("arrival_min") is None
                or b["arrival_min"] <= (self.hotel_now or 0) + 180):
            b["arrived"] = True
            b["arrived_min"] = self.hotel_now
            self.plan_assignments()
            room_ready = bool(b.get("assigned_room"))
        text_reply = reply_text(cls, guest_name=(b or {}).get("guest"),
                                room=room, moved_to=moved_to,
                                repair_sent=repair_sent, room_ready=room_ready)
        status, payload = self.api.request("POST", "/reply", {
            "message_id": mid, "text": text_reply,
            "topics": cls["topics"], "escalate": cls["escalate"],
        })
        self.note_time(payload)
        self.emit("reply", message_id=mid, booking_id=bid, topics=cls["topics"],
                  escalate=cls["escalate"], moved_to=moved_to, status=status,
                  guest_text=text, error=None if status in (200, 201) else payload)
        if status in (200, 201, 409):
            self.replied.add(mid)
            self.stats["reply"] += 1
        else:
            self.pending_replies.append({"message_id": mid, "text": text_reply,
                                         "topics": cls["topics"],
                                         "escalate": cls["escalate"]})

    def retry_pending_replies(self):
        for item in list(self.pending_replies):
            status, payload = self.api.request("POST", "/reply", item)
            self.note_time(payload)
            self.emit("reply_retry", message_id=item["message_id"], status=status)
            if status in (200, 201, 409):
                self.replied.add(item["message_id"])
                self.pending_replies.remove(item)
                self.stats["reply"] += 1

    # -- notice -----------------------------------------------------------------------
    def handle_notice(self, text):
        parsed = parse_notice(text)
        self.notices.append({"text": text, "at": self.hotel_now, "parsed": parsed})
        self.emit("NOTICE", text=text, parsed={k: v for k, v in parsed.items()
                                               if k != "text"})
        # loud file so a human/agent supervisor can intervene by hand
        try:
            with open("NOTICE.txt", "a") as f:
                f.write(f"[{fmt_time(self.hotel_now)}] {text}\n")
        except OSError:
            pass
        if parsed["max_cleaners"]:
            self.max_cleaners = parsed["max_cleaners"]
        affected_rooms = set(parsed["rooms"])
        for floor in parsed["floors"]:
            affected_rooms.update(r for r, i in self.rooms.items()
                                  if i["floor"] == floor)
        # lift broken alone does not make rooms unusable
        rooms_unusable = (parsed["unusable"] or parsed["evacuate"]) and not (
            parsed["lift_broken"] and not parsed["rooms"] and not parsed["floors"])
        if (rooms_unusable or parsed["evacuate"]) and affected_rooms:
            for room in affected_rooms:
                self.ooo_rooms.add(room)
                self.clean_after_evacuate.add(room)
                if parsed.get("deadline") is not None:
                    hold = parsed.get("hold_minutes") or 0
                    self.ooo_until[room] = parsed["deadline"] + hold
            self.emit("notice_ooo", rooms=sorted(affected_rooms),
                      until={r: fmt_time(self.ooo_until.get(r)) for r in affected_rooms})
            self.evacuate_rooms(affected_rooms, reason="notice")
        for room in parsed["repair_rooms"]:
            if room not in self.ooo_rooms:
                self.queue_repair(room, "notice", priority=0)
        for room in parsed["clean_rooms"]:
            if room not in self.ooo_rooms:
                self.dirty_since[room] = (self.hotel_now or 0) - 1000
        if parsed["lift_broken"]:
            self.emit("notice_lift", note="lift broken; step-free guests are on "
                                          "floor 1; watch for mobility messages")
        self.dispatch_repairs()
        self.dispatch_cleaning()
        self.plan_assignments()

    def evacuate_rooms(self, rooms, reason):
        demand = self.upcoming_demand()
        taken = {r for r, i in self.rooms.items() if i["occupied_by"]}
        for other in self.bookings.values():
            if other.get("assigned_room") and str(other.get("status") or "").lower() \
                    not in ("cancelled", "checked_out", "left"):
                taken.add(int(other["assigned_room"]))
        for b in list(self.bookings.values()):
            current = b.get("assigned_room")
            if not current or int(current) not in rooms:
                continue
            if str(b.get("status") or "").lower() in ("cancelled", "checked_out", "left"):
                continue
            taken.discard(int(current))
            new_room = self.choose_room(b, taken, demand, require_clean_free=True)
            if new_room:
                if self.do_assign(b, new_room, f"{reason}: evacuate {current}"):
                    taken.add(new_room)
                    if int(current) in self.rooms:
                        self.rooms[int(current)]["occupied_by"] = None
            else:
                self.emit("EVACUATE_FAILED", booking_id=b["booking_id"],
                          guest=b.get("guest"), room=current,
                          note="no suitable clean room available")

    # -- supervisor directives ---------------------------------------------------------
    def load_directives(self):
        if not self.directives_path or not os.path.exists(self.directives_path):
            return
        try:
            with open(self.directives_path) as f:
                d = json.load(f)
        except Exception:
            return
        self.ooo_rooms.update(int(r) for r in d.get("ooo_rooms", []))
        self.ooo_floors.update(int(f) for f in d.get("ooo_floors", []))
        self.reserved_rooms.update(int(r) for r in d.get("reserved_rooms", []))
        if d.get("max_cleaners"):
            self.max_cleaners = int(d["max_cleaners"])
        for item in d.get("force_assign", []):
            key = item.get("id") or f"{item.get('booking_id')}-{item.get('room')}"
            if key in self.applied_directives:
                continue
            b = self.bookings.get(item.get("booking_id"))
            if b and item.get("room"):
                self.applied_directives.add(key)
                self.do_assign(b, int(item["room"]), "supervisor directive")

    # -- main loop ------------------------------------------------------------------------
    def refresh_state(self, loop):
        status, payload = self.api.request("GET", "/rooms")
        if status == 200:
            self.started = True
            self.ingest_rooms(payload)
        if loop % 30 == 1:
            # /bookings is an old, slow report: never block the main loop on it
            threading.Thread(target=self.fetch_bookings, daemon=True).start()
        if loop % 6 == 0:
            status, payload = self.api.request("GET", "/status")
            if status == 200:
                self.note_time(payload)
                if isinstance(payload, dict) and (
                        payload.get("finished") or payload.get("done")
                        or str(payload.get("status", "")).lower() in
                        ("finished", "complete", "completed", "ended")):
                    self.finished = True

    def fetch_bookings(self):
        if self.bookings_fetching:
            return
        self.bookings_fetching = True
        try:
            page, pages = 1, 1
            while page <= pages and page <= 12:
                status, payload = self.api.request("GET", f"/bookings?page={page}")
                if status != 200 or not isinstance(payload, dict):
                    break
                self.ingest_bookings(payload)
                pages = int(payload.get("pages") or 1)
                page += 1
            self.emit("bookings_refreshed", count=len(self.bookings), pages=pages)
        except Exception as e:
            self.emit("bookings_error", error=f"{type(e).__name__}: {e}")
        finally:
            self.bookings_fetching = False

    def resume_from_log(self, path):
        """Recover replied messages / event cursor / OOO rooms after a restart."""
        if not path or not os.path.exists(path):
            return
        try:
            with open(path) as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    if e.get("kind") == "reply" and e.get("status") in (200, 201, 409):
                        self.replied.add(e.get("message_id"))
                    if e.get("kind") == "event" and e.get("event_id"):
                        self.seen_event_ids.add(e["event_id"])
                    if e.get("kind") == "notice_ooo":
                        self.ooo_rooms.update(e.get("rooms") or [])
            self.event_cursor = 0  # replay: dedupe + replied set make it safe
            self.emit("resumed", cursor=self.event_cursor,
                      replied=len(self.replied), ooo=sorted(self.ooo_rooms),
                      seen_events=len(self.seen_event_ids))
        except OSError:
            pass

    def run(self, max_minutes=50, wait_start_minutes=20):
        deadline = time.time() + max_minutes * 60
        wait_deadline = time.time() + wait_start_minutes * 60
        loop = 0
        self.emit("bot_start", note="waiting for the day to start")
        while time.time() < deadline:
            loop += 1
            try:
                self.load_directives()
                status, _ = self.poll_events()
                if status == 200:
                    self.plan_assignments()
                    self.refresh_state(loop)
                    self.plan_assignments()
                    self.dispatch_cleaning()
                    self.dispatch_repairs()
                    if self.pending_replies:
                        self.retry_pending_replies()
                elif self.started:
                    s2, p2 = self.api.request("GET", "/status")
                    if s2 == 200:
                        self.note_time(p2)
                        if isinstance(p2, dict) and p2.get("finished"):
                            self.finished = True
                elif not self.started and time.time() > wait_deadline:
                    self.emit("bot_exit", reason="day never started")
                    return 2
                if self.finished:
                    self.emit("bot_exit", reason="day finished", stats=self.stats)
                    return 0
            except Exception as e:  # never die mid-day
                self.emit("bot_error", error=f"{type(e).__name__}: {e}")
            time.sleep(1.0 if self.started else 2.0)
        self.emit("bot_exit", reason="max runtime reached", stats=self.stats)
        return 0


def load_env(path):
    env = {}
    if path and os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
    return env


def main(argv=None):
    ap = argparse.ArgumentParser(description="Autonomous hotel operations agent")
    ap.add_argument("--env", default=".env")
    ap.add_argument("--log", default=None)
    ap.add_argument("--directives", default="directives.json")
    ap.add_argument("--max-minutes", type=float, default=50)
    ap.add_argument("--wait-start-minutes", type=float, default=20)
    args = ap.parse_args(argv)
    env = {**load_env(args.env), **os.environ}
    base = env.get("HOTEL_API_BASE", "https://ai-interview.azzurrohotels.com/api/hotel/v1")
    key = env.get("HOTEL_API_KEY")
    if not key:
        print("HOTEL_API_KEY is not set (env var or .env file)", file=sys.stderr)
        return 2
    log = None
    if args.log:
        os.makedirs(os.path.dirname(args.log) or ".", exist_ok=True)
        log = open(args.log, "a")
    bot = HotelBot(HotelAPI(base, key, log), log, directives_path=args.directives)
    bot.resume_from_log(args.log)
    return bot.run(max_minutes=args.max_minutes,
                   wait_start_minutes=args.wait_start_minutes)


if __name__ == "__main__":
    raise SystemExit(main())
