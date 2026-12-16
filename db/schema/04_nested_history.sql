-- =====================================================================
-- 04_nested_history.sql : bid history as a NESTED collection
-- =====================================================================
-- CONCEPT: OBJECT-RELATIONAL NESTING. A pure relational design keeps
-- bids in their own table (1NF) and joins them back. An object-relational
-- database can also store or return a collection INSIDE a row, like an
-- Oracle nested table or VARRAY. In PostgreSQL that is an ARRAY of a
-- composite type: each auction row carries its whole bid history as one
-- value, bid_entry[].
--
-- The bids table stays the source of truth (bids are never updated in
-- place, and indexing and locking work on rows). The view below builds
-- the nested form on demand, so the two can never disagree.
--
--   SELECT id, title, high_bid, bid_count, history[1] AS top_bid
--   FROM auction_bid_history WHERE id = 42;
--
--   -- un-nest it again (the reverse operation)
--   SELECT h.* FROM auction_bid_history a, unnest(a.history) AS h WHERE a.id = 42;
-- =====================================================================

CREATE TYPE bid_entry AS (
    bidder_id  bigint,
    amount     numeric(12,2),
    is_auto    boolean,
    placed_at  timestamptz
);

CREATE VIEW auction_bid_history AS
SELECT a.id,
       i.title,
       a.status,
       a.current_high_bid AS high_bid,
       count(b.id)        AS bid_count,
       COALESCE(array_agg(ROW(b.bidder_id, b.amount, b.is_auto, b.created_at)::bid_entry
                          ORDER BY b.amount DESC, b.id)
                FILTER (WHERE b.id IS NOT NULL),
                '{}')     AS history          -- highest bid first
FROM auctions a
JOIN items i ON i.id = a.item_id
LEFT JOIN bids b ON b.auction_id = a.id
GROUP BY a.id, i.title;
