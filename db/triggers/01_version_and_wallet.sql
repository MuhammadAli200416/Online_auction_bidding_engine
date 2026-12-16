-- =====================================================================
-- 01_version_and_wallet.sql : BEFORE UPDATE triggers
-- =====================================================================
-- CONCEPT: a TRIGGER runs a function automatically when a row changes,
-- inside the same transaction. A BEFORE trigger can change NEW (the row
-- about to be written) or raise an error to stop the change. An AFTER
-- trigger sees the final row and is used for side effects like auditing.
-- =====================================================================

-- Every update bumps `version`. The optimistic strategy in the lab uses
-- it:  UPDATE auctions SET ... WHERE id = $1 AND version = $read_version
-- If 0 rows changed, somebody else wrote first: retry.
CREATE FUNCTION auction_pkg.trg_bump_version() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.version := OLD.version + 1;
    RETURN NEW;
END;
$$;

CREATE TRIGGER auctions_bump_version
    BEFORE UPDATE ON auctions
    FOR EACH ROW EXECUTE FUNCTION auction_pkg.trg_bump_version();

-- Wallet consistency: the CHECK constraint already forbids
-- held_amount > balance; this trigger gives a clear message (with the
-- numbers) and bumps the version.
CREATE FUNCTION auction_pkg.trg_wallet_consistency() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.held_amount > NEW.balance THEN
        RAISE EXCEPTION 'wallet % would hold % but only has %',
                        NEW.user_id, NEW.held_amount, NEW.balance
              USING ERRCODE = 'check_violation';
    END IF;
    NEW.version := OLD.version + 1;
    RETURN NEW;
END;
$$;

CREATE TRIGGER wallets_consistency
    BEFORE UPDATE ON wallets
    FOR EACH ROW EXECUTE FUNCTION auction_pkg.trg_wallet_consistency();
