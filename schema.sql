CREATE TABLE IF NOT EXISTS cards (
  code TEXT PRIMARY KEY,
  sku TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT 'manual',
  status TEXT NOT NULL DEFAULT 'unused',
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  used_at INTEGER
);
CREATE TABLE IF NOT EXISTS orders (
  id TEXT PRIMARY KEY,
  code TEXT NOT NULL UNIQUE,
  sku TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  token_hash TEXT NOT NULL,
  photo BLOB,
  photo_type TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  claimed_at INTEGER,
  worker_id TEXT,
  fail_reason TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
  order_id TEXT NOT NULL,
  idx INTEGER NOT NULL,
  name TEXT NOT NULL,
  mime TEXT NOT NULL,
  size INTEGER NOT NULL,
  data BLOB NOT NULL,
  PRIMARY KEY (order_id, idx)
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, created_at);
CREATE INDEX IF NOT EXISTS idx_cards_channel ON cards(channel, sku, status);
CREATE TABLE IF NOT EXISTS batch_codes (
  code TEXT PRIMARY KEY,
  sku TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT 'xhs-fixed',
  uses_left INTEGER NOT NULL,
  uses_total INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);
