PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY,
    username       TEXT,
    first_name     TEXT,
    tz             TEXT NOT NULL DEFAULT 'Europe/Moscow',
    lang           TEXT NOT NULL DEFAULT 'ru',
    windows_json   TEXT NOT NULL DEFAULT '[86400,3600,900,300]',
    new_lot_alerts INTEGER NOT NULL DEFAULT 0,
    muted_until    INTEGER,
    created_at     INTEGER NOT NULL,
    last_seen_at   INTEGER
);

CREATE TABLE IF NOT EXISTS cards (
    id           INTEGER PRIMARY KEY,
    oracle_id    TEXT UNIQUE,
    scryfall_id  TEXT,
    name_en      TEXT NOT NULL,
    name_ru      TEXT,
    name_norm    TEXT NOT NULL UNIQUE,
    set_code     TEXT,
    collector_no TEXT,
    image_url    TEXT,
    scryfall_ts  INTEGER,
    source       TEXT NOT NULL DEFAULT 'scryfall'
);

CREATE TABLE IF NOT EXISTS card_names (
    name      TEXT NOT NULL,
    name_norm TEXT NOT NULL,
    lang      TEXT NOT NULL DEFAULT 'en',
    PRIMARY KEY (name, lang)
);

CREATE INDEX IF NOT EXISTS card_names_norm_idx ON card_names(name_norm);

CREATE TABLE IF NOT EXISTS sets (
    code      TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    name_norm TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlist (
    id              INTEGER PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    card_id         INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    note            TEXT,
    created_at      INTEGER NOT NULL,
    UNIQUE (user_id, card_id)
);

CREATE TABLE IF NOT EXISTS collection_cards (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    set_code   TEXT NOT NULL,
    number     TEXT NOT NULL,
    count      INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(user_id, set_code, number)
);

CREATE INDEX IF NOT EXISTS collection_cards_user ON collection_cards(user_id);

CREATE TABLE IF NOT EXISTS prints_cache (
    set_code    TEXT NOT NULL,
    number      TEXT NOT NULL,
    name_en     TEXT,
    name_ru     TEXT,
    scryfall_id TEXT,
    image_url   TEXT,
    resolved_at INTEGER NOT NULL,
    PRIMARY KEY(set_code, number)
);

CREATE TABLE IF NOT EXISTS sale_cards (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    set_code   TEXT NOT NULL,
    number     TEXT NOT NULL,
    name_norm  TEXT NOT NULL DEFAULT '',
    name_en    TEXT,
    name_ru    TEXT,
    count      INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(user_id, set_code, number)
);

CREATE INDEX IF NOT EXISTS sale_cards_user ON sale_cards(user_id);
CREATE INDEX IF NOT EXISTS sale_cards_name ON sale_cards(name_norm);

CREATE TABLE IF NOT EXISTS trade_users (
    user_id    INTEGER PRIMARY KEY,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS trade_ignores (
    user_id    INTEGER NOT NULL,
    seller_id  INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, seller_id)
);

CREATE TABLE IF NOT EXISTS trade_match_pushes (
    user_id    INTEGER NOT NULL,
    seller_id  INTEGER NOT NULL,
    signature  TEXT NOT NULL,
    pushed_at  INTEGER NOT NULL,
    PRIMARY KEY(user_id, seller_id)
);

CREATE TABLE IF NOT EXISTS trade_contacts (
    user_id    INTEGER NOT NULL,
    other_id   INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, other_id)
);

CREATE TABLE IF NOT EXISTS trade_relays (
    from_id    INTEGER PRIMARY KEY,
    to_id      INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
