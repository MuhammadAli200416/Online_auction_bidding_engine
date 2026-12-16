-- =====================================================================
-- 08_users_wallets.sql : user registration, deposits and withdrawals
-- =====================================================================
-- Same pattern as the bid procedures: lock the row you are about to
-- change, check the rule against the locked values, return a status
-- code, and write an audit row.
--
-- The withdraw rule lives here, not in Python: a user may only take out
-- FREE money (balance - held_amount). The wallet row lock makes this
-- safe against a bid that is reserving money at the same moment.
-- =====================================================================

CREATE FUNCTION auction_pkg.create_user(p_name text, p_email text,
                                        p_role user_role DEFAULT 'bidder',
                                        p_balance numeric DEFAULT 0)
RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE
    v_id bigint;
BEGIN
    IF p_balance IS NULL OR p_balance < 0 THEN
        RAISE EXCEPTION 'opening balance must be zero or more' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO users (name, email, role) VALUES (p_name, lower(p_email), p_role) RETURNING id INTO v_id;
    INSERT INTO wallets (user_id, balance) VALUES (v_id, p_balance);
    PERFORM auction_pkg._log('create_user', NULL, v_id, p_balance, 'created', NULL);
    RETURN v_id;
END;
$$;


-- Status codes: ok, invalid_amount, user_not_found, insufficient_funds
CREATE FUNCTION auction_pkg.deposit(p_user bigint, p_amount numeric)
RETURNS text
LANGUAGE plpgsql AS $$
BEGIN
    IF p_amount IS NULL OR p_amount <= 0 THEN
        PERFORM auction_pkg._log('deposit', NULL, p_user, p_amount, 'invalid_amount', NULL);
        RETURN 'invalid_amount';
    END IF;
    -- a relative UPDATE takes the row lock itself; no separate SELECT needed
    UPDATE wallets SET balance = balance + p_amount WHERE user_id = p_user;
    IF NOT FOUND THEN
        PERFORM auction_pkg._log('deposit', NULL, p_user, p_amount, 'user_not_found', NULL);
        RETURN 'user_not_found';
    END IF;
    PERFORM auction_pkg._log('deposit', NULL, p_user, p_amount, 'ok', NULL);
    RETURN 'ok';
END;
$$;


CREATE FUNCTION auction_pkg.withdraw(p_user bigint, p_amount numeric)
RETURNS text
LANGUAGE plpgsql AS $$
DECLARE
    w wallets%ROWTYPE;
BEGIN
    IF p_amount IS NULL OR p_amount <= 0 THEN
        PERFORM auction_pkg._log('withdraw', NULL, p_user, p_amount, 'invalid_amount', NULL);
        RETURN 'invalid_amount';
    END IF;
    SELECT * INTO w FROM wallets WHERE user_id = p_user FOR UPDATE;
    IF NOT FOUND THEN
        PERFORM auction_pkg._log('withdraw', NULL, p_user, p_amount, 'user_not_found', NULL);
        RETURN 'user_not_found';
    END IF;
    IF p_amount > w.balance - w.held_amount THEN
        PERFORM auction_pkg._log('withdraw', NULL, p_user, p_amount, 'insufficient_funds',
                                 'free ' || (w.balance - w.held_amount));
        RETURN 'insufficient_funds';
    END IF;
    UPDATE wallets SET balance = balance - p_amount WHERE user_id = p_user;
    PERFORM auction_pkg._log('withdraw', NULL, p_user, p_amount, 'ok', NULL);
    RETURN 'ok';
END;
$$;
