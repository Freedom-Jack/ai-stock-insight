CREATE TABLE subscriptions (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, destination TEXT NOT NULL,
    expires TEXT NOT NULL, verified_at TEXT NOT NULL
);
CREATE TABLE outbox (
    id TEXT PRIMARY KEY, name TEXT NOT NULL CHECK(name IN ('alert.qualified','research.requested')),
    payload TEXT NOT NULL, created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
CREATE TABLE deliveries (
    event_id TEXT NOT NULL REFERENCES outbox(id),
    subscription_id TEXT NOT NULL REFERENCES subscriptions(id),
    state TEXT NOT NULL CHECK(state IN ('pending','sending','accepted','failed','retired')),
    attempts INTEGER NOT NULL DEFAULT 0, next_at TEXT NOT NULL, accepted_at TEXT,
    PRIMARY KEY(event_id,subscription_id)
);
CREATE INDEX deliveries_due ON deliveries(state,next_at);
CREATE TABLE delivery_receipts (
    event_id TEXT NOT NULL REFERENCES outbox(id), surface TEXT NOT NULL,
    outcome TEXT NOT NULL, reference TEXT NOT NULL, observed_at TEXT NOT NULL,
    PRIMARY KEY(event_id,surface)
);
