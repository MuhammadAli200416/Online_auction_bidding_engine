-- =====================================================================
-- 11_procedures.sql : stored PROCEDURES (called with CALL)
-- =====================================================================
-- CONCEPT: PROCEDURE vs FUNCTION.
--   * A FUNCTION returns a value and is called with SELECT. It always
--     runs inside the caller's transaction.
--   * A PROCEDURE is called with CALL. It returns nothing itself, but it
--     can hand values back through INOUT parameters, and (when it is not
--     called inside an outer BEGIN ... COMMIT block) it may COMMIT or
--     ROLLBACK partway through its work. This is PostgreSQL's equivalent
--     of an Oracle PL/SQL procedure with OUT parameters.
--
-- The procedures below are the CALL-style entry points to the engine.
-- They do NOT copy any bidding rule: each one calls the function that
-- already holds the rule (place_bid, close_auction, ...) and passes the
-- result back through INOUT parameters. So there is still exactly one
-- place where each rule lives.
--
-- The last procedure, sp_deposit_to_all_bidders, also shows what only a
-- procedure can do: it COMMITs after every batch of wallets.
--
-- Examples (psql):
--   CALL auction_pkg.sp_place_bid(1, 5, 25000, NULL, NULL, NULL, NULL);
--   CALL auction_pkg.sp_close_auction(4, NULL, NULL, NULL);
--   CALL auction_pkg.sp_deposit(5, 1000, NULL);
-- Pass NULL for each INOUT parameter; psql prints the values that come
-- back as a one-row result.
-- =====================================================================


-- Register a user with a wallet. Returns the new id in p_user_id.
CREATE PROCEDURE auction_pkg.sp_create_user(
    p_name            text,
    p_email           text,
    p_role            user_role DEFAULT 'bidder',
    p_balance         numeric   DEFAULT 0,
    INOUT p_user_id   bigint    DEFAULT NULL)
LANGUAGE plpgsql AS $$
BEGIN
    p_user_id := auction_pkg.create_user(p_name, p_email, p_role, p_balance);
END;
$$;


-- Add money to a wallet. p_status: ok, invalid_amount, user_not_found.
CREATE PROCEDURE auction_pkg.sp_deposit(
    p_user            bigint,
    p_amount          numeric,
    INOUT p_status    text DEFAULT NULL)
LANGUAGE plpgsql AS $$
BEGIN
    p_status := auction_pkg.deposit(p_user, p_amount);
END;
$$;


-- Take FREE money out of a wallet (balance - held_amount).
-- p_status: ok, invalid_amount, user_not_found, insufficient_funds.
CREATE PROCEDURE auction_pkg.sp_withdraw(
    p_user            bigint,
    p_amount          numeric,
    INOUT p_status    text DEFAULT NULL)
LANGUAGE plpgsql AS $$
BEGIN
    p_status := auction_pkg.withdraw(p_user, p_amount);
END;
$$;


-- Create the item, its subtype row and the auction (all or nothing).
-- Returns the new auction id in p_auction_id. Raises on bad input,
-- like create_auction.
CREATE PROCEDURE auction_pkg.sp_create_auction(
    p_seller             bigint,
    p_category           bigint,
    p_item_type          item_type,
    p_title              text,
    p_start_price        numeric,
    p_min_increment      numeric,
    p_ends_at            timestamptz,
    p_details            item_details DEFAULT NULL,
    p_subtype            jsonb        DEFAULT '{}'::jsonb,
    INOUT p_auction_id   bigint       DEFAULT NULL)
LANGUAGE plpgsql AS $$
BEGIN
    p_auction_id := auction_pkg.create_auction(p_seller, p_category, p_item_type, p_title,
                                               p_start_price, p_min_increment, p_ends_at,
                                               p_details, p_subtype);
END;
$$;


-- Place one bid with the SAFE rules (row lock, clock_timestamp deadline,
-- wallet lock order, hold transfer, proxy resolution, anti-sniping).
-- Every outcome comes back through the INOUT parameters.
CREATE PROCEDURE auction_pkg.sp_place_bid(
    p_auction            bigint,
    p_bidder             bigint,
    p_amount             numeric,
    INOUT p_status       text        DEFAULT NULL,
    INOUT p_high_bid     numeric     DEFAULT NULL,
    INOUT p_high_bidder  bigint      DEFAULT NULL,
    INOUT p_ends_at      timestamptz DEFAULT NULL)
LANGUAGE plpgsql AS $$
DECLARE
    r auction_pkg.bid_result;
BEGIN
    r := auction_pkg.place_bid(p_auction, p_bidder, p_amount);
    p_status      := r.status;
    p_high_bid    := r.high_bid;
    p_high_bidder := r.high_bidder;
    p_ends_at     := r.ends_at;
END;
$$;


-- Store a proxy (automatic) maximum and resolve the proxies in one step.
CREATE PROCEDURE auction_pkg.sp_set_max_bid(
    p_auction            bigint,
    p_bidder             bigint,
    p_max                numeric,
    INOUT p_status       text    DEFAULT NULL,
    INOUT p_high_bid     numeric DEFAULT NULL,
    INOUT p_high_bidder  bigint  DEFAULT NULL)
LANGUAGE plpgsql AS $$
DECLARE
    r auction_pkg.bid_result;
BEGIN
    r := auction_pkg.set_max_bid(p_auction, p_bidder, p_max);
    p_status      := r.status;
    p_high_bid    := r.high_bid;
    p_high_bidder := r.high_bidder;
END;
$$;


-- Close one auction: single winner, settle funds, release other holds.
-- p_status: closed, closed_no_bids, not_ended, already_closed,
-- auction_not_found, settlement_failed.
CREATE PROCEDURE auction_pkg.sp_close_auction(
    p_auction            bigint,
    INOUT p_status       text    DEFAULT NULL,
    INOUT p_winner       bigint  DEFAULT NULL,
    INOUT p_final_price  numeric DEFAULT NULL)
LANGUAGE plpgsql AS $$
DECLARE
    r auction_pkg.bid_result;
BEGIN
    r := auction_pkg.close_auction(p_auction);
    p_status      := r.status;
    p_winner      := NULL;     -- INOUT: clear whatever the caller passed in
    p_final_price := NULL;
    IF r.status = 'closed' THEN
        p_winner      := r.high_bidder;
        p_final_price := r.high_bid;
    END IF;
END;
$$;


-- ---------------------------------------------------------------------
-- Give every bidder the same deposit (for example a starting allowance
-- before a lab run), committing after every p_batch_size wallets.
--
-- CONCEPT: TRANSACTION CONTROL IN A PROCEDURE. A function cannot COMMIT,
-- so one function call over 10,000 wallets is one long transaction that
-- keeps every wallet row locked until the end and blocks bidders. Here
-- each batch commits on its own: locks are released straight away, and
-- a failure later on keeps the batches already done. Must be called on
-- its own (not inside BEGIN ... COMMIT), or the COMMIT is refused.
--
--   CALL auction_pkg.sp_deposit_to_all_bidders(500, 1000, NULL);
-- ---------------------------------------------------------------------
CREATE PROCEDURE auction_pkg.sp_deposit_to_all_bidders(
    p_amount             numeric,
    p_batch_size         integer DEFAULT 1000,
    INOUT p_credited     integer DEFAULT 0)
LANGUAGE plpgsql AS $$
DECLARE
    r        record;
    v_batch  integer := 0;
BEGIN
    IF p_amount IS NULL OR p_amount <= 0 THEN
        RAISE EXCEPTION 'deposit amount must be positive' USING ERRCODE = 'check_violation';
    END IF;
    IF p_batch_size IS NULL OR p_batch_size < 1 THEN
        RAISE EXCEPTION 'batch size must be at least 1' USING ERRCODE = 'check_violation';
    END IF;
    p_credited := 0;
    FOR r IN SELECT id FROM users WHERE role = 'bidder' ORDER BY id LOOP
        IF auction_pkg.deposit(r.id, p_amount) = 'ok' THEN
            p_credited := p_credited + 1;
            v_batch    := v_batch + 1;
        END IF;
        IF v_batch >= p_batch_size THEN
            COMMIT;            -- end this batch's transaction, release its locks
            v_batch := 0;
        END IF;
    END LOOP;
END;
$$;
