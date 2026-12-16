-- =====================================================================
-- 03_place_bid_naive.sql : the UNSAFE version, kept on purpose
-- =====================================================================
-- This is how a first attempt usually looks: read, check, then write.
-- It works with one user. Under concurrency it breaks, and the lab uses
-- it to reproduce each failure. DO NOT call it from the real backend.
--
-- Bugs, each one deliberate:
--   1. No row lock: two bidders both read high = 500, both pass the
--      check, and the LAST writer wins even if its bid is lower
--      (lost update).
--   2. Deadline checked with now(), which is frozen at transaction
--      start, and before any lock: a bid can slip in after the close.
--   3. Balance checked without locking the wallet: two bids on two
--      auctions can each pass the same free-balance check (write skew).
--   4. Wallets updated in "bidder first, old leader second" order, which
--      differs between transactions: deadlocks are possible.
--   5. Anti-sniping adds extend_by to the stored deadline instead of
--      moving it to bid time + extend_by: two late bids add 60 s
--      (double extension).
--   6. No proxy resolution.
-- Everything else (increment, funds, leader cannot outbid themselves) is
-- checked like in the safe version, so that only concurrency breaks it.
--
-- p_delay (seconds) widens the gap between read and write so races
-- happen reliably in the lab, e.g. place_bid_naive(1, 5, 600, 0.05).
-- =====================================================================

CREATE FUNCTION auction_pkg.place_bid_naive(p_auction bigint, p_bidder bigint, p_amount numeric,
                                            p_delay double precision DEFAULT 0)
RETURNS auction_pkg.bid_result
LANGUAGE plpgsql AS $$
DECLARE
    v_high    numeric;
    v_leader  bigint;
    v_inc     numeric;
    v_start   numeric;
    v_ends    timestamptz;
    v_status  auction_status;
    v_free    numeric;
    v_old     numeric;
    v_extend  boolean;
    v_window  interval;
BEGIN
    -- 1. READ, no lock
    SELECT current_high_bid, current_high_bidder, min_increment, start_price, ends_at, status, snipe_window
    INTO v_high, v_leader, v_inc, v_start, v_ends, v_status, v_window
    FROM auctions WHERE id = p_auction;

    IF NOT FOUND THEN
        PERFORM auction_pkg._log('place_bid_naive', p_auction, p_bidder, p_amount, 'auction_not_found', NULL);
        RETURN auction_pkg._result('auction_not_found', p_auction);
    END IF;
    IF v_status <> 'open' OR now() >= v_ends THEN                       -- bug 2
        PERFORM auction_pkg._log('place_bid_naive', p_auction, p_bidder, p_amount, 'auction_closed', NULL);
        RETURN auction_pkg._result('auction_closed', p_auction);
    END IF;
    IF v_leader = p_bidder THEN       -- same rule as the safe version: not a concurrency bug
        PERFORM auction_pkg._log('place_bid_naive', p_auction, p_bidder, p_amount, 'already_leading', NULL);
        RETURN auction_pkg._result('already_leading', p_auction);
    END IF;
    IF p_amount < COALESCE(v_high + v_inc, v_start) THEN
        PERFORM auction_pkg._log('place_bid_naive', p_auction, p_bidder, p_amount, 'too_low',
                                 'needs at least ' || COALESCE(v_high + v_inc, v_start));
        RETURN auction_pkg._result('too_low', p_auction);
    END IF;

    SELECT balance - held_amount INTO v_free FROM wallets WHERE user_id = p_bidder;   -- bug 3
    IF v_free IS NULL OR p_amount > v_free THEN
        PERFORM auction_pkg._log('place_bid_naive', p_auction, p_bidder, p_amount, 'insufficient_funds', NULL);
        RETURN auction_pkg._result('insufficient_funds', p_auction);
    END IF;

    -- 2. RACE WINDOW: other transactions run here
    PERFORM pg_sleep(p_delay);

    -- 3. WRITE, based on what we read earlier
    UPDATE wallets SET held_amount = held_amount + p_amount WHERE user_id = p_bidder;   -- bug 4
    PERFORM pg_sleep(p_delay / 2);   -- lab only: hold the first wallet lock a little longer
    INSERT INTO holds (user_id, auction_id, amount) VALUES (p_bidder, p_auction, p_amount)
    ON CONFLICT (user_id, auction_id) DO UPDATE SET amount = EXCLUDED.amount;

    IF v_leader IS NOT NULL AND v_leader <> p_bidder THEN
        DELETE FROM holds WHERE user_id = v_leader AND auction_id = p_auction RETURNING amount INTO v_old;
        IF FOUND THEN
            UPDATE wallets SET held_amount = held_amount - v_old WHERE user_id = v_leader;
        END IF;
    END IF;

    INSERT INTO bids (auction_id, bidder_id, amount) VALUES (p_auction, p_bidder, p_amount);

    v_extend := v_ends - now() <= v_window;
    UPDATE auctions
    SET current_high_bid    = p_amount,                                  -- bug 1: blind overwrite
        current_high_bidder = p_bidder,
        ends_at             = CASE WHEN v_extend THEN ends_at + extend_by   -- bug 5
                                   ELSE ends_at END,
        extension_count     = CASE WHEN v_extend THEN extension_count + 1 ELSE extension_count END
    WHERE id = p_auction;

    PERFORM auction_pkg._log('place_bid_naive', p_auction, p_bidder, p_amount, 'accepted', NULL);
    RETURN auction_pkg._result('accepted', p_auction, v_extend);
END;
$$;
