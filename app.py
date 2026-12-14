# IP : 35.155.77.223
# Site : http://35.155.77.223:8000


# Routes:
# GET /             -> index.html + set the cookie if the browser doesn't have one
# GET /search?q=... -> save the search, then 303 redirect back to /
# GET /api/history  -> this browser's searches, newest first
# GET /dump         -> everything we know about every client
# GET /ad           -> run one ad auction, return the winning ad's HTML
# POST /ad/feedback -> record a complaint about an ad
# GET /fp/<file>    -> the fingerprinting scripts that index.html imports
# POST /api/fingerprint -> save this browser's fingerprint, and give back its old cookie if it cleared its cookies


import os
import json  # reading segments.json
import math  # math.isfinite: rejects bid prices like NaN / Infinity
import hashlib  # sha256: turns a browser's fingerprint into one short visitor_id
import time  # time.monotonic(): a stopwatch for the tmax deadline
import uuid  # generating and validating UUIDs (the random tracking ids)
from concurrent.futures import ThreadPoolExecutor, wait  # ask all 4 DSPs at the same time
from datetime import timezone  # converting database timestamps to UTC

import joblib    # loads the trained inference model from model.joblib
import psycopg
import requests  # makes HTTP requests from our server to the DSPs
from psycopg.types.json import Jsonb  # wraps a python dict so postgres stores it in a JSONB column

from flask import Flask, send_file, send_from_directory, jsonify, request, redirect
# Flask      -> the web app itself
# send_file  -> sends a file from disk byte-for-byte
# send_from_directory -> same as send_file, but only for files inside one folder (blocks paths like ../app.py)
# jsonify    -> turns a python dict into a JSON response (sets Content-Type: application/json)
# request    -> the incoming request: its cookies, ?query params, IP address, path, etc.
# redirect   -> builds a response telling the browser to go to a different URL

app = Flask(__name__)
# keep JSON keys in the order we write them (flask sorts them alphabetically by default)
app.json.sort_keys = False
# reject request bodies bigger than 64 KB (a fingerprint is only a few KB), so nobody can fill the database with giant junk
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

# absolute path of the folder this file is in, so index.html is found no matter where the server starts
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# where the database is. the server sets DATABASE_URL in its systemd file.
# (three slashes = no host given -> connect through the local socket file instead of over the network)
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql:///googly")

COOKIE_NAME = "boogle_id" # name of the tracking cookie (kept from an earlier name of the site, so existing visitors keep their cookie)
COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 year in seconds 

## Return the browser's boogle_id if it sent a valid UUID, otherwise None
def get_client_id():
    # request.cookies is a dict of the cookies the browser sent; .get returns None if boogle_id isn't there
    raw = request.cookies.get(COOKIE_NAME)
    if raw is None:
        # no cookie -> brand-new visitor 
        return None
    try:
        # uuid.UUID() raises ValueError if raw isn't a valid UUID; str() turns it back into the standard
        return str(uuid.UUID(raw))
    except ValueError:
        # cookie exists but isn't a real UUID (someone tampered with it) -> treat as a new visitor
        return None


## Turn a database timestamp into the correct format, e.g. 2026-09-16T18:04:11.512Z (UTC, milliseconds)
def format_ts(dt):
    # postgres gives back a datetime in the server's timezone; convert it to UTC so the "Z" (= UTC) is true
    dt = dt.astimezone(timezone.utc)
    # strftime builds "2026-09-16T18:04:11." then we add exactly 3 digits of milliseconds + "Z"
    # (microsecond // 1000 = milliseconds, :03d pads with zeros so 5 ms becomes "005")
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


## Attach the boogle_id cookie to a response
# called by / (new visitors) and /api/fingerprint (giving a browser back its old cookie)
def set_boogle_cookie(response, client_id):
    # adds a Set-Cookie header to the response; the browser stores it and sends it back on every request
    response.set_cookie(
        COOKIE_NAME,
        client_id,
        max_age=COOKIE_MAX_AGE,  # persistent: survives closing the browser (without it, it's a session cookie)
        path="/",  # the cookie applies to / (and every path under it, so /search and /api/history get it too)
        samesite="Lax",  # sent when on googly or following a link to it, but not on most requests from other sites
        secure=False,  # no HTTPS on our server, so Secure would stop the browser from ever sending it
        httponly=True,  # page JavaScript can't read it; the browser still sends it automatically
    )


## Record that this client just visited: create/update their clients row and log the request. Returns the request_id
## cur = a database cursor (the object we send SQL through); 
# called by /, /search, /api/history and /api/fingerprint
def track(cur, client_id):
    # new client -> insert (first_seen and last_seen default to now). known client -> just bump last_seen
    # ON CONFLICT (client_id) kicks in when a row with this client_id already exists (it's the primary key)
    cur.execute(
        """
        INSERT INTO clients (client_id) VALUES (%s)
        ON CONFLICT (client_id) DO UPDATE SET last_seen = now()
        """,
        (client_id,),
    )
    # log this visit with the visitor's IP, the page they came from, and the path they asked for
    #   request.remote_addr -> IP address the request came from (this is what feeds "ips" and "latest_ip" in /dump)
    #   request.referrer    -> the Referer header: the page the browser was on before (can be None)
    #   request.path        -> which route was requested, e.g. "/" or "/search"
    # ts isn't listed because the table fills it in with now() automatically
    # RETURNING request_id -> hand back the id postgres just gave this new row
    cur.execute(
        """
        INSERT INTO requests (client_id, ip, referer, path)
        VALUES (%s, %s, %s, %s)
        RETURNING request_id
        """,
        (client_id, request.remote_addr, request.referrer, request.path),
    )
    # return the request id; fetchone() returns the one result row as a tuple, e.g. (42,) -> [0] grabs the number out of it
    return cur.fetchone()[0]


## All of one client's searches, newest first, as a list of dicts ready for JSON
def get_searches(cur, client_id):
    # WHERE client_id = %s -> only this client's searches (never anyone else's)
    # ORDER BY ts DESC -> newest first; search_id DESC breaks ties if two searches have the exact same time
    cur.execute(
        """
        SELECT query, ts FROM searches
        WHERE client_id = %s
        ORDER BY ts DESC, search_id DESC
        """,
        (client_id,),
    )
    # fetchall() returns a list of rows like [("best tacos", datetime), ...]
    # turn each row into {"query": ..., "ts": "...Z"} -- the shape /api/history and /dump return
    return [{"query": query, "ts": format_ts(ts)} for query, ts in cur.fetchall()]


# main page. provide_automatic_options=False -> only GET is allowed, every other method (incl. OPTIONS) gets 405
@app.get("/", provide_automatic_options=False)
def index():
    client_id = get_client_id()
    # remember whether this is a new visitor, because we only send a cookie to new visitors
    is_new = client_id is None
    if is_new:
        # uuid4 = a completely random UUID -> practically impossible for two browsers to get the same one
        client_id = str(uuid.uuid4())

    # opens a connection, runs the code inside, then saves (commits) the changes and closes the connection
    # (if an error happens inside, nothing is saved -> the database never ends up half-updated)
    with psycopg.connect(DATABASE_URL) as conn:
        # conn.cursor() is the object you send SQL through
        track(conn.cursor(), client_id)

    # send index.html as-is; status 200 OK by default
    response = send_file(os.path.join(BASE_DIR, "index.html"), mimetype="text/html")

    # only hand out a cookie if the browser didn't already have one -- overwriting it would break the tracking
    if is_new:
        set_boogle_cookie(response, client_id)  # ** set_boogle_cookie() call
    return response


# GET request to /search whenever someone presses the “search” button
# RELOADS page after completion ... calling /api.history (in index.html)
@app.get("/search", provide_automatic_options=False)
def search():
    # request.args = the ?key=value part of the URL. .get("q", "") returns "" if q is missing (so no crash)
    # .strip() removes spaces at the start/end, so a search of only spaces becomes "" (= empty)
    query = request.args.get("q", "").strip()
    client_id = get_client_id()

    # skip empty / whitespace-only searches, and searches from browsers with no cookie (nobody to attach them to)
    # ("" counts as False in python, so `if query` means "query is not empty")
    if query and client_id is not None:
        with psycopg.connect(DATABASE_URL) as conn:
            cur = conn.cursor()
            # log the visit first so we get its request_id, then link the search to that request
            request_id = track(cur, client_id)
            cur.execute(
                "INSERT INTO searches (client_id, request_id, query) VALUES (%s, %s, %s)",
                (client_id, request_id, query),
            )
        # leaving the `with` block commits: the search is now saved

    # 303 See Other: tells the browser "now go GET /", which reloads the page
    # (happens for every search, even skipped ones -- the page always goes back to /)
    return redirect("/", code=303)


# index.html calls this every time the page loads, to fill in "Your recent searches" below the search bar
@app.get("/api/history", provide_automatic_options=False)
def history():
    client_id = get_client_id()
    if client_id is None:
        # no cookie = new client we know nothing about -> empty list
        return jsonify({"client_id": None, "searches": []})

    with psycopg.connect(DATABASE_URL) as conn:
        cur = conn.cursor()
        # loading history counts as a visit too: updates last_seen and logs the IP
        track(cur, client_id)
        searches = get_searches(cur, client_id)

    # e.g. {"client_id": "6f1e...", "searches": [{"query": "best tacos", "ts": "2026-...Z"}, ...]}
    return jsonify({"client_id": client_id, "searches": searches})


# the tracker's view: everything stored about every client (no cookie needed)
@app.get("/dump", provide_automatic_options=False)
def dump():
    clients = []  # we build one dict per client and add it to this list
    with psycopg.connect(DATABASE_URL) as conn:
        cur = conn.cursor()
        # every client we've ever seen, in the order we first saw them
        cur.execute("SELECT client_id, first_seen, last_seen FROM clients ORDER BY first_seen")
        # fetchall() grabs all the rows now, so it's safe to reuse the same cursor for more queries inside the loop
        for client_id, first_seen, last_seen in cur.fetchall():
            # postgres returns a UUID object; turn it into a plain string for the JSON and the queries below
            client_id = str(client_id)

            # FIRST 2 executes to find ip's and latest ip
            # "latest_ip":"98.150.77.102","ips":["137.110.59.71","98.150.77.102"]

            # every distinct IP this client has used, oldest first
            # host(ip) -> the IP as plain text like "137.110.222.15"
            # GROUP BY ip -> one row per different IP (removes duplicates)
            # ORDER BY MIN(ts) -> sorted by the first time each IP showed up
            cur.execute(
                """
                SELECT host(ip) FROM requests
                WHERE client_id = %s AND ip IS NOT NULL
                GROUP BY ip
                ORDER BY MIN(ts)
                """,
                (client_id,),
            )
            # each row is a 1-item tuple like ("137.110.222.15",) -> row[0] pulls out the string
            ips = [row[0] for row in cur.fetchall()]

            # the IP from their most recent request (newest first, keep only the first row)
            cur.execute(
                """
                SELECT host(ip) FROM requests
                WHERE client_id = %s AND ip IS NOT NULL
                ORDER BY ts DESC, request_id DESC
                LIMIT 1
                """,
                (client_id,),
            )
            row = cur.fetchone()  # None if this client has no requests with an IP
            latest_ip = row[0] if row else None

            # NEXT 2 executes are the stateless tracking: what we know about them WITHOUT the cookie
            # "visitor_ids":["3f9a0c2e7b1d4a65"],"linked_clients":["0b7d..."]

            # every different fingerprint this client's browser has sent us, oldest first
            # (usually just one; it changes if they switch browsers or their browser updates)
            cur.execute(
                """
                SELECT visitor_id FROM fingerprints
                WHERE client_id = %s
                ORDER BY first_seen
                """,
                (client_id,),
            )
            visitor_ids = [row[0] for row in cur.fetchall()]

            # every OTHER client (= other cookie) whose browser sent one of the same fingerprints
            # -> probably the same browser that cleared its cookies, so the tracker links them together
            # GROUP BY -> each linked client once, ORDER BY MIN(first_seen) -> oldest link first
            cur.execute(
                """
                SELECT other.client_id FROM fingerprints mine
                JOIN fingerprints other ON other.visitor_id = mine.visitor_id
                WHERE mine.client_id = %s AND other.client_id <> mine.client_id
                GROUP BY other.client_id
                ORDER BY MIN(other.first_seen)
                """,
                (client_id,),
            )
            # postgres returns UUID objects -> str() each one for the JSON
            linked_clients = [str(row[0]) for row in cur.fetchall()]

            # one entry in the "clients" array
            clients.append({
                "client_id": client_id,
                "first_seen": format_ts(first_seen),
                "last_seen": format_ts(last_seen),
                "latest_ip": latest_ip,
                "ips": ips,
                "searches": get_searches(cur, client_id),
                "visitor_ids": visitor_ids,
                "linked_clients": linked_clients,
            })

    return jsonify({"clients": clients})


# base URL of the DSPs (the ad buyers) we ask for bids. defaults to dsp.py running locally (python3 dsp.py),
# the server points it at real DSPs in its systemd file, e.g. Environment=RTB_URL=https://dsp.example.com/rtb/
RTB_URL = os.environ.get("RTB_URL", "http://localhost:9000/")
DSPS = ["steady", "niche", "shady", "glitch"]  # each lives at RTB_URL + name + "/bid"

IMP_ID = "1" # id of our one ad slot ("impression"). bids must name this impid
BID_FLOOR = 0.50 # lowest price (CPM, USD) we accept. bids below this are thrown out
TMAX_MS = 250  # DSPs get 250 milliseconds to answer; later answers are thrown out
CONFIDENCE = 0.60 # only claim a segment if the model is at least 60% sure (92%+ accurate on dev)
COMPLAINT_LIMIT = 2 # an advertiser/ad with this many complaints gets blocked

# load the trained inference model (made by training/save_model.py) ONCE when the server starts (not on every request -- that would be slow)
# it's a dict: {"vectorizer": TfidfVectorizer, "classifiers": {"gender": LogisticRegression, ...}}
MODEL = joblib.load(os.path.join(BASE_DIR, "model.joblib"))

# segments.json maps a prediction to a segment id, e.g. ("age", "18-24") -> "201"
# build a dict so lookup is one step: SEGMENT_IDS[("age", "18-24")] == "201"
with open(os.path.join(BASE_DIR, "segments.json")) as f:
    SEGMENT_IDS = {(s["attribute"], s["value"]): s["id"] for s in json.load(f)["segments"]}

# a Session reuses open connections to the DSP server, so each auction skips the slow "connect + HTTPS handshake" step (important when we only have 250 ms)
HTTP = requests.Session()
# a pool of worker threads, so we can wait on all 4 DSPs at once instead of one after another
POOL = ThreadPoolExecutor(max_workers=16)


## Run the inference model on one user's searches to infer things about them
# Returns segments like [{"id": "201"}, {"id": "902"}]
def infer_segments(searches):
    # no searches = we know nothing about them -> claim no segments
    if not searches:
        return []
    # build the text EXACTLY like user_text() in training/train.py: all queries joined with " | "
    text = " | ".join(s["query"] for s in searches)
    # transform (NOT fit_transform): reuse the vocabulary learned during training. [text] = a list of 1 document
    X = MODEL["vectorizer"].transform([text])

    segments = []
    for attr, clf in MODEL["classifiers"].items():
        # predict_proba gives one probability per class, e.g. for parental_status: [0.15, 0.85]
        # [0] = the row for our single user
        probs = clf.predict_proba(X)[0]
        best = probs.argmax() # position of the most likely class
        label = clf.classes_[best] # its name, e.g. "parent"

        # .get returns None for labels with no segment id (gender "unknown", household_income "unknown")
        seg_id = SEGMENT_IDS.get((attr, label))
        # if you aren't sure, leave the segment out
        if probs[best] >= CONFIDENCE and seg_id is not None:
            segments.append({"id": seg_id})
    return segments

## Advertiser domains with at least COMPLAINT_LIMIT (2) complaints
def get_blocked(cur):
    # JOIN: match each complaint to the auction it's about, so we know which advertiser won that auction
    # unnest: adomain is a list (e.g. {shady.example}), so turn it into one row per domain
    # GROUP BY + HAVING: count complaints per domain, keep the ones with at least COMPLAINT_LIMIT
    cur.execute(
        """
        SELECT domain
        FROM complaints c
        JOIN auctions a ON a.auction_id = c.auction_id,
             unnest(a.adomain) AS domain
        GROUP BY domain
        HAVING COUNT(*) >= %s
        """,
        (COMPLAINT_LIMIT,),
    )
    # each row is a 1-item tuple like ("shady.example",) -> row[0] pulls out the string
    return {row[0] for row in cur.fetchall()}

## Send the bid request to ONE DSP. Returns a list of its bids (empty list = no usable bids)
## Runs inside a worker thread, one per DSP. Bid filters 1-3 happen here (they're about the whole response)
def ask_dsp(name, bid_request, deadline):
    try:
        # json=... turns the dict into JSON and sets Content-Type: application/json
        # timeout -> give up instead of waiting forever on a slow DSP
        resp = HTTP.post(RTB_URL + name + "/bid", json=bid_request, timeout=TMAX_MS / 1000)
    except requests.RequestException:
        return []  # timed out, connection refused, etc. -> no bids

    # FILTER 1: arrived after tmax
    if time.monotonic() > deadline:
        return []
    # 204 = "no bid". anything else that isn't 200 (like 400 or 500) also means no usable bid
    if resp.status_code != 200:
        return []
    # FILTER 2: not valid JSON (.json() raises ValueError if the body isn't JSON)
    try:
        data = resp.json()
    except ValueError:
        return []
    # the JSON must be an object ({...}); a list or a number is malformed
    if not isinstance(data, dict):
        return []
    # FILTER 3: currency other than USD. (OpenRTB says a missing "cur" means USD, so default to "USD")
    if data.get("cur", "USD") != "USD":
        return []

    # dig out every bid: response -> seatbid list -> each seatbid's bid list (a DSP can send several bids)
    bids = []
    seatbids = data.get("seatbid")
    if not isinstance(seatbids, list):
        return []
    for seatbid in seatbids:
        if not isinstance(seatbid, dict) or not isinstance(seatbid.get("bid"), list):
            continue  # skip malformed pieces instead of crashing
        for bid in seatbid["bid"]:
            if isinstance(bid, dict):
                bid["seat"] = seatbid.get("seat", name)  # remember which DSP made this bid
                bids.append(bid)
    return bids

## True if a single bid passes every check (filters 4-6, plus "is it usable" and "is it blocked")
def is_valid_bid(bid, blocked_domains):
    # FILTER 4: names an impid we didn't send (we only sent "1")
    if bid.get("impid") != IMP_ID:
        return False
    # FILTER 5: not for a 300x250 slot
    if bid.get("w") != 300 or bid.get("h") != 250:
        return False
    # FILTER 6: price must be a real number (not text, not True/False, not NaN) and at least our floor
    price = bid.get("price")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price):
        return False
    if price < BID_FLOOR:
        return False
    # we need the ad itself (adm) to show it, and the billing URL (burl) to get paid
    if not isinstance(bid.get("adm"), str) or not bid["adm"] or not isinstance(bid.get("burl"), str):
        return False
    # complaints: drop ads and advertisers we've blocked
    adomain = bid.get("adomain")
    if isinstance(adomain, list) and any(d in blocked_domains for d in adomain):
        return False
    return True


# the ad iframe in index.html loads this. runs ONE auction for whoever's boogle_id cookie this is
@app.get("/ad", provide_automatic_options=False)
def ad():
    client_id = get_client_id() # None if no (valid) cookie
    auction_id = uuid.uuid4().hex[:16] # random 16-char id for this auction, e.g. "6c1f0e0a9d6b4f51"

    # look up what we know: this user's searches, and who is blocked because of complaints
    with psycopg.connect(DATABASE_URL) as conn:
        cur = conn.cursor()
        searches = get_searches(cur, client_id) if client_id else []
        blocked_domains = get_blocked(cur) # ** get_blocked() call

    # build the OpenRTB bid request
    bid_request = {
        "id": auction_id,
        "imp": [{
            "id": IMP_ID,
            "banner": {"format": [{"w": 300, "h": 250}]},
            "bidfloor": BID_FLOOR,
        }],
        "device": {
            "ua": request.headers.get("User-Agent", ""), # the visitor's browser
            "ip": request.remote_addr, # the visitor's IP
        },
        "user": {
            "id": client_id or "",
            "data": [{
                "id": "boogle", # the id DSPs know our data by (kept from an earlier name of the site)
                "name": "boogle-inferred",
                "segment": infer_segments(searches), # ** infer_segments() call; the inference model is used here
                "ext": {"segtax": 500}, # 500 = the taxonomy in segments.json
            }],
        },
        "tmax": TMAX_MS,
        "badv": sorted(blocked_domains),  # "blocked advertisers": DSPs promise not to bid with these
    }

    # ask all 4 DSPs at the same time. each submit() starts ask_dsp in its own thread
    deadline = time.monotonic() + TMAX_MS / 1000   # the moment tmax runs out
    futures = [POOL.submit(ask_dsp, name, bid_request, deadline) for name in DSPS] # ** ask_dsp() call

    # done = the DSPs that finished in time; the rest are ignored (filter 1 again), wait at most tmax
    done, _ = wait(futures, timeout=TMAX_MS / 1000)
    bids = []
    for future in done:
        bids.extend(future.result())  # .result() = the list that ask_dsp returned **

    # throw out bad bids
    valid = [b for b in bids if is_valid_bid(b, blocked_domains)] # ** is_valid_bid() call
    if not valid:
        # nobody (valid) bid -> 200 with an empty body, so the iframe shows nothing
        return "", 200

    # pick the winner: sort highest price first
    valid.sort(key=lambda b: b["price"], reverse=True)
    winner = valid[0]
    # second-highest bid; if there was only one bid, use the floor (max(floor, floor) = floor)
    second = valid[1]["price"] if len(valid) > 1 else BID_FLOOR
    # second-price rule: min(winner's bid, max(second-highest, floor) + 0.01)
    price = round(min(winner["price"], max(second, BID_FLOOR) + 0.01), 2)

    # remember who won, so a complaint about this auction_id can be traced to the ad/advertiser
    adomain = winner.get("adomain")
    adomain = [d for d in adomain if isinstance(d, str)] if isinstance(adomain, list) else []
    crid = winner.get("crid") if isinstance(winner.get("crid"), str) else None
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(
            """
            INSERT INTO auctions (auction_id, client_id, seat, crid, adomain, bid_price, price)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (auction_id, client_id, winner["seat"], crid, adomain, winner["price"], price),
        )

    # bill the winner exactly once: fill in the price, then GET the burl
    # e.g. ".../bill/b-1d2c?price=${AUCTION_PRICE}" -> ".../bill/b-1d2c?price=0.61"
    try:
        HTTP.get(winner["burl"].replace("${AUCTION_PRICE}", f"{price:.2f}"), timeout=2)
    except requests.RequestException:
        pass  # billing failed -> still show the ad rather than crash the page

    # send the ad's HTML; the iframe displays it
    return winner["adm"], 200


# complaints arrive here as JSON: {"auction_id": "6c1f0e0a9d6b4f51", "event": "complaint"}
@app.post("/ad/feedback", provide_automatic_options=False)
def ad_feedback():
    # silent=True -> returns None instead of raising an error if the body isn't valid JSON
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    auction_id = data.get("auction_id")

    if data.get("event") == "complaint" and isinstance(auction_id, str):
        with psycopg.connect(DATABASE_URL) as conn:
            # INSERT ... SELECT: only inserts if that auction actually exists in our auctions table
            # (an unknown auction_id inserts 0 rows instead of crashing on the foreign key)
            conn.execute(
                """
                INSERT INTO complaints (auction_id)
                SELECT auction_id FROM auctions WHERE auction_id = %s
                """,
                (auction_id,),
            )
    return jsonify({"status": "ok"})


# stateless tracking. index.html runs the 3 fingerprinters in fingerprint/ (static, canvas, audio) on every page load
# and POSTs the results to /api/fingerprint. no cookie is needed to compute a fingerprint, so even after someone
# clears their cookies we can still recognize their browser

# static features that can change while it's still the same browser, so they're left out of visitor_id
#   innerSize / outerSize -> resizing the window
#   devicePixelRatio      -> zooming in or out
#   orientation           -> rotating a phone
#   media                 -> dark mode turning on at night, etc.
#   onLine                -> wifi dropping
#   notificationPerm      -> the user allowing notifications later (same for every "perm_..." feature)
VOLATILE_FEATURES = {"innerSize", "outerSize", "devicePixelRatio", "orientation", "media", "onLine", "notificationPerm"}


## v if it's a string, otherwise None
def str_or_none(v):
    return v if isinstance(v, str) else None


## v if it's a real number, otherwise None (same check as the bid price: not text, not True/False, not NaN)
def num_or_none(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return v


## Pull the fingerprint out of the JSON the page sent. Returns a dict, or None if it's malformed
# any single value can be null: each collect() puts null when a browser doesn't support something
def parse_fingerprint(data):
    if not isinstance(data, dict):
        return None
    canvas = data.get("canvas")
    audio = data.get("audio")
    if not isinstance(canvas, dict) or not isinstance(audio, dict):
        return None
    try:
        # the static features arrive as the exact JSON text helpers.js built, so turn it back into a dict
        # (json.loads raises TypeError if it's not text at all, ValueError if it's text but not JSON)
        features = json.loads(data.get("features"))
    except (TypeError, ValueError):
        return None
    if not isinstance(features, dict):
        return None

    # canvas fonts is a list of font names; keep only the strings
    fonts = canvas.get("fonts")
    fonts = [f for f in fonts if isinstance(f, str)] if isinstance(fonts, list) else None

    return {
        "static_hash": str_or_none(data.get("static_hash")),
        "features": features,
        "canvas_text": str_or_none(canvas.get("text")),
        "fonts": fonts,
        "canvas_graphic": str_or_none(canvas.get("graphic")),
        "audio_sum": num_or_none(audio.get("audio_sum")),
        "audio_simple": num_or_none(audio.get("audio_sum_simple_farbled")),
        "audio_complex": num_or_none(audio.get("audio_sum_complex_farbled")),
    }


## Build the visitor_id: one hash of only the STABLE parts of the fingerprint, e.g. "3f9a0c2e7b1d4a65"
# the same browser gets the same visitor_id on every visit, with or without its cookie
def make_visitor_id(fp):
    stable = {
        # every static feature except the volatile ones (and the "perm_..." ones, which change when permissions do)
        "features": {
            k: v for k, v in fp["features"].items()
            if k not in VOLATILE_FEATURES and not k.startswith("perm_")
        },
        "canvas_text": fp["canvas_text"],
        "fonts": fp["fonts"],
        "canvas_graphic": fp["canvas_graphic"],
        # only the audio values built to survive farbling. plain audio_sum gets new noise every time
        # in privacy browsers like Brave, so it would give the same browser a different visitor_id each visit
        "audio_simple": fp["audio_simple"],
        "audio_complex": fp["audio_complex"],
    }
    # sort_keys=True -> the same fingerprint always becomes the exact same text -> the exact same hash
    text = json.dumps(stable, sort_keys=True)
    # sha256 of the text, keep the first 16 hex characters (same length as our auction ids)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


## Cookie respawning: this browser just got a brand-new cookie, but its fingerprint matches an OLDER client
## that searched from this same IP -> it's probably the same person after clearing their cookies
## Returns that older client_id, or None if there isn't one
def find_respawn(cur, client_id, visitor_id):
    # a client that already has searches of its own keeps its cookie (never take over a cookie that's in use)
    cur.execute("SELECT EXISTS (SELECT 1 FROM searches WHERE client_id = %s)", (client_id,))
    if cur.fetchone()[0]:
        return None

    # look for an older client with the same visitor_id
    #   older.first_seen < me.first_seen -> only ever move to an OLDER client, so 2 clients can't keep swapping back and forth
    #   first EXISTS  -> it has searches to give back (otherwise there's nothing to restore)
    #   second EXISTS -> it has used this same IP before. two identical laptops (same model, same browser version)
    #                    can have the same fingerprint, and this stops a stranger's laptop from getting your searches
    #   ORDER BY first_seen -> if there are several, pick the oldest one (the original cookie)
    cur.execute(
        """
        SELECT older.client_id FROM fingerprints f
        JOIN clients older ON older.client_id = f.client_id
        JOIN clients me ON me.client_id = %s
        WHERE f.visitor_id = %s
          AND older.first_seen < me.first_seen
          AND EXISTS (SELECT 1 FROM searches s WHERE s.client_id = older.client_id)
          AND EXISTS (SELECT 1 FROM requests r WHERE r.client_id = older.client_id AND r.ip = %s::inet)
        ORDER BY older.first_seen
        LIMIT 1
        """,
        (client_id, visitor_id, request.remote_addr),
    )
    row = cur.fetchone()  # None if nothing matched
    return str(row[0]) if row else None


# the fingerprinting scripts in the fingerprint/ folder, e.g. /fp/canvas/collect_canvas.js
# index.html imports them as JavaScript modules, which browsers only run if the type is text/javascript
@app.get("/fp/<path:filename>", provide_automatic_options=False)
def fingerprint_file(filename):
    return send_from_directory(os.path.join(BASE_DIR, "fingerprint"), filename, mimetype="text/javascript")


# the fingerprint script in index.html POSTs here on every page load
# body: {"static_hash": "...", "features": "{...}", "canvas": {"text": ...}, "audio": {"audio_sum": ...}}
@app.post("/api/fingerprint", provide_automatic_options=False)
def save_fingerprint():
    client_id = get_client_id()
    # silent=True -> None instead of an error if the body isn't valid JSON
    fp = parse_fingerprint(request.get_json(silent=True))
    if fp is None:
        return jsonify({"error": "malformed fingerprint"}), 400
    visitor_id = make_visitor_id(fp)

    # no cookie (the browser blocks cookies) -> nobody to attach it to, same as /search
    if client_id is None:
        return jsonify({"client_id": None, "visitor_id": visitor_id, "respawned": False})

    with psycopg.connect(DATABASE_URL) as conn:
        cur = conn.cursor()
        # sending a fingerprint counts as a visit too: updates last_seen and logs the IP
        track(cur, client_id)
        # first time this client sends this fingerprint -> new row. seen it before -> just bump last_seen
        # (same idea as the clients insert in track())
        cur.execute(
            """
            INSERT INTO fingerprints (client_id, visitor_id, static_hash, features, canvas_text, fonts,
                                      canvas_graphic, audio_sum, audio_simple, audio_complex)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (client_id, visitor_id) DO UPDATE SET last_seen = now()
            """,
            (
                client_id, visitor_id, fp["static_hash"], Jsonb(fp["features"]), fp["canvas_text"],
                fp["fonts"], fp["canvas_graphic"], fp["audio_sum"], fp["audio_simple"], fp["audio_complex"],
            ),
        )
        old_id = find_respawn(cur, client_id, visitor_id)  # ** find_respawn() call

    # e.g. {"client_id": "6f1e...", "visitor_id": "3f9a0c2e7b1d4a65", "respawned": false}
    response = jsonify({
        "client_id": old_id or client_id,
        "visitor_id": visitor_id,
        "respawned": old_id is not None,
    })
    # respawn: overwrite the brand-new cookie with the old one, so their old searches come back
    if old_id is not None:
        set_boogle_cookie(response, old_id)  # ** set_boogle_cookie() call
    return response


# only runs with `python3 app.py` (local testing on the mac). on AWS, gunicorn imports `app` and skips this
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)