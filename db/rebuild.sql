-- =====================================================================
-- rebuild.sql : create every object, in dependency order.
-- Run on an EMPTY database (rebuild.ps1 / rebuild.sh drop and recreate it):
--   psql -v ON_ERROR_STOP=1 -d auction_db -f db/rebuild.sql
-- Each new SQL file must be added to this list.
-- =====================================================================
\set ON_ERROR_STOP on
SET client_min_messages = warning;

\echo '== schema'
\ir schema/01_types.sql
\ir schema/02_tables.sql
\ir schema/03_indexes.sql
\ir schema/04_nested_history.sql

\echo '== triggers'
\ir triggers/01_version_and_wallet.sql
\ir triggers/02_audit.sql
\ir triggers/03_notify.sql

\echo '== functions'
\ir functions/01_internal.sql
\ir functions/02_create_auction.sql
\ir functions/03_place_bid_naive.sql
\ir functions/04_place_bid.sql
\ir functions/05_set_max_bid.sql
\ir functions/06_close_auction.sql
\ir functions/07_check_invariants.sql
\ir functions/08_users_wallets.sql
\ir functions/09_place_bid_optimistic.sql
\ir functions/10_set_max_bid_naive.sql
\ir functions/11_procedures.sql

\if :{?skip_seed}
\echo '== seed skipped'
\else
\echo '== demo seed'
\ir seed/01_demo_seed.sql
\endif

\echo '== invariant check (expect 0 rows)'
SELECT * FROM auction_pkg.check_invariants();
