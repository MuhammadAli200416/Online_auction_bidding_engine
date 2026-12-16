-- =====================================================================
-- 03_indexes.sql : indexes
-- =====================================================================
-- CONCEPT: an INDEX is a sorted side-structure (a B-tree by default)
-- that lets Postgres find rows without reading the whole table.
-- Cost: every INSERT/UPDATE must also update each index, so a
-- bid-heavy system should only keep the indexes its queries need.
-- PRIMARY KEY and UNIQUE constraints already create their own index.
-- =====================================================================

-- Category names unique among siblings (two partial unique indexes,
-- because NULL parent_ids are never equal to each other in a plain UNIQUE).
CREATE UNIQUE INDEX categories_root_name_uq  ON categories (name)            WHERE parent_id IS NULL;
CREATE UNIQUE INDEX categories_child_name_uq ON categories (parent_id, name) WHERE parent_id IS NOT NULL;

-- CONCEPT: COMPOSITE index (several columns). "Top bids for an auction"
-- reads it in order and stops after N rows: no sort needed.
CREATE INDEX bids_auction_amount_idx ON bids (auction_id, amount DESC);

-- A user's bid history, newest last.
CREATE INDEX bids_bidder_time_idx ON bids (bidder_id, created_at);

-- CONCEPT: PARTIAL index (has a WHERE). Only open auctions are indexed,
-- so "auctions ending soon" scans a small index that shrinks as
-- auctions close.
CREATE INDEX auctions_open_ends_at_idx ON auctions (ends_at) WHERE status = 'open';

-- Audit trail for one auction, in time order.
CREATE INDEX audit_log_auction_at_idx ON audit_log (auction_id, at);

-- Foreign-key lookups (Postgres does NOT index foreign keys automatically).
CREATE INDEX items_seller_idx      ON items (seller_id);
CREATE INDEX items_category_idx    ON items (category_id);
CREATE INDEX categories_parent_idx ON categories (parent_id);
CREATE INDEX holds_auction_idx     ON holds (auction_id);
CREATE INDEX proxy_bids_bidder_idx ON proxy_bids (bidder_id);

-- Not done here (belongs to the indexing phase, run on bulk data):
--   CLUSTER bids USING bids_auction_amount_idx;  -- physically reorders the table
--   EXPLAIN ANALYZE before/after for each query above.
