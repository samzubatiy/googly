"""Local ad buyers (DSPs) for Googly's ad auctions, so ads work without any outside servers.

    pip install flask
    python dsp.py           # http://localhost:9000 (or: python dsp.py 9001)

Googly's RTB_URL defaults to http://localhost:9000/, so start this first. Googly asks 4 DSPs for a bid
on every ad, and each one here acts differently, so every part of the auction gets used:

    steady   bids a fair price on every request with an everyday ad. ignores who the user is
    niche    only bids when it has an advertiser for one of the user's inferred segments
             (parent, student, retired, tech, ...), and pays more than anyone else when it does.
             its ads say which segment they were targeted at
    shady    sometimes bids with a scammy ad, and ignores badv (the blocked advertisers list),
             so Googly's own complaint filter is what keeps it out
    glitch   usually sends a broken response (too late, bad JSON, wrong currency, wrong size, ...),
             so each of Googly's bid filters gets tested

Routes:
    POST /<dsp>/bid          one bid request -> a bid (200) or no bid (204)
    GET  /bill/<bid>?price=  the winner's billing notice -> 204

Every brand here is made up, and every domain ends in .example (a domain reserved for examples).
"""

import html  # html.escape: makes text safe to put inside the ad's HTML
import json
import os
import random  # prices (and glitches) change a little on every request, like real buyers
import sys
import time  # time.sleep: glitch sometimes answers too late
import uuid

from flask import Flask, request

app = Flask(__name__)
app.json.sort_keys = False  # keep keys in OpenRTB's order

# absolute path of the folder this file is in, so segments.json is found no matter where it starts
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

BILLED = {}  # bid id -> times billed (a winner should be billed exactly once)

# segment id -> readable label, e.g. "901" -> "parental status: parent"
# (the same segments.json Googly uses to turn its predictions into segment ids)
with open(os.path.join(BASE_DIR, "segments.json")) as f:
    SEGMENT_LABELS = {
        s["id"]: s["attribute"].replace("_", " ") + ": " + s["value"].replace("_", " ")
        for s in json.load(f)["segments"]
    }

# steady's everyday ads, one picked at random per bid
STEADY_ADS = [
    {"brand": "Bean & Bloom", "domain": "beanandbloom.example", "color": "#6f4e37",
     "headline": "Coffee, delivered fresh", "offer": "First bag free with any subscription"},
    {"brand": "PedalCity", "domain": "pedalcity.example", "color": "#2b6cb0",
     "headline": "Ride across town for $1", "offer": "Bike share with 400 stations"},
    {"brand": "GreenCrate", "domain": "greencrate.example", "color": "#2f855a",
     "headline": "Dinner in 20 minutes", "offer": "Fresh meal kits, 3 meals for $30"},
]

# niche's advertisers. each one targets ONE segment id, and pays more than steady when it gets that user
# the more specific the segment (e.g. "student" vs "age 18-24"), the more the advertiser pays
NICHE_CAMPAIGNS = {
    "901": {"brand": "LittleSteps", "domain": "littlesteps.example", "price": 3.40, "color": "#c05621",
            "headline": "Everything for growing families", "offer": "Diapers, strollers and car seats, 20% off"},
    "605": {"brand": "StudyStack", "domain": "studystack.example", "price": 3.20, "color": "#2c7a7b",
            "headline": "Student laptop deals", "offer": "$150 off with your school email"},
    "606": {"brand": "SilverSails", "domain": "silversails.example", "price": 3.30, "color": "#2a4365",
            "headline": "Cruises for the next chapter", "offer": "7 nights in the Caribbean from $899"},
    "501": {"brand": "DevCloud", "domain": "devcloud.example", "price": 3.10, "color": "#1a202c",
            "headline": "Deploy in one command", "offer": "Free tier for developers, no card needed"},
    "502": {"brand": "ShiftWear", "domain": "shiftwear.example", "price": 3.00, "color": "#276749",
            "headline": "Scrubs that survive a 12-hour shift", "offer": "Buy 2 sets, get 1 free"},
    "802": {"brand": "NestFinder", "domain": "nestfinder.example", "price": 2.90, "color": "#6b46c1",
            "headline": "Find your next apartment", "offer": "10,000 rentals, no broker fees"},
    "801": {"brand": "HomeCraft", "domain": "homecraft.example", "price": 2.90, "color": "#975a16",
            "headline": "Remodel your kitchen", "offer": "Free in-home design consult"},
    "401": {"brand": "Meridian", "domain": "meridianwatches.example", "price": 3.50, "color": "#1a1a1a",
            "headline": "Timeless, handmade watches", "offer": "Complimentary engraving this month"},
    "201": {"brand": "LoudNight", "domain": "loudnight.example", "price": 2.40, "color": "#b83280",
            "headline": "Concerts this weekend", "offer": "Student tickets from $15"},
    "206": {"brand": "EasyStride", "domain": "easystride.example", "price": 2.40, "color": "#2b6cb0",
            "headline": "Walking shoes made for comfort", "offer": "Free returns, always"},
}

# shady's one ad. it bids high, but only some of the time
SHADY_AD = {"brand": "PrizeZone", "domain": "prizezone.example", "color": "#e53e3e",
            "headline": "CONGRATULATIONS!!! You won a FREE phone", "offer": "Claim in the next 60 seconds"}

# glitch's ad, for the times its bid isn't broken
GLITCH_AD = {"brand": "Glitchy Gadgets", "domain": "glitchygadgets.example", "color": "#4a5568",
             "headline": "Gadgets that (mostly) work", "offer": "Refurbished, 40% off"}

# every way glitch can break. "ok" means it sends a real (cheap) bid that time
GLITCHES = ["late", "bad_json", "wrong_currency", "wrong_impid", "wrong_size", "price_as_text",
            "price_nan", "below_floor", "no_ad", "server_error", "ok"]


## Pull the segment ids out of a bid request: user.data[].segment[].id. Returns e.g. ["901", "902"]
# skips anything malformed instead of crashing (the request comes from outside)
def get_segments(bid_request):
    user = bid_request.get("user")
    data = user.get("data") if isinstance(user, dict) else None
    segments = []
    for d in data if isinstance(data, list) else []:
        if not isinstance(d, dict) or not isinstance(d.get("segment"), list):
            continue
        for s in d["segment"]:
            if isinstance(s, dict) and isinstance(s.get("id"), str):
                segments.append(s["id"])
    return segments


## The ad itself: a 300x250 box of plain HTML (no scripts -- Googly's sandboxed iframe wouldn't run them anyway)
# why = the segment this ad was targeted at, shown at the bottom so you can see the targeting (None = not targeted)
def make_ad(dsp, bid_id, crid, ad, why=None):
    why_html = ""
    if why:
        why_html = ('<div style="margin-top:auto;padding-top:10px;border-top:1px solid rgba(255,255,255,.3);'
                    'font-size:11px;opacity:.85">Shown to you because Googly inferred: ' + html.escape(why) + '</div>')
    # the ad is served as its own page inside Googly's 300x250 iframe, so drop the page's default 8px margin (or it gets cut off)
    return ('<style>html,body{margin:0;overflow:hidden}</style>'
            '<div data-googly-ad data-dsp="' + dsp + '" data-crid="' + crid + '" data-bid="' + bid_id + '" style="'
            'box-sizing:border-box;width:300px;height:250px;padding:20px;display:flex;flex-direction:column;'
            'color:#fff;background:' + ad["color"] + ';font-family:system-ui,sans-serif">'
            '<div style="font-size:12px;letter-spacing:.08em;text-transform:uppercase;opacity:.8">' + html.escape(ad["brand"]) + '</div>'
            '<div style="font-size:22px;font-weight:700;line-height:1.2;margin-top:8px">' + html.escape(ad["headline"]) + '</div>'
            '<div style="font-size:14px;margin-top:8px;opacity:.9">' + html.escape(ad["offer"]) + '</div>'
            + why_html + '</div>')


## Build an OpenRTB bid response with one bid for imp[0], in the format Googly expects
def bid_response(bid_request, imp, dsp, price, ad, why=None):
    bid_id = "b-%s" % uuid.uuid4().hex[:16]
    BILLED[bid_id] = 0
    # the creative id is the same every time for the same ad, e.g. "cr-littlesteps"
    crid = "cr-" + ad["brand"].lower().replace(" ", "").replace("&", "and")
    return {"id": str(bid_request.get("id") or ""), "cur": "USD", "seatbid": [{
        "seat": dsp,
        "bid": [{
            "id": bid_id,
            "impid": imp["id"],
            "price": round(price, 2),
            "adm": make_ad(dsp, bid_id, crid, ad, why),
            "adomain": [ad["domain"]],
            "crid": crid,
            "attr": [],
            "w": 300,
            "h": 250,
            "mtype": 1,
            # Googly fills in ${AUCTION_PRICE} with what it charged, then GETs this url once
            "burl": "%sbill/%s?price=${AUCTION_PRICE}" % (request.host_url, bid_id),
        }],
    }]}


## steady: a fair price for an everyday ad, for every user
# each buyer returns (response or None for "no bid", a note for the log)
def steady(bid_request, imp, floor, segments, badv):
    ad = random.choice(STEADY_ADS)
    if ad["domain"] in badv:
        return None, "its advertiser is blocked (badv)"
    price = random.uniform(0.90, 1.40)
    if price < floor:
        return None, "the floor is above its price"
    return bid_response(bid_request, imp, "steady", price, ad), "%s at %.2f" % (ad["brand"], price)


## niche: only bids when it has an advertiser for one of the user's segments, and picks the one that pays most
def niche(bid_request, imp, floor, segments, badv):
    # every campaign that targets one of this user's segments (and isn't blocked)
    matches = [s for s in segments if s in NICHE_CAMPAIGNS and NICHE_CAMPAIGNS[s]["domain"] not in badv]
    if not matches:
        return None, "no advertiser for segments " + str(segments)
    # the best-paying campaign wins inside niche too
    seg = max(matches, key=lambda s: NICHE_CAMPAIGNS[s]["price"])
    ad = NICHE_CAMPAIGNS[seg]
    price = ad["price"] + random.uniform(-0.20, 0.20)
    if price < floor:
        return None, "the floor is above its price"
    why = SEGMENT_LABELS.get(seg, seg)
    return bid_response(bid_request, imp, "niche", price, ad, why), "%s at %.2f (targeting %s)" % (ad["brand"], price, why)


## shady: bids high about half the time, and never checks badv (so Googly has to block it itself)
def shady(bid_request, imp, floor, segments, badv):
    if random.random() < 0.5:
        return None, "sitting this one out"
    price = random.uniform(1.60, 2.60)
    note = " (it's in badv, but shady ignores that)" if SHADY_AD["domain"] in badv else ""
    return bid_response(bid_request, imp, "shady", price, SHADY_AD), "%s at %.2f%s" % (SHADY_AD["brand"], price, note)


## glitch: picks one way to break each time. every glitch should be caught by one of Googly's filters
def glitch(bid_request, imp, floor, segments, badv):
    kind = random.choice(GLITCHES)
    body = bid_response(bid_request, imp, "glitch", random.uniform(0.60, 0.90), GLITCH_AD)
    one_bid = body["seatbid"][0]["bid"][0]  # the bid inside the response, so we can break it

    if kind == "late":
        # answers after Googly's 250 ms tmax, with a price that would win if it counted
        time.sleep(0.4)
        one_bid["price"] = 9.99
    elif kind == "bad_json":
        return ("{this is not json", 200, {"Content-Type": "application/json"}), kind
    elif kind == "wrong_currency":
        body["cur"] = "EUR"
    elif kind == "wrong_impid":
        one_bid["impid"] = "999"
    elif kind == "wrong_size":
        one_bid["w"], one_bid["h"] = 728, 90
    elif kind == "price_as_text":
        one_bid["price"] = "1.50"
    elif kind == "price_nan":
        one_bid["price"] = float("nan")  # sent as NaN, which python's json can read but isn't a real price
    elif kind == "below_floor":
        one_bid["price"] = round(floor / 2, 2)
    elif kind == "no_ad":
        del one_bid["adm"]
    elif kind == "server_error":
        return ("", 500), kind
    return body, kind


@app.post("/<dsp>/bid", strict_slashes=False)
def bid(dsp):
    """One bid request: a bid, 204 (no bid), or 400 if we cannot bid at all."""
    try:
        bid_request = json.loads(request.get_data())
        imp = bid_request["imp"][0]
        if not (isinstance(imp["id"], str) and imp["id"].strip()):
            raise ValueError
    except Exception:
        why = "Not a validly formatted bid request: we need a JSON object whose imp[0].id is a non-empty string."
        print("[%s] refused: %s" % (dsp, why))
        return {"error": [why]}, 400

    floor = imp.get("bidfloor", 0)
    if isinstance(floor, bool) or not isinstance(floor, (int, float)):
        floor = 0
    badv = bid_request.get("badv") if isinstance(bid_request.get("badv"), list) else []
    segments = get_segments(bid_request)

    # any other name acts like steady
    buyer = {"steady": steady, "niche": niche, "shady": shady, "glitch": glitch}.get(dsp, steady)
    response, note = buyer(bid_request, imp, floor, segments, badv)
    if response is None:
        print("[%s] -> no bid: %s" % (dsp, note))
        return "", 204
    print("[%s] -> %s" % (dsp, note))
    return response


@app.get("/bill/<path:bid_id>")
def bill(bid_id):
    """One billing notice: always 204, with a warning printed if it looks wrong."""
    price = request.args.get("price", "")
    note = ""
    if bid_id not in BILLED:
        note = "  WARNING: no DSP here made that bid"
    elif BILLED[bid_id]:
        note = "  WARNING: already billed; bill a winner exactly once"
    if "AUCTION_PRICE" in price:
        note += "  WARNING: replace ${AUCTION_PRICE} with the price you charged"
    if bid_id in BILLED:
        BILLED[bid_id] += 1
    print("[bill] %s charged %s%s" % (bid_id, price or "(no price)", note))
    return "", 204


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9000
    sys.stdout.reconfigure(line_buffering=True)     # print each line as it happens
    print("Googly DSPs at http://localhost:%d -- POST /<steady|niche|shady|glitch>/bid" % port)
    app.run("localhost", port)
