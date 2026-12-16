-- =====================================================================
-- 03_notify.sql : push live events to the backend with LISTEN / NOTIFY
-- =====================================================================
-- CONCEPT: NOTIFY sends a small message on a named channel to every
-- connection that ran LISTEN on it. The message is delivered only when
-- the sending transaction COMMITS, and dropped if it rolls back. So the
-- live feed never shows a bid that did not really happen, and the
-- backend does not need to poll the tables.
--
-- The backend keeps one connection on LISTEN auction_events and forwards
-- each message to the browsers over Server-Sent Events.
-- Payload limit is 8000 bytes, so only a few fields are sent.
-- =====================================================================

CREATE FUNCTION auction_pkg.trg_notify_auction() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND NEW.current_high_bid IS NOT DISTINCT FROM OLD.current_high_bid
       AND NEW.current_high_bidder IS NOT DISTINCT FROM OLD.current_high_bidder
       AND NEW.ends_at = OLD.ends_at
       AND NEW.status = OLD.status THEN
        RETURN NULL;                   -- nothing a viewer would see changed
    END IF;
    PERFORM pg_notify('auction_events', json_build_object(
        'type',        CASE WHEN TG_OP = 'INSERT' THEN 'auction_created'
                            WHEN NEW.status <> OLD.status THEN 'auction_' || NEW.status
                            WHEN NEW.ends_at <> OLD.ends_at AND NEW.current_high_bid IS NOT DISTINCT FROM OLD.current_high_bid
                                 THEN 'deadline_extended'
                            ELSE 'new_high_bid' END,
        'auction_id',  NEW.id,
        'high_bid',    NEW.current_high_bid,
        'high_bidder', NEW.current_high_bidder,
        'ends_at',     NEW.ends_at,
        'status',      NEW.status,
        'extensions',  NEW.extension_count,
        'winner_id',   NEW.winner_id,
        'at',          clock_timestamp())::text);
    RETURN NULL;
END;
$$;

CREATE TRIGGER auctions_notify
    AFTER INSERT OR UPDATE ON auctions
    FOR EACH ROW EXECUTE FUNCTION auction_pkg.trg_notify_auction();
