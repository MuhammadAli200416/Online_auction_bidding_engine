-- =====================================================================
-- 02_tables.sql : all tables and their constraints
-- =====================================================================
-- CONCEPT: CONSTRAINTS are the last line of defense. Even if a buggy
-- procedure (or the naive place_bid) tries to store bad data, the
-- database refuses it. CHECK = a rule on one row; FOREIGN KEY = the
-- referenced row must exist; UNIQUE / PRIMARY KEY = no duplicates.
--
-- CONCEPT: "GENERATED ALWAYS AS IDENTITY" is the SQL-standard
-- auto-increment column (the modern replacement for SERIAL).
--
-- Money is numeric(12,2): exact decimal, never float.
-- =====================================================================

-- ---------------------------------------------------------------------
-- Users and wallets
-- ---------------------------------------------------------------------
CREATE TABLE users (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text        NOT NULL,
    email       text        NOT NULL UNIQUE,
    role        user_role   NOT NULL DEFAULT 'bidder',
    created_at  timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- balance     = money the user owns
-- held_amount = part of balance reserved for auctions the user is leading
-- free money  = balance - held_amount
CREATE TABLE wallets (
    user_id      bigint        PRIMARY KEY REFERENCES users(id),
    balance      numeric(12,2) NOT NULL DEFAULT 0,
    held_amount  numeric(12,2) NOT NULL DEFAULT 0,
    version      integer       NOT NULL DEFAULT 0,   -- for optimistic locking
    CONSTRAINT wallets_balance_nonneg CHECK (balance >= 0),
    CONSTRAINT wallets_held_nonneg    CHECK (held_amount >= 0),
    CONSTRAINT wallets_held_le_balance CHECK (held_amount <= balance)
);

-- ---------------------------------------------------------------------
-- Category tree (self-referencing table, queried with WITH RECURSIVE)
-- ---------------------------------------------------------------------
CREATE TABLE categories (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text   NOT NULL,
    parent_id  bigint REFERENCES categories(id),
    CONSTRAINT categories_not_own_parent CHECK (parent_id <> id)
);
-- name is unique among siblings: see the two unique indexes in 03_indexes.sql
-- (UNIQUE NULLS NOT DISTINCT would do it in one line, but needs PostgreSQL 15+)

-- ---------------------------------------------------------------------
-- Item hierarchy (Object-Oriented model mapped to tables)
-- ---------------------------------------------------------------------
-- CONCEPT: "table per subtype". The base table `items` holds what
-- every item has; each subtype table holds the extra columns and
-- shares the same id (one-to-one).
--
-- Trick: the subtype tables reference items(id, item_type), and each
-- subtype table fixes item_type with a CHECK. So a row in vehicle_items
-- can only point at an item whose item_type is 'vehicle'.
CREATE TABLE items (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    seller_id    bigint       NOT NULL REFERENCES users(id),
    category_id  bigint       NOT NULL REFERENCES categories(id),
    item_type    item_type    NOT NULL,
    title        text         NOT NULL,
    description  text,
    details      item_details,                 -- composite-type column
    created_at   timestamptz  NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT items_id_type_unique UNIQUE (id, item_type),
    CONSTRAINT items_weight_nonneg CHECK ((details).weight_kg IS NULL OR (details).weight_kg >= 0)
);

CREATE TABLE electronics_items (
    item_id          bigint    PRIMARY KEY,
    item_type        item_type NOT NULL DEFAULT 'electronics' CHECK (item_type = 'electronics'),
    brand            text      NOT NULL,
    model            text,
    warranty_months  integer   CHECK (warranty_months >= 0),
    FOREIGN KEY (item_id, item_type) REFERENCES items(id, item_type) ON DELETE CASCADE
);

CREATE TABLE vehicle_items (
    item_id     bigint    PRIMARY KEY,
    item_type   item_type NOT NULL DEFAULT 'vehicle' CHECK (item_type = 'vehicle'),
    make        text      NOT NULL,
    model       text      NOT NULL,
    year        integer   CHECK (year BETWEEN 1885 AND 2100),
    mileage_km  integer   CHECK (mileage_km >= 0),
    vin         text      UNIQUE,
    FOREIGN KEY (item_id, item_type) REFERENCES items(id, item_type) ON DELETE CASCADE
);

CREATE TABLE collectible_items (
    item_id    bigint    PRIMARY KEY,
    item_type  item_type NOT NULL DEFAULT 'collectible' CHECK (item_type = 'collectible'),
    era        text,
    rarity     text      CHECK (rarity IN ('common', 'uncommon', 'rare', 'very_rare', 'unique')),
    certified  boolean   NOT NULL DEFAULT false,
    FOREIGN KEY (item_id, item_type) REFERENCES items(id, item_type) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------
-- Auctions: one per item. The current leader is stored on the row, so
-- locking this ONE row (SELECT ... FOR UPDATE) serializes all bidders.
-- ---------------------------------------------------------------------
CREATE TABLE auctions (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id              bigint         NOT NULL UNIQUE REFERENCES items(id),
    start_price          numeric(12,2)  NOT NULL,
    min_increment        numeric(12,2)  NOT NULL,
    current_high_bid     numeric(12,2),            -- NULL until the first bid
    current_high_bidder  bigint         REFERENCES users(id),
    starts_at            timestamptz    NOT NULL DEFAULT clock_timestamp(),
    ends_at              timestamptz    NOT NULL,
    status               auction_status NOT NULL DEFAULT 'open',
    -- anti-sniping: an accepted bid in the last `snipe_window` moves the
    -- deadline to (bid time + extend_by). No cap: an extension needs a bid
    -- that beats the price, so the auction ends once bidding stops.
    snipe_window         interval       NOT NULL DEFAULT interval '10 seconds',
    extend_by            interval       NOT NULL DEFAULT interval '30 seconds',
    extension_count      integer        NOT NULL DEFAULT 0,       -- statistics only
    winner_id            bigint         REFERENCES users(id),
    final_price          numeric(12,2),
    closed_at            timestamptz,
    version              integer        NOT NULL DEFAULT 0,  -- for optimistic locking
    created_at           timestamptz    NOT NULL DEFAULT clock_timestamp(),

    CONSTRAINT auctions_start_price_pos   CHECK (start_price > 0),
    CONSTRAINT auctions_increment_pos     CHECK (min_increment > 0),
    CONSTRAINT auctions_ends_after_start  CHECK (ends_at > starts_at),
    CONSTRAINT auctions_snipe_window_ok   CHECK (snipe_window >= interval '0'),   -- 0 = anti-sniping off
    CONSTRAINT auctions_extend_by_pos     CHECK (extend_by > interval '0'),
    CONSTRAINT auctions_ext_count_nonneg  CHECK (extension_count >= 0),
    -- leader and high bid are set together or not at all
    CONSTRAINT auctions_leader_pair       CHECK ((current_high_bid IS NULL) = (current_high_bidder IS NULL)),
    CONSTRAINT auctions_high_ge_start     CHECK (current_high_bid IS NULL OR current_high_bid >= start_price),
    -- a winner only exists on a closed auction, and is the last leader
    CONSTRAINT auctions_winner_only_when_closed CHECK (winner_id IS NULL OR status = 'closed'),
    CONSTRAINT auctions_winner_is_leader  CHECK (winner_id IS NULL OR
                                                 (winner_id = current_high_bidder AND final_price = current_high_bid)),
    CONSTRAINT auctions_closed_has_time   CHECK ((status = 'open') = (closed_at IS NULL))
);

-- ---------------------------------------------------------------------
-- Holds: money reserved per (user, auction). In a correct database only
-- the current leader of an auction has a hold, and for each user
-- SUM(holds.amount) = wallets.held_amount. There is deliberately no
-- UNIQUE(auction_id): the naive place_bid must be able to break this
-- rule so the lab's invariant check can catch it.
-- ---------------------------------------------------------------------
CREATE TABLE holds (
    user_id     bigint        NOT NULL REFERENCES users(id),
    auction_id  bigint        NOT NULL REFERENCES auctions(id),
    amount      numeric(12,2) NOT NULL CHECK (amount > 0),
    created_at  timestamptz   NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, auction_id)
);

-- ---------------------------------------------------------------------
-- Proxy bids: a bidder's secret maximum. The engine bids for them,
-- one increment at a time, up to this maximum.
-- ---------------------------------------------------------------------
CREATE TABLE proxy_bids (
    auction_id  bigint        NOT NULL REFERENCES auctions(id),
    bidder_id   bigint        NOT NULL REFERENCES users(id),
    max_amount  numeric(12,2) NOT NULL CHECK (max_amount > 0),
    created_at  timestamptz   NOT NULL DEFAULT clock_timestamp(),
    placed_at   timestamptz   NOT NULL DEFAULT clock_timestamp(),  -- last raise; used for tie-breaks
    PRIMARY KEY (auction_id, bidder_id)
);

-- ---------------------------------------------------------------------
-- Bids: accepted bids only (manual and automatic). Never deleted.
-- Rejected attempts go to audit_log instead.
-- ---------------------------------------------------------------------
CREATE TABLE bids (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    auction_id  bigint        NOT NULL REFERENCES auctions(id),
    bidder_id   bigint        NOT NULL REFERENCES users(id),
    amount      numeric(12,2) NOT NULL CHECK (amount > 0),
    is_auto     boolean       NOT NULL DEFAULT false,   -- placed by proxy resolution
    created_at  timestamptz   NOT NULL DEFAULT clock_timestamp()
);

-- ---------------------------------------------------------------------
-- Audit log: every attempt and every row change, with the isolation
-- level it ran under (used by the concurrency lab).
-- ---------------------------------------------------------------------
CREATE TABLE audit_log (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    auction_id       bigint,
    user_id          bigint,
    action           text        NOT NULL,   -- 'place_bid', 'place_bid_naive', 'close_auction', 'bids.insert', ...
    amount           numeric(12,2),
    outcome          text,                   -- status code, or 'row_change' for trigger rows
    reason           text,
    isolation_level  text        NOT NULL DEFAULT current_setting('transaction_isolation'),
    details          jsonb,
    at               timestamptz NOT NULL DEFAULT clock_timestamp()
);
-- audit_log has no foreign keys on purpose: it must accept a row even for
-- an auction id that does not exist (an 'auction_not_found' attempt).
