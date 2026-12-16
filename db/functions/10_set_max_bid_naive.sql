-- =====================================================================
-- 10_set_max_bid_naive.sql : UNSAFE proxy bidding, kept on purpose
-- =====================================================================
-- The lab's "proxy-bid race": two bidders store their maximum on the
-- same auction at the same instant. Each transaction only sees the
-- proxies that were COMMITTED when it read (MVCC), so each one believes
-- it is the only proxy bidder and makes itself the leader at the
-- minimum price. The last writer wins, even if its maximum is the LOWER
-- one, and both "leading" bids end up equal.
--
-- Bugs, each one deliberate (compare set_max_bid in 05_set_max_bid.sql):
--   1. No row lock: the resolution runs on a stale view of the proxies.
--   2. The result is written blindly over whatever is there now.
--   3. Holds are moved without locking the wallets.
--
-- The safe set_max_bid takes the auction row lock first, so the second
-- transaction waits, then sees BOTH maximums and resolves them in one
-- step: the higher maximum leads at one increment above the other.
-- =====================================================================

CREATE FUNCTION auction_pkg.set_max_bid_naive(p_auction bigint, p_bidder bigint, p_max numeric,
                                              p_delay double precision DEFAULT 0)
RETURNS auction_pkg.bid_result
LANGUAGE plpgsql AS $$
DECLARE
    a          auctions%ROWTYPE;
    v_required numeric;
    v_r_id     bigint;
    v_r_max    numeric;
    v_w_id     bigint;
    v_price    numeric;
    v_old      numeric;
BEGIN
    SELECT * INTO a FROM auctions WHERE id = p_auction;                  -- bug 1: no lock
    IF NOT FOUND OR a.status <> 'open' OR now() >= a.ends_at THEN
        PERFORM auction_pkg._log('set_max_bid_naive', p_auction, p_bidder, p_max, 'auction_closed', NULL);
        RETURN auction_pkg._result('auction_closed', p_auction);
    END IF;
    v_required := COALESCE(a.current_high_bid + a.min_increment, a.start_price);
    IF p_max IS NULL OR p_max < v_required THEN
        PERFORM auction_pkg._log('set_max_bid_naive', p_auction, p_bidder, p_max, 'too_low',
                                 'needs at least ' || v_required);
        RETURN auction_pkg._result('too_low', p_auction);
    END IF;

    INSERT INTO proxy_bids (auction_id, bidder_id, max_amount, created_at, placed_at)
    VALUES (p_auction, p_bidder, p_max, clock_timestamp(), clock_timestamp())
    ON CONFLICT (auction_id, bidder_id) DO UPDATE SET max_amount = EXCLUDED.max_amount,
                                                      placed_at = EXCLUDED.placed_at;

    -- the strongest rival proxy this transaction can SEE (uncommitted ones are invisible)
    SELECT bidder_id, max_amount INTO v_r_id, v_r_max
    FROM proxy_bids WHERE auction_id = p_auction AND bidder_id <> p_bidder
    ORDER BY max_amount DESC, placed_at LIMIT 1;

    PERFORM pg_sleep(p_delay);                                           -- race window

    IF v_r_id IS NULL OR p_max > v_r_max THEN
        v_w_id  := p_bidder;
        v_price := GREATEST(v_required, LEAST(p_max, COALESCE(v_r_max + a.min_increment, v_required)));
    ELSE
        v_w_id  := v_r_id;
        v_price := LEAST(v_r_max, GREATEST(v_required, p_max + a.min_increment));
    END IF;

    -- bug 2 and 3: blind writes based on the stale view
    IF a.current_high_bidder IS NOT NULL THEN
        DELETE FROM holds WHERE user_id = a.current_high_bidder AND auction_id = p_auction RETURNING amount INTO v_old;
        IF FOUND THEN
            UPDATE wallets SET held_amount = held_amount - v_old WHERE user_id = a.current_high_bidder;
        END IF;
    END IF;
    INSERT INTO holds (user_id, auction_id, amount) VALUES (v_w_id, p_auction, v_price)
    ON CONFLICT (user_id, auction_id) DO UPDATE SET amount = EXCLUDED.amount;
    UPDATE wallets SET held_amount = held_amount + v_price WHERE user_id = v_w_id;
    INSERT INTO bids (auction_id, bidder_id, amount, is_auto) VALUES (p_auction, v_w_id, v_price, true);
    UPDATE auctions SET current_high_bid = v_price, current_high_bidder = v_w_id WHERE id = p_auction;

    PERFORM auction_pkg._log('set_max_bid_naive', p_auction, p_bidder, p_max,
                             CASE WHEN v_w_id = p_bidder THEN 'accepted' ELSE 'outbid_by_proxy' END, NULL);
    RETURN auction_pkg._result(CASE WHEN v_w_id = p_bidder THEN 'accepted' ELSE 'outbid_by_proxy' END, p_auction);
END;
$$;
