-- =====================================================================
-- 01_smoke_test.sql : single-session checks of every rule
-- =====================================================================
-- Runs inside one transaction and ROLLS BACK at the end, so the
-- database is unchanged. Each ASSERT stops the script with a message if
-- a rule is broken. Works with or without the demo seed.
--   psql -v ON_ERROR_STOP=1 -d auction_db -f db/tests/01_smoke_test.sql
-- Concurrency is NOT tested here (one session cannot race itself);
-- that is the lab's job.
-- =====================================================================
\set ON_ERROR_STOP on
BEGIN;

DO $$
DECLARE
    s   bigint;  b1 bigint;  b2 bigint;  b3 bigint;  poor bigint;  cat bigint;
    a1  bigint;  a2 bigint;  a3 bigint;  a4 bigint;  a5 bigint;
    r   auction_pkg.bid_result;
    v_ends timestamptz;
    n   integer;
    p_user bigint;  p_auc bigint;  p_status text;  p_bid numeric;  p_leader bigint;  p_end timestamptz;
BEGIN
    -- fixtures ---------------------------------------------------------
    INSERT INTO users (name, email, role) VALUES ('T seller', 't_s@test', 'seller') RETURNING id INTO s;
    INSERT INTO users (name, email) VALUES ('T b1', 't_b1@test') RETURNING id INTO b1;
    INSERT INTO users (name, email) VALUES ('T b2', 't_b2@test') RETURNING id INTO b2;
    INSERT INTO users (name, email) VALUES ('T b3', 't_b3@test') RETURNING id INTO b3;
    INSERT INTO users (name, email) VALUES ('T poor', 't_poor@test') RETURNING id INTO poor;
    INSERT INTO wallets (user_id, balance) VALUES (s, 0), (b1, 1000), (b2, 1000), (b3, 1000), (poor, 120);
    INSERT INTO categories (name) VALUES ('T category') RETURNING id INTO cat;

    a1 := auction_pkg.create_auction(s, cat, 'collectible', 'T item 1', 100, 10, clock_timestamp() + interval '1 hour');

    -- subtype row exists and matches ---------------------------------------
    ASSERT (SELECT count(*) FROM collectible_items c JOIN auctions a ON a.item_id = c.item_id WHERE a.id = a1) = 1,
           'create_auction must insert the subtype row';

    -- basic rules ------------------------------------------------------------
    r := auction_pkg.place_bid(a1, b1, 90);    ASSERT r.status = 'too_low',            'below start price';
    r := auction_pkg.place_bid(a1, s, 200);    ASSERT r.status = 'seller_cannot_bid',  'seller bid';
    r := auction_pkg.place_bid(a1, b1, 0);     ASSERT r.status = 'invalid_amount',     'zero amount';
    r := auction_pkg.place_bid(999999, b1, 200); ASSERT r.status = 'auction_not_found', 'missing auction';
    r := auction_pkg.place_bid(a1, b1, 100);   ASSERT r.status = 'accepted' AND r.high_bidder = b1, 'first bid';
    r := auction_pkg.place_bid(a1, b1, 200);   ASSERT r.status = 'already_leading',    'leader rebids';
    r := auction_pkg.place_bid(a1, b2, 105);   ASSERT r.status = 'too_low',            'below increment';
    r := auction_pkg.place_bid(a1, poor, 130); ASSERT r.status = 'insufficient_funds', 'poor bidder';
    r := auction_pkg.place_bid(a1, b2, 110);   ASSERT r.status = 'accepted' AND r.high_bid = 110, 'outbid';

    -- hold moved from b1 to b2
    ASSERT (SELECT held_amount FROM wallets WHERE user_id = b1) = 0,   'old leader hold released';
    ASSERT (SELECT held_amount FROM wallets WHERE user_id = b2) = 110, 'new leader hold placed';

    -- rejected attempts are still in the audit log
    ASSERT (SELECT count(*) FROM audit_log WHERE auction_id = a1 AND action = 'place_bid'
            AND outcome NOT IN ('accepted', 'outbid_by_proxy')) = 6, 'rejections are audited';

    -- proxy bidding ------------------------------------------------------------
    r := auction_pkg.set_max_bid(a1, b3, 300);
    ASSERT r.status = 'accepted' AND r.high_bidder = b3 AND r.high_bid = 120,
           format('proxy leads at one increment above 110, got %s %s', r.high_bidder, r.high_bid);
    r := auction_pkg.place_bid(a1, b1, 200);
    ASSERT r.status = 'outbid_by_proxy' AND r.high_bidder = b3 AND r.high_bid = 210,
           format('proxy answers 200 with 210, got %s %s', r.high_bidder, r.high_bid);
    r := auction_pkg.set_max_bid(a1, b3, 250);  ASSERT r.status = 'too_low', 'max can only be raised';
    -- tie: b2 sets the same max as b3; earlier proxy (b3) wins at the max
    r := auction_pkg.set_max_bid(a1, b2, 300);
    ASSERT r.status = 'outbid_by_proxy' AND r.high_bidder = b3 AND r.high_bid = 300,
           format('tie goes to the earlier proxy at 300, got %s %s', r.high_bidder, r.high_bid);
    -- the proxy cannot go beyond its max
    r := auction_pkg.place_bid(a1, b1, 310);
    ASSERT r.status = 'accepted' AND r.high_bidder = b1, 'manual bid above every max wins';

    -- close: not before the deadline, then settle ------------------------------
    r := auction_pkg.close_auction(a1);         ASSERT r.status = 'not_ended', 'close before deadline';
    r := auction_pkg.close_auction(a1, true);   ASSERT r.status = 'closed',    'forced close';
    ASSERT (SELECT winner_id FROM auctions WHERE id = a1) = b1,               'winner is the leader';
    ASSERT (SELECT balance FROM wallets WHERE user_id = b1) = 690,            'winner paid 310';
    ASSERT (SELECT balance FROM wallets WHERE user_id = s) = 310,             'seller received 310';
    ASSERT NOT EXISTS (SELECT 1 FROM holds WHERE auction_id = a1),           'no holds left';
    r := auction_pkg.place_bid(a1, b2, 400);    ASSERT r.status = 'auction_closed', 'late bid rejected';
    r := auction_pkg.close_auction(a1);         ASSERT r.status = 'already_closed', 'second close';

    -- anti-sniping --------------------------------------------------------------
    -- ends in 8 s: inside the default 10 s window
    a2 := auction_pkg.create_auction(s, cat, 'collectible', 'T item 2', 10, 1,
                                     clock_timestamp() + interval '8 seconds');
    r := auction_pkg.place_bid(a2, b1, 10);
    ASSERT r.extended, 'bid in the last 10 s extends';
    ASSERT r.ends_at BETWEEN clock_timestamp() + interval '29 seconds' AND clock_timestamp() + interval '30 seconds',
           'deadline moved to bid time + 30 s';
    -- a second bid right after: 30 s are left, outside the window, so no stacking
    v_ends := r.ends_at;
    r := auction_pkg.place_bid(a2, b2, 11);
    ASSERT r.status = 'accepted' AND NOT r.extended AND r.ends_at = v_ends, 'no double extension';
    -- no cap: pull the deadline back into the window again and again
    FOR n IN 1..7 LOOP
        UPDATE auctions SET ends_at = clock_timestamp() + interval '5 seconds' WHERE id = a2;
        r := auction_pkg.place_bid(a2, CASE WHEN n % 2 = 1 THEN b1 ELSE b2 END, 11 + n);
        ASSERT r.status = 'accepted' AND r.extended, format('extension %s', n + 1);
    END LOOP;
    ASSERT (SELECT extension_count FROM auctions WHERE id = a2) = 8, 'unlimited extensions';
    -- a rejected bid never extends
    UPDATE auctions SET ends_at = clock_timestamp() + interval '5 seconds' WHERE id = a2;
    r := auction_pkg.place_bid(a2, b3, 1);
    ASSERT r.status = 'too_low' AND NOT r.extended, 'too_low bid does not extend';

    a3 := auction_pkg.create_auction(s, cat, 'collectible', 'T item 3', 10, 1, clock_timestamp() + interval '1 hour');
    r := auction_pkg.place_bid(a3, b1, 10);    ASSERT NOT r.extended, 'early bid does not extend';

    -- subtype guard: a vehicle row cannot point at an electronics item ------------
    a4 := auction_pkg.create_auction(s, cat, 'electronics', 'T item 4', 10, 1, clock_timestamp() + interval '1 hour',
                                     p_subtype => '{"brand":"T"}');
    BEGIN
        INSERT INTO vehicle_items (item_id, make, model)
        SELECT item_id, 'x', 'y' FROM auctions WHERE id = a4;
        RAISE EXCEPTION 'subtype guard failed';
    EXCEPTION WHEN foreign_key_violation THEN NULL;   -- expected
    END;

    -- constraint: held_amount can never exceed balance ----------------------------
    BEGIN
        UPDATE wallets SET held_amount = balance + 1 WHERE user_id = poor;
        RAISE EXCEPTION 'wallet guard failed';
    EXCEPTION WHEN check_violation THEN NULL;         -- expected
    END;

    -- optimistic place_bid (single session: no conflict possible, same rules) -----
    a5 := auction_pkg.create_auction(s, cat, 'collectible', 'T item 5', 100, 10, clock_timestamp() + interval '1 hour');
    r := auction_pkg.place_bid_optimistic(a5, b1, 90);   ASSERT r.status = 'too_low', 'optimistic: below start';
    r := auction_pkg.place_bid_optimistic(a5, s, 200);   ASSERT r.status = 'seller_cannot_bid', 'optimistic: seller';
    r := auction_pkg.place_bid_optimistic(a5, b1, 100);  ASSERT r.status = 'accepted', 'optimistic: first bid';
    r := auction_pkg.place_bid_optimistic(a5, b2, 120);
    ASSERT r.status = 'accepted' AND r.high_bidder = b2 AND r.high_bid = 120, 'optimistic: outbid';
    ASSERT (SELECT amount FROM holds WHERE auction_id = a5) = 120, 'optimistic: hold moved';

    -- the stacking detector fires on a stacked deadline (undone right after) ------
    BEGIN
        SELECT count(*) INTO n FROM auction_pkg.check_invariants() WHERE invariant = 'deadline_not_stacked';
        ASSERT n = 0, 'no stacking yet';
        UPDATE auctions SET ends_at = clock_timestamp() + interval '5 minutes', extension_count = 2 WHERE id = a5;
        SELECT count(*) INTO n FROM auction_pkg.check_invariants() WHERE invariant = 'deadline_not_stacked';
        ASSERT n = 1, 'deadline_not_stacked must fire';
        RAISE EXCEPTION 'undo';
    EXCEPTION WHEN raise_exception THEN NULL;
    END;

    -- nested bid history (object-relational view) matches the bids table ------
    ASSERT (SELECT cardinality(history) FROM auction_bid_history WHERE id = a1)
           = (SELECT count(*) FROM bids WHERE auction_id = a1), 'nested history has every bid';
    ASSERT (SELECT (history[1]).amount FROM auction_bid_history WHERE id = a1)
           = (SELECT max(amount) FROM bids WHERE auction_id = a1), 'nested history: highest bid first';

    -- stored procedures (CALL) give the same results as the functions -------
    CALL auction_pkg.sp_create_user('T proc user', 't_proc@test', 'bidder', 500, p_user);
    ASSERT p_user IS NOT NULL AND (SELECT balance FROM wallets WHERE user_id = p_user) = 500, 'sp_create_user';
    CALL auction_pkg.sp_deposit(p_user, 100, p_status);
    ASSERT p_status = 'ok' AND (SELECT balance FROM wallets WHERE user_id = p_user) = 600, 'sp_deposit';
    CALL auction_pkg.sp_withdraw(p_user, 10000, p_status);
    ASSERT p_status = 'insufficient_funds', 'sp_withdraw: too much';
    CALL auction_pkg.sp_create_auction(s, cat, 'collectible', 'T proc item', 100, 10,
                                       clock_timestamp() + interval '1 hour', NULL, '{}'::jsonb, p_auc);
    ASSERT p_auc IS NOT NULL, 'sp_create_auction';
    CALL auction_pkg.sp_place_bid(p_auc, p_user, 90, p_status, p_bid, p_leader, p_end);
    ASSERT p_status = 'too_low', 'sp_place_bid: below start';
    CALL auction_pkg.sp_place_bid(p_auc, p_user, 150, p_status, p_bid, p_leader, p_end);
    ASSERT p_status = 'accepted' AND p_bid = 150 AND p_leader = p_user, 'sp_place_bid: accepted';
    CALL auction_pkg.sp_set_max_bid(p_auc, b3, 300, p_status, p_bid, p_leader);
    ASSERT p_leader = b3 AND p_bid = 160, format('sp_set_max_bid: proxy leads at 160, got %s %s', p_status, p_bid);
    CALL auction_pkg.sp_close_auction(p_auc, p_status, p_leader, p_bid);
    ASSERT p_status = 'not_ended' AND p_leader IS NULL, 'sp_close_auction: before deadline';

    -- every invariant holds ------------------------------------------------------
    SELECT count(*) INTO n FROM auction_pkg.check_invariants();
    ASSERT n = 0, format('%s invariant violations', n);

    RAISE NOTICE 'smoke test: all checks passed';
END;
$$;

ROLLBACK;
