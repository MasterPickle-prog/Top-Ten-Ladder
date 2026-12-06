import difflib
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import sqlite3
import unicodedata
import urllib.request
from contextlib import closing
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from flask import Flask, Response, g, has_request_context, jsonify, render_template, request, send_from_directory, session
from werkzeug.middleware.proxy_fix import ProxyFix

from categories import CATEGORIES

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ON_VERCEL = bool(os.environ.get("VERCEL"))
TRUST_PROXY = bool(os.environ.get("TRUST_PROXY"))

REDIS_URL = os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL")
REDIS_TOKEN = os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN")
USE_REDIS = bool(REDIS_URL and REDIS_TOKEN)
REDIS_PREFIX = "ladder:player:"
REDIS_TTL_SECONDS = 400 * 24 * 60 * 60
STATS_PREFIX = "ladder:stats:"
STATS_TTL_SECONDS = 120 * 24 * 60 * 60
BUCKETS = ["1", "2", "3", "4", "5", "fail"]

TIMEZONE_NAME = os.environ.get("TIMEZONE")
TIMEZONE = ZoneInfo(TIMEZONE_NAME) if TIMEZONE_NAME else None
USE_CLIENT_TIMEZONE = os.environ.get("CLIENT_TIMEZONE", "1") != "0"

if os.environ.get("LADDER_DB"):
    DB_PATH = os.environ["LADDER_DB"]
elif ON_VERCEL:
    DB_PATH = "/tmp/ladder.db"
else:
    DB_PATH = os.path.join(BASE_DIR, "ladder.db")

MAX_LIVES = 5
BOARD_SIZE = 10
MARK_CODES = {"green": "g", "yellow": "y", "grey": "n", "empty": "e"}
FUZZY_CUTOFF = 0.8
MAX_GUESS_LENGTH = 40
LAUNCH_DATE = date(2026, 11, 29)


def load_secret_key():
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    if ON_VERCEL:
        raise RuntimeError("Set the SECRET_KEY environment variable in your Vercel project settings.")
    key_path = os.path.join(BASE_DIR, ".secret_key")
    if os.path.exists(key_path):
        with open(key_path, encoding="utf-8") as handle:
            return handle.read().strip()
    key = secrets.token_hex(32)
    with open(key_path, "w", encoding="utf-8") as handle:
        handle.write(key)
    return key


app = Flask(__name__, static_folder="favicons", static_url_path="/favicons")
app.secret_key = load_secret_key()
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=365)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = ON_VERCEL

if TRUST_PROXY or ON_VERCEL:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)


@app.after_request
def add_headers(response):
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with closing(connect()) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS players ("
            "player_key TEXT PRIMARY KEY, "
            "points INTEGER NOT NULL DEFAULT 0, "
            "streak INTEGER NOT NULL DEFAULT 0, "
            "best_streak INTEGER NOT NULL DEFAULT 0, "
            "last_win_date TEXT, "
            "daily_date TEXT, "
            "daily_game TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS daily_stats ("
            "day TEXT NOT NULL, "
            "bucket TEXT NOT NULL, "
            "count INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (day, bucket))"
        )
        conn.commit()


if not USE_REDIS:
    init_db()
    if ON_VERCEL:
        print("WARNING: no Redis store connected. Streaks and points will not persist on Vercel.")


def player_key():
    pid = session.get("pid")
    if not pid:
        pid = secrets.token_urlsafe(24)
        session["pid"] = pid
    session.permanent = True
    digest = hmac.new(app.secret_key.encode("utf-8"), pid.encode("utf-8"), hashlib.sha256)
    return digest.hexdigest()


def default_record(key):
    return {
        "player_key": key,
        "points": 0,
        "streak": 0,
        "best_streak": 0,
        "last_win_date": None,
        "daily_date": None,
        "daily_game": None,
    }


def redis_command(*parts):
    request_object = urllib.request.Request(
        REDIS_URL,
        data=json.dumps(list(parts)).encode("utf-8"),
        headers={"Authorization": "Bearer " + REDIS_TOKEN, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request_object, timeout=8) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("error"):
        raise RuntimeError(payload["error"])
    return payload.get("result")


def fetch_player(key):
    if USE_REDIS:
        record = default_record(key)
        raw = redis_command("GET", REDIS_PREFIX + key)
        if raw:
            record.update(json.loads(raw))
        record["player_key"] = key
        return record
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM players WHERE player_key = ?", (key,)).fetchone()
        if row is None:
            conn.execute("INSERT INTO players (player_key) VALUES (?)", (key,))
            conn.commit()
            row = conn.execute("SELECT * FROM players WHERE player_key = ?", (key,)).fetchone()
        return dict(row)


def save_player(record):
    fields = {
        "points": record["points"],
        "streak": record["streak"],
        "best_streak": record["best_streak"],
        "last_win_date": record["last_win_date"],
        "daily_date": record["daily_date"],
        "daily_game": json.dumps(record["game"]),
    }
    if USE_REDIS:
        redis_command("SET", REDIS_PREFIX + record["player_key"], json.dumps(fields), "EX", REDIS_TTL_SECONDS)
        return
    with closing(connect()) as conn:
        conn.execute(
            "UPDATE players SET points = ?, streak = ?, best_streak = ?, last_win_date = ?, "
            "daily_date = ?, daily_game = ? WHERE player_key = ?",
            (
                fields["points"],
                fields["streak"],
                fields["best_streak"],
                fields["last_win_date"],
                fields["daily_date"],
                fields["daily_game"],
                record["player_key"],
            ),
        )
        conn.commit()


def record_daily_result(day_iso, bucket):
    if USE_REDIS:
        key = STATS_PREFIX + day_iso
        redis_command("HINCRBY", key, bucket, 1)
        redis_command("EXPIRE", key, STATS_TTL_SECONDS)
        return
    with closing(connect()) as conn:
        conn.execute(
            "INSERT INTO daily_stats (day, bucket, count) VALUES (?, ?, 1) "
            "ON CONFLICT(day, bucket) DO UPDATE SET count = count + 1",
            (day_iso, bucket),
        )
        conn.commit()


def load_distribution_counts(day_iso):
    raw = {}
    if USE_REDIS:
        result = redis_command("HGETALL", STATS_PREFIX + day_iso) or {}
        if isinstance(result, dict):
            raw = result
        else:
            raw = dict(zip(result[0::2], result[1::2]))
    else:
        with closing(connect()) as conn:
            rows = conn.execute("SELECT bucket, count FROM daily_stats WHERE day = ?", (day_iso,)).fetchall()
        raw = {row["bucket"]: row["count"] for row in rows}
    return [int(raw.get(bucket, 0)) for bucket in BUCKETS]


def build_distribution(record):
    game = record["game"]
    mine = len(BUCKETS) - 1 if game["status"] == "lost" else MAX_LIVES - game["lives"]
    try:
        counts = load_distribution_counts(record["daily_date"])
    except Exception:
        return None
    counts[mine] = max(counts[mine], 1)
    total = sum(counts)
    cumulative = sum(counts[: mine + 1])
    return {
        "counts": counts,
        "mine": mine,
        "total": total,
        "percent": round(cumulative * 100 / total, 1),
    }


def normalize(text):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    if text.startswith("the "):
        text = text[4:]
    return text


def build_lookup(category):
    lookup = {}
    for rank, answer in enumerate(category["answers"], start=1):
        for label in [answer["name"], *answer["aliases"]]:
            lookup[normalize(label)] = rank
    return lookup


LOOKUPS = {cid: build_lookup(cat) for cid, cat in CATEGORIES.items()}
DECOYS = {cid: {normalize(d) for d in cat.get("decoys", [])} for cid, cat in CATEGORIES.items()}


def match_guess(category_id, raw_guess):
    key = normalize(raw_guess)
    if not key:
        return None
    lookup = LOOKUPS[category_id]
    if key in lookup:
        return lookup[key]
    if key in DECOYS[category_id]:
        return None
    if len(key) >= 4:
        close = difflib.get_close_matches(key, lookup.keys(), n=1, cutoff=FUZZY_CUTOFF)
        if close:
            return lookup[close[0]]
    return None


def grade_board(category_id, guesses, previous_marks):
    ranks = []
    for index, text in enumerate(guesses):
        if previous_marks[index] == "green":
            ranks.append(index + 1)
        elif normalize(text):
            ranks.append(match_guess(category_id, text))
        else:
            ranks.append(None)

    marks = ["empty"] * BOARD_SIZE
    used = set()

    for index, rank in enumerate(ranks):
        if rank == index + 1:
            marks[index] = "green"
            used.add(rank)

    for index, rank in enumerate(ranks):
        if marks[index] == "green":
            continue
        if not normalize(guesses[index]):
            marks[index] = "empty"
        elif rank is None or rank in used:
            marks[index] = "grey"
        else:
            marks[index] = "yellow"
            used.add(rank)

    return marks


@lru_cache(maxsize=64)
def load_zone(name):
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def active_timezone():
    if USE_CLIENT_TIMEZONE and has_request_context():
        name = request.headers.get("X-Timezone", "").strip()[:64]
        if name:
            zone = load_zone(name)
            if zone is not None:
                return zone
    return TIMEZONE


def now():
    zone = active_timezone()
    if zone is not None:
        return datetime.now(zone)
    return datetime.now()


def grade_extra(category_id, text):
    if not normalize(text):
        return "empty"
    return "yellow" if match_guess(category_id, text) is not None else "grey"


def today():
    local = now().date()
    floor = g.get("date_floor") if has_request_context() else None
    if floor is not None and floor > local:
        return floor
    return local


def seconds_until_midnight():
    current = now()
    tomorrow = datetime.combine(today() + timedelta(days=1), datetime.min.time(), tzinfo=current.tzinfo)
    return max(0, int((tomorrow - current).total_seconds()))


def raw_cycle_order(cycle):
    ids = sorted(CATEGORIES)
    random.Random(cycle).shuffle(ids)
    return ids


@lru_cache(maxsize=None)
def cycle_order(cycle):
    ids = raw_cycle_order(cycle)
    if cycle > 0 and len(ids) > 2 and ids[0] == raw_cycle_order(cycle - 1)[-1]:
        ids[0], ids[1] = ids[1], ids[0]
    return tuple(ids)


def day_number(day):
    return max(0, (day - LAUNCH_DATE).days)


def daily_category_id(day):
    cycle, position = divmod(day_number(day), len(CATEGORIES))
    return cycle_order(cycle)[position]


TITLE_PREFIX = "Top 10"
TITLE_WORD_MODE_COUNT = 5


def parse_title(title):
    if title.startswith(TITLE_PREFIX):
        prefix = TITLE_PREFIX
        rest = title[len(prefix):].strip()
    else:
        prefix = ""
        rest = title
    tokens = []
    depth = 0
    for token in rest.split():
        if token.startswith("("):
            depth += 1
        tokens.append((token, depth > 0))
        if token.endswith(")") and depth > 0:
            depth -= 1
    return prefix, tokens


def third_of(count):
    if count <= 0:
        return 0
    return min(count, max(1, int(count / 3 + 0.5)))


def masked_title(title, lives_lost, status):
    if status != "playing":
        return title
    lives_lost = max(0, min(lives_lost, MAX_LIVES))
    prefix, tokens = parse_title(title)
    plain = [token for token, in_parentheses in tokens if not in_parentheses]
    has_parentheses = any(in_parentheses for token, in_parentheses in tokens)
    counts = [sum(1 for ch in token if ch.isalnum()) for token in plain]
    shown = []

    if len(plain) == TITLE_WORD_MODE_COUNT and lives_lost > 0:
        shown = plain[: 1 + lives_lost]
    else:
        total = sum(counts)
        first = counts[0] if counts else 0
        second = third_of(counts[1]) if len(counts) > 1 else 0
        start = first + second
        if len(plain) == TITLE_WORD_MODE_COUNT:
            remaining = start
        else:
            remaining = start + (total - start) * lives_lost // MAX_LIVES
        for token, count in zip(plain, counts):
            if count <= remaining:
                shown.append(token)
                remaining -= count
                continue
            if remaining > 0:
                chars = []
                seen = 0
                for ch in token:
                    if ch.isalnum():
                        if seen == remaining:
                            break
                        seen += 1
                    chars.append(ch)
                while chars and not chars[-1].isalnum():
                    chars.pop()
                shown.append("".join(chars))
            break

    if shown == plain and not has_parentheses:
        return title
    return " ".join(part for part in [prefix] + shown if part) + "..."


def new_game(category_id):
    return {
        "category_id": category_id,
        "values": [""] * BOARD_SIZE,
        "marks": ["empty"] * BOARD_SIZE,
        "lives": MAX_LIVES,
        "status": "playing",
        "extra_value": "",
        "extra_mark": "empty",
    }


def current_player():
    if "player" not in g:
        key = player_key()
        record = fetch_player(key)
        known_dates = [date.fromisoformat(value) for value in (record["daily_date"], record["last_win_date"]) if value]
        g.date_floor = max(known_dates) if known_dates else None
        current = today()
        expected = daily_category_id(current)
        game = json.loads(record["daily_game"]) if record["daily_game"] else None
        if record["daily_date"] != current.isoformat() or game is None or game["category_id"] != expected:
            game = new_game(expected)
            record["daily_date"] = current.isoformat()
            record["game"] = game
            save_player(record)
        record["game"] = game
        g.player = record
    return g.player


def live_streak(record, current):
    last = record["last_win_date"]
    if not last:
        return 0
    gap = (current - date.fromisoformat(last)).days
    if gap <= 1:
        return record["streak"]
    return 0


def settle_daily(record, won):
    current = today()
    if won:
        if record["last_win_date"] == current.isoformat():
            award = 0
        else:
            before = live_streak(record, current)
            award = before + 1
            record["streak"] = before + 1
            record["best_streak"] = max(record["best_streak"], record["streak"])
            record["points"] = record["points"] + award
            record["last_win_date"] = current.isoformat()
        record["game"]["award"] = award
        return award
    record["streak"] = 0
    record["game"]["award"] = 0
    return 0


def start_free_round(free, counts_as_round=True):
    queue = list(free["queue"])
    if not queue:
        queue = list(CATEGORIES)
        random.shuffle(queue)
        previous = free["game"]["category_id"] if free["game"] else None
        if queue[0] == previous and len(queue) > 1:
            queue[0], queue[-1] = queue[-1], queue[0]
    category_id = queue.pop(0)
    free["queue"] = queue
    free["game"] = new_game(category_id)
    if counts_as_round:
        free["rounds"] = free["rounds"] + 1


def get_free():
    free = session.get("free")
    if not free:
        free = {"game": None, "queue": [], "rounds": 0, "wins": 0}
    if free["game"] is None or free["game"]["category_id"] not in CATEGORIES:
        start_free_round(free)
    session["free"] = free
    return free


def daily_finished():
    return current_player()["game"]["status"] != "playing"


def active_mode(show_daily_result=False):
    if show_daily_result or not daily_finished():
        return "daily"
    return "free"


def current_game(show_daily_result=False):
    mode = active_mode(show_daily_result)
    if mode == "free":
        free = get_free()
        return mode, free["game"], free
    return mode, current_player()["game"], None


def date_label(day):
    return day.strftime("%B") + " " + str(day.day) + ", " + str(day.year)


def public_state(show_daily_result=False):
    mode, game, free = current_game(show_daily_result)
    category = CATEGORIES[game["category_id"]]
    status = game["status"]

    slots = []
    for index, answer in enumerate(category["answers"]):
        mark = game["marks"][index]
        slot = {"rank": index + 1, "mark": mark, "value": game["values"][index]}
        if mark == "green":
            slot["name"] = answer["name"]
            slot["detail"] = answer["detail"]
        elif status != "playing":
            slot["mark"] = "missed"
            slot["name"] = answer["name"]
            slot["detail"] = answer["detail"]
        slots.append(slot)

    current = today()
    record = current_player()
    daily_game = record["game"]
    done = daily_game["status"] != "playing"
    streak = live_streak(record, current)
    saved_free = session.get("free") or {}

    return {
        "mode": mode,
        "title": masked_title(category["title"], MAX_LIVES - game["lives"], status),
        "slots": slots,
        "lives": game["lives"],
        "max_lives": MAX_LIVES,
        "status": status,
        "greens": game["marks"].count("green"),
        "attempts": MAX_LIVES - game["lives"],
        "history": game.get("history", []),
        "extra": {"value": game.get("extra_value", ""), "mark": game.get("extra_mark", "empty")},
        "daily": {
            "number": day_number(current) + 1,
            "label": date_label(current),
            "short": current.strftime("%b").lower() + " " + str(current.day),
            "done": done,
            "award": daily_game.get("award", 0),
            "seconds_left": seconds_until_midnight(),
        },
        "free": {
            "round": saved_free.get("rounds", 0),
            "wins": saved_free.get("wins", 0),
        },
        "distribution": build_distribution(record) if (done and mode == "daily") else None,
        "stats": {
            "points": record["points"],
            "streak": streak,
            "best_streak": record["best_streak"],
            "next_award": streak + 1,
        },
    }


def site_url():
    configured = os.environ.get("SITE_URL")
    if configured:
        return configured.rstrip("/") + "/"
    return request.url_root


@app.get("/")
def index():
    return render_template("index.html", max_lives=MAX_LIVES, site_url=site_url())


@app.get("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(BASE_DIR, "favicons"), "favicon.ico", mimetype="image/x-icon")


@app.get("/robots.txt")
def robots():
    root = site_url().rstrip("/")
    body = "User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: " + root + "/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


@app.get("/sitemap.xml")
def sitemap():
    root = site_url().rstrip("/")
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url><loc>" + root + "/</loc></url>\n"
        "</urlset>\n"
    )
    return Response(body, mimetype="application/xml")


@app.get("/api/state")
def api_state():
    session.permanent = True
    payload = public_state()
    session.modified = True
    return jsonify(payload)


@app.post("/api/guess")
def api_guess():
    session.permanent = True
    mode, game, free = current_game()

    if game["status"] != "playing":
        return jsonify(result="over", message="This round is over.", state=public_state())

    payload = request.get_json(silent=True) or {}
    raw = payload.get("guesses")
    if not isinstance(raw, list) or len(raw) != BOARD_SIZE:
        return jsonify(result="invalid", message="Expected 10 guess boxes.", state=public_state()), 400

    guesses = [str(item or "").strip()[:MAX_GUESS_LENGTH] for item in raw]
    extra = str(payload.get("extra") or "").strip()[:MAX_GUESS_LENGTH]
    previous_marks = list(game["marks"])

    has_new_input = any(
        normalize(text) for index, text in enumerate(guesses) if previous_marks[index] != "green"
    )
    if not has_new_input:
        return jsonify(result="empty", message="Fill in at least one box before guessing. No life lost.", state=public_state())

    marks = grade_board(game["category_id"], guesses, previous_marks)
    game["values"] = guesses
    game["marks"] = marks
    game["extra_value"] = extra
    game["extra_mark"] = grade_extra(game["category_id"], extra)
    game["history"] = list(game.get("history", [])) + ["".join(MARK_CODES[mark] for mark in marks)]

    greens = marks.count("green")
    yellows = marks.count("yellow")
    greys = marks.count("grey")

    if greens == BOARD_SIZE:
        game["status"] = "won"
        result = "won"
        if mode == "daily":
            record_daily_result(current_player()["daily_date"], str(MAX_LIVES - game["lives"] + 1))
            award = settle_daily(current_player(), True)
            message = "Perfect ladder! You earned +" + str(award) + (" point." if award == 1 else " points.")
        else:
            free["wins"] = free["wins"] + 1
            message = "Perfect ladder! All 10 are in the right place."
    else:
        game["lives"] = game["lives"] - 1
        if game["lives"] <= 0:
            game["status"] = "lost"
            result = "lost"
            message = "Out of lives! Here is the full ladder."
            if mode == "daily":
                record_daily_result(current_player()["daily_date"], "fail")
                settle_daily(current_player(), False)
        else:
            result = "graded"
            lives = game["lives"]
            message = (
                str(greens) + " green, " + str(yellows) + " yellow, " + str(greys) + " grey. "
                + str(lives) + (" life" if lives == 1 else " lives") + " left."
            )

    if mode == "daily":
        save_player(current_player())
    session.modified = True
    return jsonify(result=result, message=message, state=public_state(show_daily_result=(mode == "daily")))


@app.post("/api/next")
def api_next():
    session.permanent = True
    mode, game, free = current_game()
    if mode != "free":
        return jsonify(result="blocked", message="The daily puzzle only comes once a day.", state=public_state()), 400
    if game["status"] == "playing":
        return jsonify(result="blocked", message="Finish this round first.", state=public_state()), 400
    start_free_round(free)
    session["free"] = free
    session.modified = True
    return jsonify(result="new_round", message="New category!", state=public_state())


@app.post("/api/skip")
def api_skip():
    session.permanent = True
    mode, game, free = current_game()
    if mode != "free":
        return jsonify(result="blocked", message="The daily puzzle can't be skipped.", state=public_state()), 400
    if game["status"] != "playing":
        return jsonify(result="blocked", message="This round is already over.", state=public_state()), 400
    start_free_round(free, counts_as_round=False)
    session["free"] = free
    session.modified = True
    return jsonify(result="skipped", message="Skipped! Here's a new category.", state=public_state())


if __name__ == "__main__":
    app.run(debug=True)
