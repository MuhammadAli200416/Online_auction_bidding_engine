-- =====================================================================
-- 06_close_auction.sql : close one auction, or every expired one
-- =====================================================================
-- close_auction locks the SAME auction row that place_bid locks. So a
-- bid and the close at the deadline are serialized: either the bid
-- commits first (and the close sees it, or the bid extended the
-- deadline and the close returns 'not_ended'), or the close commits
-- first (and the bid then sees status = 'closed'). Never both.
--
-- Settlement, all in one transaction:
--   release every hold on this auction,
--   winner pays final_price, seller receives it,
--   status = 'closed', winner_id = last leader (one winner, by design).
--
-- Status codes: closed, closed_no_bids, not_ended, already_closed,
--               auction_not_found, settlement_failed
-- =====================================================================

CREATE FUNCTION auction_pkg.close_auction(p_auction bigint, p_force boolean DEFAULT false)
RETURNS auction_pkg.bid_result
LANGUAGE plpgsql AS $$
DECLARE
    a        auctions%ROWTYPE;
    v_seller bigint;
    r        record;
    v_status text;
BEGIN
    SELECT * INTO a FROM auctions WHERE id = p_auction FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM auction_pkg._log('close_auction', p_auction, NULL, NULL, 'auction_not_found', NULL);
        RETURN auction_pkg._result('auction_not_found', p_auction);
    END IF;
    IF a.status <> 'open' THEN
        PERFORM auction_pkg._log('close_auction', p_auction, NULL, NULL, 'already_closed', NULL);
        RETURN auction_pkg._result('already_closed', p_auction);
    END IF;
    -- re-check the deadline under the lock: a late bid may have extended it
    IF NOT p_force AND clock_timestamp() < a.ends_at THEN
        PERFORM auction_pkg._log('close_auction', p_auction, NULL, NULL, 'not_ended', 'ends_at ' || a.ends_at);
        RETURN auction_pkg._result('not_ended', p_auction);
    END IF;

    SELECT seller_id INTO v_seller FROM items WHERE id = a.item_id;
    PERFORM auction_pkg._lock_auction_wallets(p_auction, ARRAY[v_seller]);

    BEGIN
        -- release all holds on this auction (normally only the winner's)
        FOR r IN DELETE FROM holds WHERE auction_id = p_auction RETURNING user_id, amount LOOP
            UPDATE wallets SET held_amount = held_amount - r.amount WHERE user_id = r.user_id;
        END LOOP;

        IF a.current_high_bidder IS NOT NULL THEN
            UPDATE wallets SET balance = balance - a.current_high_bid WHERE user_id = a.current_high_bidder;
            UPDATE wallets SET balance = balance + a.current_high_bid WHERE user_id = v_seller;
            v_status := 'closed';
        ELSE
            v_status := 'closed_no_bids';
        END IF;

        UPDATE auctions
        SET status      = 'closed',
            closed_at   = clock_timestamp(),
            winner_id   = current_high_bidder,
            final_price = current_high_bid
        WHERE id = p_auction;
    EXCEPTION
        WHEN check_violation THEN
            -- e.g. the winner cannot pay (only possible if data was corrupted
            -- by the naive place_bid); nothing in the block is kept
            PERFORM auction_pkg._log('close_auction', p_auction, a.current_high_bidder, a.current_high_bid,
                                     'settlement_failed', SQLERRM);
            RETURN auction_pkg._result('settlement_failed', p_auction);
    END;

    PERFORM auction_pkg._log('close_auction', p_auction, a.current_high_bidder, a.current_high_bid,
                             v_status, CASE WHEN p_force THEN 'forced before deadline' END);
    RETURN auction_pkg._result(v_status, p_auction);
END;
$$;


-- ---------------------------------------------------------------------
-- Close every auction whose deadline has passed.
--
-- CONCEPT: PROCEDURE vs FUNCTION. A function always runs inside the
-- caller's transaction. A procedure (CALL ...) may COMMIT in the middle,
-- so each auction is closed in its own short transaction: one failure
-- does not undo the others, and locks are released straight away.
--
--   CALL auction_pkg.close_expired_auctions(NULL);
-- ---------------------------------------------------------------------
CREATE PROCEDURE auction_pkg.close_expired_auctions(INOUT p_closed integer DEFAULT 0)
LANGUAGE plpgsql AS $$
DECLARE
    r   record;
    res auction_pkg.bid_result;
BEGIN
    p_closed := 0;
    FOR r IN SELECT id FROM auctions
             WHERE status = 'open' AND ends_at <= clock_timestamp()
             ORDER BY ends_at LOOP
        res := auction_pkg.close_auction(r.id);
        IF res.status IN ('closed', 'closed_no_bids') THEN
            p_closed := p_closed + 1;
        END IF;
        COMMIT;
    END LOOP;
END;
$$;
