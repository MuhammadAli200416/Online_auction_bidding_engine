-- =====================================================================
-- 02_audit.sql : AFTER triggers that record every row change
-- =====================================================================
-- These rows sit next to the 'place_bid' / 'close_auction' rows that
-- the procedures write themselves, so the audit view shows both the
-- attempt and every row it changed.
--
-- clock_timestamp() (the real time of this statement) is used, not
-- now() (frozen at transaction start), so the order of rows matches
-- the order things really happened.
--
-- For pure write benchmarks these triggers can be switched off with:
--   ALTER TABLE bids DISABLE TRIGGER bids_audit;   (and ENABLE again)
-- =====================================================================

CREATE FUNCTION auction_pkg.trg_audit_row() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_auction bigint;
    v_user    bigint;
    v_amount  numeric(12,2);
BEGIN
    IF TG_TABLE_NAME = 'bids' THEN
        v_auction := NEW.auction_id;  v_user := NEW.bidder_id;           v_amount := NEW.amount;
    ELSIF TG_TABLE_NAME = 'auctions' THEN
        v_auction := NEW.id;          v_user := NEW.current_high_bidder; v_amount := NEW.current_high_bid;
    ELSIF TG_TABLE_NAME = 'wallets' THEN
        v_auction := NULL;            v_user := NEW.user_id;             v_amount := NEW.held_amount;
    END IF;

    INSERT INTO audit_log (auction_id, user_id, action, amount, outcome, details, at)
    VALUES (v_auction, v_user, TG_TABLE_NAME || '.' || lower(TG_OP), v_amount, 'row_change',
            CASE WHEN TG_OP = 'UPDATE'
                 THEN jsonb_build_object('old', to_jsonb(OLD), 'new', to_jsonb(NEW))
                 ELSE jsonb_build_object('new', to_jsonb(NEW)) END,
            clock_timestamp());
    RETURN NULL;   -- return value of an AFTER trigger is ignored
END;
$$;

CREATE TRIGGER bids_audit
    AFTER INSERT ON bids
    FOR EACH ROW EXECUTE FUNCTION auction_pkg.trg_audit_row();

CREATE TRIGGER auctions_audit
    AFTER INSERT OR UPDATE ON auctions
    FOR EACH ROW EXECUTE FUNCTION auction_pkg.trg_audit_row();

CREATE TRIGGER wallets_audit
    AFTER INSERT OR UPDATE ON wallets
    FOR EACH ROW EXECUTE FUNCTION auction_pkg.trg_audit_row();
