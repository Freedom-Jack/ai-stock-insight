CREATE TABLE instruments (
    id TEXT PRIMARY KEY,
    identity_key TEXT NOT NULL UNIQUE,
    conid TEXT UNIQUE,
    ticker TEXT,
    listing_exchange TEXT,
    routing_exchange TEXT,
    security_type TEXT,
    currency TEXT,
    cik TEXT,
    issuer_name TEXT,
    resolution_status TEXT NOT NULL,
    identity_source TEXT
);
CREATE INDEX instruments_ticker ON instruments(ticker, listing_exchange);
CREATE TABLE listing_directory (
    source TEXT NOT NULL,
    ticker TEXT NOT NULL,
    venue TEXT NOT NULL,
    name TEXT NOT NULL,
    security_type TEXT,
    cik TEXT,
    received_at TEXT NOT NULL,
    PRIMARY KEY(source, ticker, venue, name)
);
CREATE TABLE watchlists (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    active_snapshot_id TEXT REFERENCES watchlist_snapshots(id),
    last_snapshot_id TEXT REFERENCES watchlist_snapshots(id)
);
CREATE TABLE watchlist_snapshots (
    id TEXT PRIMARY KEY,
    watchlist_id TEXT NOT NULL REFERENCES watchlists(id),
    base_snapshot_id TEXT REFERENCES watchlist_snapshots(id),
    received_at TEXT NOT NULL,
    accepted_at TEXT,
    complete INTEGER NOT NULL CHECK(complete IN (0,1)),
    state TEXT NOT NULL CHECK(state IN ('active','candidate','rejected','superseded')),
    reason TEXT NOT NULL,
    content_hash TEXT,
    bindings_hash TEXT,
    projected TEXT NOT NULL
);
CREATE TABLE watchlist_members (
    snapshot_id TEXT NOT NULL REFERENCES watchlist_snapshots(id),
    position INTEGER NOT NULL CHECK(position >= 1),
    instrument_id TEXT NOT NULL REFERENCES instruments(id),
    identity_at_acceptance TEXT NOT NULL,
    PRIMARY KEY(snapshot_id, position),
    UNIQUE(snapshot_id, instrument_id)
);
