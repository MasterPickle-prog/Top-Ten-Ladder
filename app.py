import difflib
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import smtplib
import sqlite3
import time
import unicodedata
import urllib.request
from contextlib import closing
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from functools import lru_cache
from zoneinfo import ZoneInfo

from flask import Flask, Response, g, has_request_context, jsonify, render_template, render_template_string, request, send_from_directory, session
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


SMTP_HOST = os.environ.get("SMTP_HOST")
SMTP_PORT = int(os.environ.get("SMTP_PORT") or "587")
SMTP_USER = os.environ.get("SMTP_USER")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD")
MAIL_FROM = os.environ.get("MAIL_FROM") or SMTP_USER
SMTP_SSL = os.environ.get("SMTP_SSL") == "1" or SMTP_PORT == 465
EMAIL_CONFIGURED = bool(SMTP_HOST and MAIL_FROM)
TOKEN_TTL_SECONDS = 30 * 60
KV_PREFIX = "ladder:kv:"
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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
        conn.execute(
            "CREATE TABLE IF NOT EXISTS kv ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL, "
            "expires REAL NOT NULL)"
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


def kv_set(key, value, ttl):
    if USE_REDIS:
        redis_command("SET", KV_PREFIX + key, value, "EX", ttl)
        return
    now_seconds = time.time()
    with closing(connect()) as conn:
        conn.execute("DELETE FROM kv WHERE expires < ?", (now_seconds,))
        conn.execute(
            "INSERT INTO kv (key, value, expires) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires = excluded.expires",
            (key, value, now_seconds + ttl),
        )
        conn.commit()


def kv_get(key):
    if USE_REDIS:
        return redis_command("GET", KV_PREFIX + key)
    with closing(connect()) as conn:
        row = conn.execute("SELECT value, expires FROM kv WHERE key = ?", (key,)).fetchone()
    if row and row["expires"] > time.time():
        return row["value"]
    return None


def kv_take(key):
    if USE_REDIS:
        return redis_command("GETDEL", KV_PREFIX + key)
    with closing(connect()) as conn:
        row = conn.execute("SELECT value, expires FROM kv WHERE key = ?", (key,)).fetchone()
        conn.execute("DELETE FROM kv WHERE key = ?", (key,))
        conn.commit()
    if row and row["expires"] > time.time():
        return row["value"]
    return None


def kv_incr(key, ttl):
    if USE_REDIS:
        redis_command("SET", KV_PREFIX + key, "0", "EX", ttl, "NX")
        return int(redis_command("INCR", KV_PREFIX + key))
    now_seconds = time.time()
    with closing(connect()) as conn:
        row = conn.execute("SELECT value, expires FROM kv WHERE key = ?", (key,)).fetchone()
        if row and row["expires"] > now_seconds:
            count = int(row["value"]) + 1
            expires = row["expires"]
        else:
            count = 1
            expires = now_seconds + ttl
        conn.execute(
            "INSERT INTO kv (key, value, expires) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires = excluded.expires",
            (key, str(count), expires),
        )
        conn.commit()
    return count


def email_enabled():
    return EMAIL_CONFIGURED or not ON_VERCEL


def normalize_email(raw):
    email = str(raw or "").strip().lower()
    if len(email) > 254 or not EMAIL_PATTERN.match(email):
        return None
    return email


def email_hash(email):
    return hmac.new(app.secret_key.encode("utf-8"), ("email:" + email).encode("utf-8"), hashlib.sha256).hexdigest()


def mask_email(email):
    local, _, domain = email.partition("@")
    return local[:1] + "***@" + domain


def link_base_url():
    configured = os.environ.get("SITE_URL")
    if configured:
        return configured.rstrip("/") + "/"
    production = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL")
    if production:
        return "https://" + production.rstrip("/") + "/"
    if not ON_VERCEL:
        return request.url_root
    return None


def rate_limit_ip_hash():
    trusted = ON_VERCEL or TRUST_PROXY or bool(request.headers.get("X-Vercel-Id"))
    raw = ""
    if trusted:
        raw = (request.headers.get("X-Vercel-Forwarded-For") or request.headers.get("X-Real-Ip") or "").split(",")[0].strip()
        if not raw:
            chain = request.headers.get("X-Forwarded-For", "")
            raw = chain.split(",")[-1].strip() if chain else ""
    if not raw:
        raw = request.remote_addr or ""
    if not raw:
        return None
    return hmac.new(app.secret_key.encode("utf-8"), ("ip:" + raw).encode("utf-8"), hashlib.sha256).hexdigest()


def over_limit(name, limit, ttl):
    return kv_incr("rl:" + name, ttl) > limit


def send_email(to_address, subject, body):
    message = EmailMessage()
    message["From"] = MAIL_FROM
    message["To"] = to_address
    message["Subject"] = subject
    message.set_content(body)
    if SMTP_SSL:
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=10)
    else:
        server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10)
    with server:
        if not SMTP_SSL:
            server.starttls()
        if SMTP_USER:
            server.login(SMTP_USER, SMTP_PASSWORD or "")
        server.send_message(message)


def token_key(token):
    return "token:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_token(hashed_email, hint):
    token = secrets.token_urlsafe(32)
    kv_set(token_key(token), json.dumps({"email_hash": hashed_email, "hint": hint}), TOKEN_TTL_SECONDS)
    return token


def read_token(token, consume):
    if not token or len(token) > 200:
        return None
    raw = kv_take(token_key(token)) if consume else kv_get(token_key(token))
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("email_hash") else None


def parse_game(raw):
    if not raw:
        return None
    try:
        game = json.loads(raw)
    except ValueError:
        return None
    return game if isinstance(game, dict) else None


def daily_progress(game):
    if not game:
        return (-1, 0)
    finished = 1 if game.get("status") != "playing" else 0
    return (finished, MAX_LIVES - game.get("lives", MAX_LIVES))


def merge_records(account, anon):
    merged = {
        "points": account["points"] + anon["points"],
        "best_streak": max(account["best_streak"], anon["best_streak"]),
        "streak": account["streak"],
        "last_win_date": account["last_win_date"],
        "daily_date": account["daily_date"],
        "game": parse_game(account["daily_game"]),
    }
    account_last = account["last_win_date"] or ""
    anon_last = anon["last_win_date"] or ""
    if anon_last > account_last or (anon_last == account_last and anon["streak"] > account["streak"]):
        merged["streak"] = anon["streak"]
        merged["last_win_date"] = anon["last_win_date"]
    account_date = account["daily_date"] or ""
    anon_date = anon["daily_date"] or ""
    anon_game = parse_game(anon["daily_game"])
    if anon_date > account_date or (anon_date == account_date and anon_date and daily_progress(anon_game) > daily_progress(merged["game"])):
        merged["daily_date"] = anon["daily_date"]
        merged["game"] = anon_game
    return merged


def link_browser(hashed_email, hint):
    browser_key = player_key()
    account_key = "acct_" + hashed_email
    if session.get("acct") != account_key:
        if not session.get("acct"):
            merged = merge_records(fetch_player(account_key), fetch_player(browser_key))
            merged["player_key"] = account_key
            save_player(merged)
        session["acct"] = account_key
    session["acct_hint"] = hint
    session.permanent = True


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
        browser_key = player_key()
        key = session.get("acct") or browser_key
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
        "account": {
            "signed_in": bool(session.get("acct")),
            "hint": session.get("acct_hint") if session.get("acct") else None,
            "email_enabled": email_enabled(),
        },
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
    body = "User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /auth/\n\nSitemap: " + root + "/sitemap.xml\n"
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


SENT_MESSAGE = "If that address is valid, a sign-in link is on its way. It works once and expires in 30 minutes."


@app.post("/api/email/start")
def api_email_start():
    session.permanent = True
    if not email_enabled():
        return jsonify(result="unavailable", message="Email sign-in isn't available right now."), 503
    payload = request.get_json(silent=True) or {}
    email = normalize_email(payload.get("email"))
    if not email:
        return jsonify(result="invalid", message="Enter a valid email address."), 400

    hashed = email_hash(email)
    ip_hash = rate_limit_ip_hash()
    blocked = over_limit("email:" + hashed, 3, 3600)
    blocked = over_limit("browser:" + player_key(), 6, 3600) or blocked
    if ip_hash:
        blocked = over_limit("ip:" + ip_hash, 15, 3600) or blocked
    if blocked:
        return jsonify(result="limited", message="Too many requests. Please try again later."), 429

    base = link_base_url()
    if base is None:
        app.logger.error("SITE_URL is not set, so sign-in links cannot be built.")
        return jsonify(result="unavailable", message="Email sign-in isn't available right now."), 503

    token = create_token(hashed, mask_email(email))
    link = base + "auth/verify?token=" + token
    if EMAIL_CONFIGURED:
        body = (
            "Open this link to sign in to top-10 ladder and save your streak and points to this email:\n\n"
            + link
            + "\n\nOpen it in the browser where you want to be signed in. The link works once and expires in 30 minutes. If you didn't ask for it, you can ignore this email.\n"
        )
        try:
            send_email(email, "Your top-10 ladder sign-in link", body)
        except Exception:
            app.logger.exception("Could not send the sign-in email.")
            return jsonify(result="unavailable", message="Couldn't send the email right now. Please try again later."), 503
        return jsonify(result="sent", message=SENT_MESSAGE)

    print("Sign-in link (development only): " + link)
    return jsonify(result="sent", message=SENT_MESSAGE, dev_link=link)


VERIFY_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<meta name="referrer" content="no-referrer">
<meta name="theme-color" content="#150c27">
<title>top-10 ladder: {% if status == "notfound" %}page not found{% elif status == "error" %}something went wrong{% else %}sign in{% endif %}</title>
<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" href="/favicons/favicon.svg" type="image/svg+xml" sizes="any">
<link rel="preload" href="/fonts/syne-mono-latin.woff2" as="font" type="font/woff2" crossorigin>
<style>
  @font-face {
    font-family: "Syne Mono";
    font-style: normal;
    font-weight: 400;
    font-display: swap;
    src: url("/fonts/syne-mono-latin.woff2") format("woff2");
    unicode-range: U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD;
  }
  @font-face {
    font-family: "Syne Mono";
    font-style: normal;
    font-weight: 400;
    font-display: swap;
    src: url("/fonts/syne-mono-latin-ext.woff2") format("woff2");
    unicode-range: U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, U+A720-A7FF;
  }
  :root {
    --blue: #150c27;
    --sheet: #1d1236;
    --chalk: #e4dcf2;
    --dim: rgba(228, 220, 242, 0.6);
    --navy: #1a0f2e;
    --leaf: #62c785;
    --coral: #ff8c7a;
    --font: "Syne Mono", ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html { font-synthesis: none; }
  body {
    margin: 0;
    min-height: 100vh;
    display: flex;
    justify-content: center;
    align-items: flex-start;
    padding: 48px 16px;
    background-color: var(--blue);
    color: var(--chalk);
    font-family: var(--font);
    font-weight: 400;
    line-height: 1.5;
  }
  main { width: 100%; max-width: 520px; background: var(--sheet); border: 1.5px solid var(--chalk); padding: 28px 26px 30px; }
  h1 { margin: 0 0 18px; font-size: 1.8rem; font-weight: 400; letter-spacing: -0.04em; line-height: 1; }
  p { margin: 0 0 16px; font-size: 0.92rem; }
  p.small { font-size: 0.78rem; color: var(--dim); }
  strong { font-weight: 400; color: var(--leaf); }
  .bad { color: var(--coral); }
  button, a.button {
    display: inline-block;
    padding: 14px 24px;
    font-family: inherit;
    font-size: 0.95rem;
    background: var(--chalk);
    color: var(--navy);
    border: 1.5px solid var(--chalk);
    cursor: pointer;
    text-decoration: none;
  }
  button:hover, a.button:hover { background: var(--sheet); color: var(--chalk); }
</style>
</head>
<body>
<main>
  <h1>top-10 ladder</h1>
  {% if status == "confirm" %}
  <p>Confirm that you want to sign in on this browser as <strong>{{ hint }}</strong>.</p>
  <form method="post" action="/auth/confirm">
    <input type="hidden" name="token" value="{{ token }}">
    <button type="submit">confirm sign-in</button>
  </form>
  <p class="small" style="margin-top: 18px;">Your streak and points will be saved to this email. If you didn't ask for this, close this page and nothing will happen.</p>
  {% elif status == "done" %}
  <p>You're signed in as <strong>{{ hint }}</strong>. Your streak and points are saved to your email, and this browser stays signed in.</p>
  <a class="button" href="/">go to the game</a>
  {% elif status == "notfound" %}
  <p class="bad">That page doesn't exist.</p>
  <a class="button" href="/">back to the game</a>
  {% elif status == "error" %}
  <p class="bad">Something went wrong on our side. Please try again in a moment.</p>
  <a class="button" href="/">back to the game</a>
  {% else %}
  <p class="bad">This sign-in link is invalid or has expired. Links work once and last 30 minutes.</p>
  <a class="button" href="/">back to the game</a>
  {% endif %}
</main>
</body>
</html>
"""


def verify_page(status, hint="", token=""):
    response = Response(render_template_string(VERIFY_PAGE, status=status, hint=hint, token=token))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


@app.get("/fonts/<path:filename>")
def fonts(filename):
    response = send_from_directory(os.path.join(BASE_DIR, "fonts"), filename, max_age=31536000)
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


@app.get("/manifest.webmanifest")
def manifest():
    data = {
        "name": "top-10 ladder",
        "short_name": "top-10",
        "description": "A daily ranking puzzle. Fill in all 10 spots of a Top-10 list in the right order.",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#150c27",
        "theme_color": "#150c27",
        "icons": [
            {"src": "/favicons/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/favicons/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    }
    response = Response(json.dumps(data), mimetype="application/manifest+json")
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


def wants_json():
    return request.path.startswith("/api/")


@app.errorhandler(404)
def handle_not_found(error):
    if wants_json():
        return jsonify(result="error", message="Not found."), 404
    return verify_page("notfound"), 404


@app.errorhandler(405)
def handle_method_not_allowed(error):
    if wants_json():
        return jsonify(result="error", message="That action isn't allowed here."), 405
    return verify_page("notfound"), 405


@app.errorhandler(500)
def handle_server_error(error):
    if wants_json():
        return jsonify(result="error", message="Something went wrong on our side. Please try again."), 500
    return verify_page("error"), 500


@app.get("/auth/verify")
def auth_verify():
    data = read_token(request.args.get("token", ""), consume=False)
    if not data:
        return verify_page("invalid")
    return verify_page("confirm", hint=data.get("hint", ""), token=request.args.get("token", ""))


@app.post("/auth/confirm")
def auth_confirm():
    data = read_token(request.form.get("token", ""), consume=True)
    if not data:
        return verify_page("invalid")
    link_browser(data["email_hash"], data.get("hint", ""))
    return verify_page("done", hint=data.get("hint", ""))


@app.post("/api/email/signout")
def api_email_signout():
    session.pop("acct", None)
    session.pop("acct_hint", None)
    session["pid"] = secrets.token_urlsafe(24)
    session.permanent = True
    g.pop("player", None)
    return jsonify(result="signed_out", message="Signed out of this browser.", state=public_state())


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
