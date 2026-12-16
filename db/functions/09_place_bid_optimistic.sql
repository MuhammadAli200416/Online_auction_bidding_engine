-- =====================================================================
-- 09_place_bid_optimistic.sql : OPTIMISTIC concurrency (version column)
-- =====================================================================
-- CONCEPT: OPTIMISTIC vs PESSIMISTIC locking.
--   Pessimistic (place_bid): lock the auction row FIRST, then read and
--   check. A second bidder waits for the whole time the first one holds
--   the lock.
--   Optimistic (this file): read WITHOUT a lock and remember the row's
--   `version`. Do the checks (and any "think time"). Then VALIDATE: is
--   the row still at the version we read? Every update bumps `version`
--   (trigger auctions_bump_version), so a different version means
--   somebody else wrote in between: give up with 'version_conflict' and
--   let the caller retry with fresh data. Nobody ever waits during the
--   read phase; the cost is paid in retries when conflicts are common.
--
-- The textbook form of the validation is
--     UPDATE auctions SET ... WHERE id = $1 AND version = $read_version;
--     -- 0 rows updated = conflict
-- Here it is a locking read with the same condition,
--     SELECT ... WHERE id = $1 AND version = $read_version FOR UPDATE;
-- so that the writes that follow (leader, hold, bid, proxies,
-- anti-sniping) all happen under it. If another transaction is writing
-- the row at that moment, PostgreSQL waits for it, then re-checks the
-- condition on the new row: the version no longer matches, no row comes
-- back, and that is the conflict. The lock is held only for the short
-- write phase, never during the read phase.
--
-- Money is still handled pessimistically (wallets locked lowest id
-- first, then the free balance is read): a version check on the auction
-- row cannot protect a wallet that several auctions share.
--
-- p_delay (seconds, lab only): think time between read and validation,
-- the same knob as place_bid_naive. It makes conflicts likely.
--
-- Status codes: as place_bid, plus
--   version_conflict    someone else changed the auction since we read it: retry
-- =====================================================================

CREATE FUNCTION auction_pkg.place_bid_optimistic(p_auction bigint, p_bidder bigint, p_amount numeric,
                                                 p_delay double precision DEFAULT 0)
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
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'invalid_amount', NULL);
        RETURN auction_pkg._result('invalid_amount', p_auction);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM wallets WHERE user_id = p_bidder) THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'bidder_not_found', NULL);
        RETURN auction_pkg._result('bidder_not_found', p_auction);
    END IF;

    -- 1. READ phase: no lock, remember the version
    SELECT * INTO a FROM auctions WHERE id = p_auction;
    IF NOT FOUND THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'auction_not_found', NULL);
        RETURN auction_pkg._result('auction_not_found', p_auction);
    END IF;
    IF a.status <> 'open' OR clock_timestamp() >= a.ends_at THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'auction_closed',
                                 'status ' || a.status || ', ends_at ' || a.ends_at);
        RETURN auction_pkg._result('auction_closed', p_auction);
    END IF;
    IF clock_timestamp() < a.starts_at THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'not_started', NULL);
        RETURN auction_pkg._result('not_started', p_auction);
    END IF;
    SELECT seller_id INTO v_seller FROM items WHERE id = a.item_id;
    IF v_seller = p_bidder THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'seller_cannot_bid', NULL);
        RETURN auction_pkg._result('seller_cannot_bid', p_auction);
    END IF;
    IF a.current_high_bidder = p_bidder THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'already_leading', NULL);
        RETURN auction_pkg._result('already_leading', p_auction);
    END IF;
    v_required := COALESCE(a.current_high_bid + a.min_increment, a.start_price);
    IF p_amount < v_required THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'too_low',
                                 'needs at least ' || v_required);
        RETURN auction_pkg._result('too_low', p_auction);
    END IF;

    PERFORM pg_sleep(p_delay);                 -- lab only: think time, no lock held

    -- 2. VALIDATE: still the version we read?
    PERFORM 1 FROM auctions WHERE id = p_auction AND version = a.version FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'version_conflict',
                                 'read version ' || a.version);
        RETURN auction_pkg._result('version_conflict', p_auction);
    END IF;

    -- the version is unchanged, so everything read above is still true,
    -- except time: the deadline is checked again with the real clock
    v_now := clock_timestamp();
    IF v_now >= a.ends_at THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'auction_closed',
                                 'deadline passed during the bid');
        RETURN auction_pkg._result('auction_closed', p_auction);
    END IF;

    -- 3. WRITE phase: wallets lowest id first, free balance, then apply
    PERFORM auction_pkg._lock_auction_wallets(p_auction, ARRAY[p_bidder]);
    v_avail := auction_pkg._available(p_bidder, p_auction);
    IF p_amount > v_avail THEN
        PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, 'insufficient_funds',
                                 'available ' || v_avail);
        RETURN auction_pkg._result('insufficient_funds', p_auction);
    END IF;

    BEGIN
        PERFORM auction_pkg._set_leader(p_auction, p_bidder, p_amount, false, v_now);
        PERFORM auction_pkg._resolve_proxies(p_auction, clock_timestamp());
        v_extended := auction_pkg._maybe_extend(p_auction, v_now);
    EXCEPTION
        WHEN check_violation OR unique_violation OR foreign_key_violation OR not_null_violation THEN
            PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount,
                                     'rejected_constraint', SQLERRM);
            RETURN auction_pkg._result('rejected_constraint', p_auction);
    END;

    SELECT CASE WHEN current_high_bidder = p_bidder THEN 'accepted' ELSE 'outbid_by_proxy' END
    INTO v_status FROM auctions WHERE id = p_auction;
    PERFORM auction_pkg._log('place_bid_optimistic', p_auction, p_bidder, p_amount, v_status,
                             CASE WHEN v_extended THEN 'deadline extended' END);
    RETURN auction_pkg._result(v_status, p_auction, v_extended);
END;
$$;
