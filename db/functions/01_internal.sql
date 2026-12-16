-- =====================================================================
-- 01_internal.sql : helper functions used by the public procedures
-- =====================================================================
-- Names starting with "_" are internal: the backend never calls them.
-- Every helper that changes data ASSUMES the caller already holds the
-- auction row lock and the wallet locks. They are only safe inside
-- place_bid / set_max_bid / close_auction.
-- =====================================================================

-- Write one audit row for a procedure call (accepted or rejected).
CREATE FUNCTION auction_pkg._log(p_action text, p_auction bigint, p_user bigint,
                                 p_amount numeric, p_outcome text, p_reason text,
                                 p_details jsonb DEFAULT NULL)
RETURNS void LANGUAGE sql AS $$
    INSERT INTO audit_log (auction_id, user_id, action, amount, outcome, reason, details, at)
    VALUES (p_auction, p_user, p_action, p_amount, p_outcome, p_reason, p_details, clock_timestamp());
$$;


-- Build the value returned to the backend from the auction row as it is now.
CREATE FUNCTION auction_pkg._result(p_status text, p_auction bigint, p_extended boolean DEFAULT false)
RETURNS auction_pkg.bid_result LANGUAGE sql AS $$
    SELECT ROW(p_status, p_auction, a.current_high_bid, a.current_high_bidder,
               a.ends_at, p_extended)::auction_pkg.bid_result
    FROM (SELECT 1) AS one
    LEFT JOIN auctions a ON a.id = p_auction;
$$;


-- ---------------------------------------------------------------------
-- Lock, in ONE fixed order (lowest user id first), the wallet of every
-- user an operation on this auction may touch: the extra users passed
-- in, the current leader, everyone holding money on it, and every proxy
-- bidder on it.
--
-- CONCEPT: DEADLOCK. If T1 locks wallet 3 then wants 7 while T2 holds 7
-- and wants 3, both wait forever; Postgres detects it and kills one.
-- If every transaction locks in the same order, that cycle cannot form.
-- In the plan, the LockRows step sits above the Sort, so the ORDER BY
-- below is the order the rows are locked in.
-- ---------------------------------------------------------------------
CREATE FUNCTION auction_pkg._lock_auction_wallets(p_auction bigint, p_extra bigint[])
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1
    FROM wallets w
    WHERE w.user_id IN (
            SELECT unnest(p_extra)
            UNION SELECT current_high_bidder FROM auctions   WHERE id = p_auction
            UNION SELECT user_id             FROM holds      WHERE auction_id = p_auction
            UNION SELECT bidder_id           FROM proxy_bids WHERE auction_id = p_auction)
    ORDER BY w.user_id
    FOR UPDATE;
END;
$$;


-- Money a user can put on this auction right now: their free balance,
-- plus what they already hold on THIS auction (raising releases it).
CREATE FUNCTION auction_pkg._available(p_user bigint, p_auction bigint)
RETURNS numeric LANGUAGE sql STABLE AS $$
    SELECT w.balance - w.held_amount
           + COALESCE((SELECT h.amount FROM holds h
                       WHERE h.user_id = p_user AND h.auction_id = p_auction), 0)
    FROM wallets w WHERE w.user_id = p_user;
$$;


-- ---------------------------------------------------------------------
-- Make p_bidder the leader at p_amount:
--   release the old hold(s) on this auction, hold the new amount,
--   record the bid, update the auction row.
-- ---------------------------------------------------------------------
CREATE FUNCTION auction_pkg._set_leader(p_auction bigint, p_bidder bigint, p_amount numeric,
                                        p_is_auto boolean, p_at timestamptz)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    r record;
BEGIN
    -- release (normally exactly one hold: the old leader's)
    FOR r IN DELETE FROM holds WHERE auction_id = p_auction RETURNING user_id, amount LOOP
        UPDATE wallets SET held_amount = held_amount - r.amount WHERE user_id = r.user_id;
    END LOOP;

    -- hold the new leading amount
    INSERT INTO holds (user_id, auction_id, amount, created_at) VALUES (p_bidder, p_auction, p_amount, p_at);
    UPDATE wallets SET held_amount = held_amount + p_amount WHERE user_id = p_bidder;

    INSERT INTO bids (auction_id, bidder_id, amount, is_auto, created_at)
    VALUES (p_auction, p_bidder, p_amount, p_is_auto, p_at);

    UPDATE auctions
    SET current_high_bid = p_amount, current_high_bidder = p_bidder
    WHERE id = p_auction;
END;
$$;


-- ---------------------------------------------------------------------
-- Proxy resolution in ONE step (no trigger ping-pong).
--
-- Every proxy bidder (and the current leader) gets a "strength": the
-- most they can bid = least(their max, money available to them).
-- The strongest wins (ties: earliest placed_at), and pays one increment
-- above the runner-up, capped at their own strength. After this one
-- step nobody else can beat the leader, so it never needs to loop.
--
-- Returns 1 if an automatic bid was placed, else 0.
-- ---------------------------------------------------------------------
CREATE FUNCTION auction_pkg._resolve_proxies(p_auction bigint, p_at timestamptz)
RETURNS integer LANGUAGE plpgsql AS $$
DECLARE
    a          auctions%ROWTYPE;
    v_required numeric;            -- smallest valid bid for a challenger
    v_w_id     bigint;             -- strongest contender
    v_w_str    numeric;
    v_r_id     bigint;             -- runner-up
    v_r_str    numeric;
    v_price    numeric;
BEGIN
    SELECT * INTO a FROM auctions WHERE id = p_auction;
    v_required := COALESCE(a.current_high_bid + a.min_increment, a.start_price);

    WITH contenders AS (
        -- proxy bidders (the leader's strength is at least the current price)
        SELECT p.bidder_id,
               CASE WHEN p.bidder_id = a.current_high_bidder
                    THEN GREATEST(LEAST(p.max_amount, auction_pkg._available(p.bidder_id, p_auction)),
                                  a.current_high_bid)
                    ELSE LEAST(p.max_amount, auction_pkg._available(p.bidder_id, p_auction)) END AS strength,
               p.placed_at
        FROM proxy_bids p
        WHERE p.auction_id = p_auction
        UNION ALL
        -- current leader without a proxy: strength = current price, time = their leading bid
        SELECT a.current_high_bidder, a.current_high_bid,
               (SELECT max(b.created_at) FROM bids b
                WHERE b.auction_id = p_auction AND b.bidder_id = a.current_high_bidder)
        WHERE a.current_high_bidder IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM proxy_bids p
                          WHERE p.auction_id = p_auction AND p.bidder_id = a.current_high_bidder)
    ),
    ranked AS (
        SELECT c.*, row_number() OVER (ORDER BY strength DESC, placed_at ASC, bidder_id) AS rn
        FROM contenders c
        -- a challenger who cannot afford a valid bid is not in the race
        WHERE c.bidder_id IS NOT DISTINCT FROM a.current_high_bidder OR c.strength >= v_required
    )
    SELECT max(bidder_id) FILTER (WHERE rn = 1), max(strength) FILTER (WHERE rn = 1),
           max(bidder_id) FILTER (WHERE rn = 2), max(strength) FILTER (WHERE rn = 2)
    INTO v_w_id, v_w_str, v_r_id, v_r_str
    FROM ranked WHERE rn <= 2;

    IF v_w_id IS NULL THEN
        RETURN 0;                                  -- nobody can bid
    END IF;

    IF v_w_id IS NOT DISTINCT FROM a.current_high_bidder THEN
        -- the leader stays; raise them only if a challenger forces it
        IF v_r_id IS NULL THEN
            RETURN 0;
        END IF;
        v_price := LEAST(v_w_str, v_r_str + a.min_increment);
        IF v_price <= a.current_high_bid THEN
            RETURN 0;
        END IF;
    ELSE
        -- a new leader: one increment over the runner-up, at least the minimum valid bid
        v_price := LEAST(v_w_str,
                         GREATEST(v_required, COALESCE(v_r_str + a.min_increment, v_required)));
    END IF;

    PERFORM auction_pkg._set_leader(p_auction, v_w_id, v_price, true, p_at);
    RETURN 1;
END;
$$;


-- ---------------------------------------------------------------------
-- Anti-sniping. Called after an accepted bid, still under the row lock.
--
-- Rule: if the bid came in the last `snipe_window` (default 10 s), the
-- deadline becomes  greatest(ends_at, bid time + extend_by)  (default
-- 30 s). No cap on the number of extensions: each one needs a bid that
-- beats the current price, so the auction ends once bidding stops.
--
-- Why simultaneous late bids cannot stack: the row lock makes them run
-- one after another, and greatest(...) never adds to the old deadline;
-- it only moves it to "30 s after the latest bid". Two bids 5 ms apart
-- give a deadline 30 s after the second one, not 60 s.
-- The naive version does  ends_at = ends_at + 30 s  instead: that stacks.
-- ---------------------------------------------------------------------
CREATE FUNCTION auction_pkg._maybe_extend(p_auction bigint, p_bid_at timestamptz)
RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
    UPDATE auctions
    SET ends_at = GREATEST(ends_at, p_bid_at + extend_by),
        extension_count = extension_count + 1
    WHERE id = p_auction
      AND status = 'open'
      AND ends_at - p_bid_at <= snipe_window
      AND p_bid_at + extend_by > ends_at;
    RETURN FOUND;
END;
$$;
