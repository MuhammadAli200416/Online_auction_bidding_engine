-- =====================================================================
-- 02_create_auction.sql
-- =====================================================================
-- Inserts the base item, its subtype row and the auction, all in one
-- transaction: if any part fails, none of it is kept (atomicity).
--
-- p_subtype holds the subtype columns as JSON, for example
--   '{"make":"Toyota","model":"Corolla","year":2018,"mileage_km":82000}'
--
-- Unlike place_bid this RAISES on bad input: it is not on the hot path
-- and the seller should see the error directly.
-- =====================================================================

CREATE FUNCTION auction_pkg.create_auction(
    p_seller          bigint,
    p_category        bigint,
    p_item_type       item_type,
    p_title           text,
    p_start_price     numeric,
    p_min_increment   numeric,
    p_ends_at         timestamptz,
    p_details         item_details DEFAULT NULL,
    p_subtype         jsonb        DEFAULT '{}'::jsonb,
    p_description     text         DEFAULT NULL,
    p_snipe_window    interval     DEFAULT interval '10 seconds',
    p_extend_by       interval     DEFAULT interval '30 seconds'
) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE
    v_role    user_role;
    v_item    bigint;
    v_auction bigint;
BEGIN
    SELECT role INTO v_role FROM users WHERE id = p_seller;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'seller % does not exist', p_seller USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF v_role NOT IN ('seller', 'admin') THEN
        RAISE EXCEPTION 'user % is a %, not a seller', p_seller, v_role USING ERRCODE = 'check_violation';
    END IF;
    IF p_ends_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'closing time % is in the past', p_ends_at USING ERRCODE = 'check_violation';
    END IF;
    IF p_start_price IS NULL OR p_start_price <= 0 OR p_min_increment IS NULL OR p_min_increment <= 0 THEN
        RAISE EXCEPTION 'start price and increment must be positive' USING ERRCODE = 'check_violation';
    END IF;

    INSERT INTO items (seller_id, category_id, item_type, title, description, details)
    VALUES (p_seller, p_category, p_item_type, p_title, p_description, p_details)
    RETURNING id INTO v_item;

    -- one row in the matching subtype table
    CASE p_item_type
        WHEN 'electronics' THEN
            INSERT INTO electronics_items (item_id, brand, model, warranty_months)
            VALUES (v_item, p_subtype->>'brand', p_subtype->>'model',
                    (p_subtype->>'warranty_months')::integer);
        WHEN 'vehicle' THEN
            INSERT INTO vehicle_items (item_id, make, model, year, mileage_km, vin)
            VALUES (v_item, p_subtype->>'make', p_subtype->>'model', (p_subtype->>'year')::integer,
                    (p_subtype->>'mileage_km')::integer, p_subtype->>'vin');
        WHEN 'collectible' THEN
            INSERT INTO collectible_items (item_id, era, rarity, certified)
            VALUES (v_item, p_subtype->>'era', p_subtype->>'rarity',
                    COALESCE((p_subtype->>'certified')::boolean, false));
    END CASE;

    INSERT INTO auctions (item_id, start_price, min_increment, ends_at, snipe_window, extend_by)
    VALUES (v_item, p_start_price, p_min_increment, p_ends_at, p_snipe_window, p_extend_by)
    RETURNING id INTO v_auction;

    PERFORM auction_pkg._log('create_auction', v_auction, p_seller, p_start_price, 'created', NULL,
                             jsonb_build_object('item_id', v_item, 'ends_at', p_ends_at));
    RETURN v_auction;
END;
$$;
