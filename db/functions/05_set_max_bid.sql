-- =====================================================================
-- 05_set_max_bid.sql : proxy (automatic) bidding
-- =====================================================================
-- The bidder stores a secret maximum. The engine then bids for them,
-- only as much as needed: one increment above the strongest rival,
-- never above their maximum. Ties go to whoever set the maximum first.
--
-- Same locking pattern as place_bid: auction row first, then wallets
-- lowest id first, then resolve all proxies for this auction in one
-- step (see _resolve_proxies).
--
-- A maximum can only be raised, never lowered. The bidder must have the
-- free money for the whole maximum when setting it; if their balance
-- later shrinks, resolution caps them at what they can afford.
--
-- Status codes: as place_bid, plus:
--   accepted          the bidder now leads (or already led and the max was raised)
--   outbid_by_proxy   stored, but another proxy maximum is higher
--   too_low           below the minimum valid bid, or not above the old maximum
-- =====================================================================

CREATE FUNCTION auction_pkg.set_max_bid(p_auction bigint, p_bidder bigint, p_max numeric)
RETURNS auction_pkg.bid_result
LANGUAGE plpgsql AS $$
DECLARE
    a           auctions%ROWTYPE;
    v_now       timestamptz;
    v_seller    bigint;
    v_old_max   numeric;
    v_required  numeric;
    v_avail     numeric;
    v_changed   integer := 0;
    v_extended  boolean := false;
    v_status    text;
BEGIN
    IF p_max IS NULL OR p_max <= 0 THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'invalid_amount', NULL);
        RETURN auction_pkg._result('invalid_amount', p_auction);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM wallets WHERE user_id = p_bidder) THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'bidder_not_found', NULL);
        RETURN auction_pkg._result('bidder_not_found', p_auction);
    END IF;

    SELECT * INTO a FROM auctions WHERE id = p_auction FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'auction_not_found', NULL);
        RETURN auction_pkg._result('auction_not_found', p_auction);
    END IF;

    v_now := clock_timestamp();
    IF a.status <> 'open' OR v_now >= a.ends_at THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'auction_closed', NULL);
        RETURN auction_pkg._result('auction_closed', p_auction);
    END IF;
    IF v_now < a.starts_at THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'not_started', NULL);
        RETURN auction_pkg._result('not_started', p_auction);
    END IF;

    SELECT seller_id INTO v_seller FROM items WHERE id = a.item_id;
    IF v_seller = p_bidder THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'seller_cannot_bid', NULL);
        RETURN auction_pkg._result('seller_cannot_bid', p_auction);
    END IF;

    SELECT max_amount INTO v_old_max FROM proxy_bids WHERE auction_id = p_auction AND bidder_id = p_bidder;
    v_required := CASE WHEN a.current_high_bidder = p_bidder
                       THEN a.current_high_bid
                       ELSE COALESCE(a.current_high_bid + a.min_increment, a.start_price) END;
    IF p_max < v_required OR p_max <= COALESCE(v_old_max, 0) THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'too_low',
                                 'needs at least ' || v_required
                                 || COALESCE(' and more than the old maximum ' || v_old_max, ''));
        RETURN auction_pkg._result('too_low', p_auction);
    END IF;

    PERFORM auction_pkg._lock_auction_wallets(p_auction, ARRAY[p_bidder]);

    v_avail := auction_pkg._available(p_bidder, p_auction);
    IF p_max > v_avail THEN
        PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'insufficient_funds',
                                 'available ' || v_avail);
        RETURN auction_pkg._result('insufficient_funds', p_auction);
    END IF;

    BEGIN
        INSERT INTO proxy_bids (auction_id, bidder_id, max_amount, created_at, placed_at)
        VALUES (p_auction, p_bidder, p_max, v_now, v_now)
        ON CONFLICT (auction_id, bidder_id)
        DO UPDATE SET max_amount = EXCLUDED.max_amount, placed_at = EXCLUDED.placed_at;

        v_changed := auction_pkg._resolve_proxies(p_auction, v_now);
        IF v_changed > 0 THEN
            v_extended := auction_pkg._maybe_extend(p_auction, v_now);
        END IF;
    EXCEPTION
        WHEN check_violation OR unique_violation OR foreign_key_violation OR not_null_violation THEN
            PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, 'rejected_constraint', SQLERRM);
            RETURN auction_pkg._result('rejected_constraint', p_auction);
    END;

    SELECT CASE WHEN current_high_bidder = p_bidder THEN 'accepted' ELSE 'outbid_by_proxy' END
    INTO v_status FROM auctions WHERE id = p_auction;

    PERFORM auction_pkg._log('set_max_bid', p_auction, p_bidder, p_max, v_status,
                             CASE WHEN v_extended THEN 'deadline extended' END);
    RETURN auction_pkg._result(v_status, p_auction, v_extended);
END;
$$;
