-- Googly table schemas

CREATE TABLE IF NOT EXISTS clients (
    client_id   UUID PRIMARY KEY,
    first_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS requests (
    request_id  BIGSERIAL PRIMARY KEY, -- creates a a counter: the first row gets 1, the next gets 2, then 3
    client_id   UUID REFERENCES clients(client_id), -- foreign key
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    ip          INET,
    referer     TEXT,
    path        TEXT
);

CREATE TABLE IF NOT EXISTS searches (
    search_id   BIGSERIAL PRIMARY KEY, -- creates a a counter: the first row gets 1, the next gets 2, then 3
    client_id   UUID REFERENCES clients(client_id), -- foreign key
    request_id  BIGINT REFERENCES requests(request_id), -- foreign key
    query       TEXT NOT NULL,
    ts          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Create indices for faster reverse order lookups 
CREATE INDEX IF NOT EXISTS searches_by_client ON searches (client_id, ts DESC, search_id DESC);
CREATE INDEX IF NOT EXISTS requests_by_client ON requests (client_id, ts DESC, request_id DESC);


-- ads

-- one row per auction that had a winner (so a complaint can be traced back to the ad that caused it)
CREATE TABLE IF NOT EXISTS auctions (
    auction_id  TEXT PRIMARY KEY, -- the "id" we sent to the DSPs, e.g. '6c1f0e0a9d6b4f51'
    client_id   UUID, -- who saw the ad (NULL if they had no cookie)
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    seat        TEXT, -- which DSP won, e.g. 'steady'
    crid        TEXT, -- the winning ad's creative id (= the specific ad)
    adomain     TEXT[], -- the winning advertiser's domain(s) (TEXT[] = a list of text)
    bid_price   NUMERIC, -- what the winner bid (CPM)
    price       NUMERIC -- what we actually charged them (second price, CPM)
);

-- one row per complaint received on POST /ad/feedback
CREATE TABLE IF NOT EXISTS complaints (
    complaint_id BIGSERIAL PRIMARY KEY,
    auction_id   TEXT REFERENCES auctions(auction_id),
    ts           TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- stateless tracking (browser fingerprints)

-- one row per (client, fingerprint) pair. the same browser sends the same fingerprint on every page load,
-- so a repeat just bumps last_seen instead of adding a new row
CREATE TABLE IF NOT EXISTS fingerprints (
    fingerprint_id BIGSERIAL PRIMARY KEY,
    client_id      UUID REFERENCES clients(client_id), -- foreign key
    visitor_id     TEXT NOT NULL, -- hash of only the stable parts below = the "cookie-less id" we match browsers on
    static_hash    TEXT, -- what collect_static() returned (hash of every static feature)
    features       JSONB, -- every static feature by name, e.g. {"timezone": "America/Los_Angeles", ...}
    canvas_text    TEXT, -- canvas: hash of drawn text
    fonts          TEXT[], -- canvas: fonts detected as installed
    canvas_graphic TEXT, -- canvas: hash of drawn shapes (no text)
    audio_sum      DOUBLE PRECISION, -- audio: sum of the compressed sound wave
    audio_simple   DOUBLE PRECISION, -- audio: averaged so it survives simple farbling (fresh noise on every sample)
    audio_complex  DOUBLE PRECISION, -- audio: a ratio that survives complex farbling (seeded noise + a random multiplier)
    first_seen     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (client_id, visitor_id) -- lets ON CONFLICT find the existing row
);

-- Create index for finding every client with the same fingerprint
CREATE INDEX IF NOT EXISTS fingerprints_by_visitor ON fingerprints (visitor_id);