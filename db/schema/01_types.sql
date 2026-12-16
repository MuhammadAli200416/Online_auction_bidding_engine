-- =====================================================================
-- 01_types.sql : schemas, enum types and composite types
-- =====================================================================
-- CONCEPT: a SCHEMA is a namespace inside a database.
--   * Tables live in "public".
--   * All procedures live in "auction_pkg". PostgreSQL has no PL/SQL
--     packages, so a schema of related functions is the equivalent
--     (call them as auction_pkg.place_bid(...)).
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS auction_pkg;

-- CONCEPT: an ENUM is a closed list of allowed values. Postgres rejects
-- anything else, so a typo like 'opne' can never be stored.
CREATE TYPE user_role      AS ENUM ('bidder', 'seller', 'admin');
CREATE TYPE item_type      AS ENUM ('electronics', 'vehicle', 'collectible');
CREATE TYPE auction_status AS ENUM ('open', 'closed', 'cancelled');

-- CONCEPT (Object-Relational model): a COMPOSITE TYPE is a user-defined
-- "struct". A column of this type holds several fields in one value:
--   SELECT (details).condition FROM items;
CREATE TYPE item_details AS (
    condition   text,          -- 'new', 'used', 'refurbished', ...
    weight_kg   numeric(10,2),
    dimensions  text           -- e.g. '30x20x5 cm'
);

-- What place_bid / set_max_bid / close_auction return to the backend.
-- A rejected bid is NOT an exception: it comes back as a status code,
-- so the audit row written in the same transaction is committed.
CREATE TYPE auction_pkg.bid_result AS (
    status       text,           -- 'accepted', 'too_low', 'auction_closed', ...
    auction_id   bigint,
    high_bid     numeric(12,2),  -- current high bid after this call
    high_bidder  bigint,         -- current leader after this call
    ends_at      timestamptz,    -- deadline after this call (may be extended)
    extended     boolean         -- true if anti-sniping moved the deadline
);
