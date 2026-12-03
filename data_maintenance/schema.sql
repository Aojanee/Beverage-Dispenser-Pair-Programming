PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS inventory (
    ingredient_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    unit TEXT NOT NULL,
    stock_qty INTEGER NOT NULL CHECK (stock_qty >= 0),
    reserved_qty INTEGER NOT NULL DEFAULT 0 CHECK (reserved_qty >= 0),
    safety_stock INTEGER NOT NULL DEFAULT 0 CHECK (safety_stock >= 0),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    CHECK (reserved_qty <= stock_qty)
);

CREATE TABLE IF NOT EXISTS reservations (
    order_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('RESERVED', 'RELEASED', 'SETTLED')),
    snapshot_hash TEXT NOT NULL,
    stock_deducted INTEGER NOT NULL DEFAULT 0 CHECK (stock_deducted IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reservation_items (
    reservation_item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    ingredient_id TEXT NOT NULL,
    servings INTEGER NOT NULL CHECK (servings > 0),
    amount_per_serving INTEGER NOT NULL CHECK (amount_per_serving > 0),
    unit TEXT NOT NULL,
    base_amount INTEGER NOT NULL CHECK (base_amount > 0),
    consumed_amount INTEGER NOT NULL DEFAULT 0 CHECK (consumed_amount >= 0),
    ingredient_version INTEGER NOT NULL CHECK (ingredient_version > 0),
    recipe_version INTEGER CHECK (recipe_version IS NULL OR recipe_version > 0),
    UNIQUE (order_id, ingredient_id),
    FOREIGN KEY (order_id) REFERENCES reservations(order_id) ON DELETE CASCADE,
    FOREIGN KEY (ingredient_id) REFERENCES inventory(ingredient_id),
    CHECK (consumed_amount <= base_amount)
);

CREATE TABLE IF NOT EXISTS reservation_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (order_id) REFERENCES reservations(order_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS inventory_ledger (
    ledger_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ingredient_id TEXT NOT NULL,
    change_type TEXT NOT NULL CHECK (
        change_type IN ('SALE', 'RESTOCK', 'ADJUST', 'REVERSAL')
    ),
    delta_qty INTEGER NOT NULL CHECK (delta_qty != 0),
    before_qty INTEGER NOT NULL CHECK (before_qty >= 0),
    after_qty INTEGER NOT NULL CHECK (after_qty >= 0),
    order_id TEXT,
    request_id TEXT,
    operator TEXT,
    reason TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (ingredient_id) REFERENCES inventory(ingredient_id),
    CHECK (after_qty = before_qty + delta_qty)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_inventory_ledger_request_id
    ON inventory_ledger(request_id)
    WHERE request_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_inventory_ledger_ingredient_time
    ON inventory_ledger(ingredient_id, created_at);

CREATE TABLE IF NOT EXISTS sale_facts (
    order_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    drink_id TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    sold_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_sale_facts_user_time
    ON sale_facts(user_id, sold_at);

