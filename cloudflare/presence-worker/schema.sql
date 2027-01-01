CREATE TABLE IF NOT EXISTS presence (
    id TEXT PRIMARY KEY,
    last_seen INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_presence_last_seen ON presence(last_seen);

CREATE TABLE IF NOT EXISTS stars (
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (kind, item_id, client_id)
);
CREATE INDEX IF NOT EXISTS idx_stars_kind_item ON stars(kind, item_id);
CREATE INDEX IF NOT EXISTS idx_stars_client ON stars(client_id);
