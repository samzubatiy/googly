# Googly

A small search engine that tracks its visitors the way real ad-tech does.
Googly tracks users with cookies, infers demographics from their searches with a trained ML model, sells its ad slot in a
real-time OpenRTB auction, and recognizes returning browsers by fingerprint even after they clear their cookies.

Stack: Python, Flask, PostgreSQL (psycopg 3), scikit-learn, JavaScript (Canvas and Web Audio APIs), gunicorn + systemd on AWS EC2.

> Educational project. Every visitor can see their own fingerprint on the page.

Live site: http://35.155.77.223:8000/

## What it does

**1. Stateful tracking (cookies + Postgres)**
- Every new browser gets a random `boogle_id` cookie (UUIDv4, persistent, `HttpOnly`, `SameSite=Lax`), and it's never overwritten.
- Every request is logged with its IP, referer and path, and every search is linked to the request it came from.
- `/dump` is the tracker's view of each client: first/last seen, every IP used, and full search history.

**2. Inference (scikit-learn)**
- A TF-IDF (unigrams + bigrams) + class-balanced logistic regression model, one classifier per attribute, predicts 9
  attributes from a user's search history: gender, age, education, income, industry, employment, employer size,
  home ownership and parental status.
- Training code is in `training/`. The trained model is `model.joblib`.
- Trained on a labeled dataset of 12,000 simulated users (870K+ searches, each tagged with all 9 attributes). The users are synthetic, so no real person's data was used. The dataset isn't redistributed here, so training/ has the code but not the data.
- Predictions only become ad segments when the model is at least 60% confident.

**3. Real-time bidding (OpenRTB)**
- `/ad` runs a second-price auction across 4 DSPs in parallel, with a 250 ms `tmax`.
- The bid request carries the user's inferred audience segments.
- Bids are filtered for: late arrival, malformed JSON, wrong currency, wrong impression id, wrong size, below-floor or
  non-numeric price, and blocked advertisers.
- The winner is billed exactly once through its `burl`.
- `POST /ad/feedback` records complaints, and an advertiser with 2 complaints is blocked through `badv`.
- `dsp.py` runs four local ad buyers, so the whole auction works with no outside servers:
  - **steady:** bids a fair price on every request with an everyday ad.
  - **niche:** bids only when it has an advertiser for one of the user's inferred segments (parent, student,
    retired, tech, healthcare, renter, ...), and outbids everyone when it does. Its ads say which inference they
    targeted, e.g. *"Shown to you because Googly inferred: employment status: student"*.
  - **shady:** sometimes bids with a scam ad and ignores `badv`, so Googly's own complaint filter has to block it.
  - **glitch:** usually sends a broken bid (late, bad JSON, wrong currency, wrong size, text or NaN price, no ad,
    server error), so every bid filter gets exercised.

**4. Stateless tracking (browser fingerprinting)**
- Every page load runs three fingerprinters in the browser:
  - **Static:** about 40 `navigator`, `screen`, `Intl`, media-query and engine features.
  - **Canvas:**
    - a text rendering hash
    - font detection by measuring text against fallback fonts
    - a text-free graphics hash (gradients, blend modes, shadows, anti-aliasing, image scaling)
  - **Audio:** an `OfflineAudioContext` oscillator + compressor sum, plus versions that defeat audio "farbling" (the
    random noise privacy browsers like Brave add):
    - averaging many renders cancels zero-mean noise
    - a compressed/plain ratio cancels a per-run multiplier
- The server hashes only the stable parts into a `visitor_id`. Window size, zoom, dark mode and permissions are left
  out, so resizing the window doesn't change who you are.
- **Cookie respawning:** if a browser shows up with a brand-new cookie but its fingerprint (and IP) match an older client,
  the server gives back the old cookie and the old search history comes back.
  - Respawning never takes over a cookie that has its own searches.
  - It only moves to older clients, so it can't loop.
  - It requires the same IP, so two identical laptops elsewhere don't get each other's history.
- `/dump` shows each client's `visitor_ids` and `linked_clients`: other cookies that are probably the same browser.

## Routes

| Route | What it does |
| --- | --- |
| `GET /` | the search page; sets the cookie for new visitors |
| `GET /search?q=` | saves the search, 303 back to `/` |
| `GET /api/history` | this browser's searches, newest first |
| `GET /dump` | everything known about every client |
| `GET /ad` | runs one ad auction, returns the winning ad's HTML |
| `POST /ad/feedback` | records a complaint about an ad |
| `GET /fp/<file>` | the fingerprinting scripts |
| `POST /api/fingerprint` | saves a fingerprint; respawns the cookie if it matches an earlier visit |

## Files

```
app.py               Flask server (all routes, auction, fingerprint matching)
index.html           the page (search, ad slot, history, fingerprint)
schema.sql           Postgres tables: clients, requests, searches, auctions, complaints, fingerprints
segments.json        audience taxonomy (attribute/value -> segment id)
model.joblib         trained inference model
dsp.py               4 local ad buyers (steady, niche, shady, glitch), so auctions run with no outside servers
fingerprint/         static/, canvas/, audio/ fingerprinting modules
training/            train.py (model selection on dev) and save_model.py (writes model.joblib)
```
