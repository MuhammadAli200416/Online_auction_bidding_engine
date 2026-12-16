-- =====================================================================
-- 04_place_bid.sql : the SAFE version (the one the backend calls)
-- =====================================================================
-- Everything happens in ONE transaction:
--   1. lock the auction row (SELECT ... FOR UPDATE)
--   2. check status and deadline with clock_timestamp(), AFTER the lock
--   3. check the increment
--   4. lock the wallets involved, lowest user id first
--   5. check free balance
--   6. move the leader and the hold, record the bid
--   7. resolve proxy bids (one step) and apply anti-sniping
--   8. write the audit row and return a status code
--
-- CONCEPT: ROW LOCK. "FOR UPDATE" locks the auction row until COMMIT.
-- A second bidder on the same auction waits at that line, then reads
-- the row AFTER the first bidder's change. So nobody can act on a stale
-- high bid (no lost update), and bids on DIFFERENT auctions still run
-- in parallel.
--
-- CONCEPT: now() vs clock_timestamp(). now() is the transaction's start
-- time and does not move. A bid that started at 11:59:59.900 and waited
-- 200 ms for the lock would still see 11:59:59.900. clock_timestamp() is
-- the real time at the moment it is called.
--
-- CONCEPT: SAVEPOINT. In PL/pgSQL a BEGIN ... EXCEPTION ... END block is
-- a savepoint: if something inside fails, only that block is undone and
-- the function carries on (here: to log the failure and return a code).
-- Deadlocks and serialization failures are NOT caught: they must abort
-- the whole transaction so the backend can retry it.
--
-- Status codes:
--   accepted            bid accepted, bidder leads
--   outbid_by_proxy     bid accepted, but someone's proxy maximum beat it
--   invalid_amount      amount is missing or <= 0
--   bidder_not_found    no wallet for this user
--   auction_not_found
--   auction_closed      status is not open, or the deadline has passed
--   not_started
--   seller_cannot_bid
--   already_leading     the leader cannot outbid themselves (use set_max_bid)
--   too_low             below current high + increment (or start price)
--   insufficient_funds
--   rejected_constraint a constraint fired (should not happen; reason has it)
-- =====================================================================

CREATE FUNCTION auction_pkg.place_bid(p_auction bigint, p_bidder bigint, p_amount numeric)
RETURNS auction_pkg.bid_result
LANGUAGE plpgsql AS $$
DECLARE
    a           auctions%ROWTYPE;
    v_now       timestamptz;
    v_seller    bigint;
    v_required  numeric;
    v_avail     numeric;
    v_extended  boolean := false;
    v_status    text;
BEGIN
    IF p_amount IS NULL OR p_amount <= 0 THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'invalid_amount', NULL);
        RETURN auction_pkg._result('invalid_amount', p_auction);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM wallets WHERE user_id = p_bidder) THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'bidder_not_found', NULL);
        RETURN auction_pkg._result('bidder_not_found', p_auction);
    END IF;

    -- 1. only one bidder per auction gets past this line at a time
    SELECT * INTO a FROM auctions WHERE id = p_auction FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'auction_not_found', NULL);
        RETURN auction_pkg._result('auction_not_found', p_auction);
    END IF;

    -- 2. deadline, read AFTER the lock, with the real clock
    v_now := clock_timestamp();
    IF a.status <> 'open' OR v_now >= a.ends_at THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'auction_closed',
                                 'status ' || a.status || ', ends_at ' || a.ends_at);
        RETURN auction_pkg._result('auction_closed', p_auction);
    END IF;
    IF v_now < a.starts_at THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'not_started', NULL);
        RETURN auction_pkg._result('not_started', p_auction);
    END IF;

    SELECT seller_id INTO v_seller FROM items WHERE id = a.item_id;
    IF v_seller = p_bidder THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'seller_cannot_bid', NULL);
        RETURN auction_pkg._result('seller_cannot_bid', p_auction);
    END IF;
    IF a.current_high_bidder = p_bidder THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'already_leading', NULL);
        RETURN auction_pkg._result('already_leading', p_auction);
    END IF;

    -- 3. increment rule
    v_required := COALESCE(a.current_high_bid + a.min_increment, a.start_price);
    IF p_amount < v_required THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'too_low',
                                 'needs at least ' || v_required);
        RETURN auction_pkg._result('too_low', p_auction);
    END IF;

    -- 4. wallets, lowest user id first
    PERFORM auction_pkg._lock_auction_wallets(p_auction, ARRAY[p_bidder]);

    -- 5. free balance (read after the wallet lock, so it cannot change under us)
    v_avail := auction_pkg._available(p_bidder, p_auction);
    IF p_amount > v_avail THEN
        PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'insufficient_funds',
                                 'available ' || v_avail);
        RETURN auction_pkg._result('insufficient_funds', p_auction);
    END IF;

    -- 6-7. apply; the block is a savepoint
    BEGIN
        PERFORM auction_pkg._set_leader(p_auction, p_bidder, p_amount, false, v_now);
        PERFORM auction_pkg._resolve_proxies(p_auction, clock_timestamp());
        v_extended := auction_pkg._maybe_extend(p_auction, v_now);
    EXCEPTION
        WHEN check_violation OR unique_violation OR foreign_key_violation OR not_null_violation THEN
            PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, 'rejected_constraint', SQLERRM);
            RETURN auction_pkg._result('rejected_constraint', p_auction);
    END;

    -- 8. outcome
    SELECT CASE WHEN current_high_bidder = p_bidder THEN 'accepted' ELSE 'outbid_by_proxy' END
    INTO v_status FROM auctions WHERE id = p_auction;

    PERFORM auction_pkg._log('place_bid', p_auction, p_bidder, p_amount, v_status,
                             CASE WHEN v_extended THEN 'deadline extended' END);
    RETURN auction_pkg._result(v_status, p_auction, v_extended);
END;
$$;
