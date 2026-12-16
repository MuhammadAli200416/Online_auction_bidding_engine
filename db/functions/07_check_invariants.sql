-- =====================================================================
-- 07_check_invariants.sql : anomaly detector
-- =====================================================================
-- Rules that must ALWAYS hold. The safe procedures keep them; the
-- naive place_bid breaks them under concurrency. The lab runs this
-- after each simulation: zero rows = no anomalies.
--
--   SELECT * FROM auction_pkg.check_invariants();
-- =====================================================================

CREATE FUNCTION auction_pkg.check_invariants()
RETURNS TABLE (invariant text, auction_id bigint, user_id bigint, detail text)
LANGUAGE sql STABLE AS $$
    -- lost update: the stored high bid is not the highest accepted bid
    SELECT 'high_bid_is_max_bid', a.id, a.current_high_bidder,
           'stored ' || a.current_high_bid || ', highest bid ' || m.max_amount
    FROM auctions a
    JOIN (SELECT b.auction_id, max(b.amount) AS max_amount FROM bids b GROUP BY b.auction_id) m
      ON m.auction_id = a.id
    WHERE a.current_high_bid IS DISTINCT FROM m.max_amount

    UNION ALL
    -- wrong winner: winner is not the bidder of the highest bid
    SELECT 'winner_has_highest_bid', a.id, a.winner_id,
           'winner ' || a.winner_id || ', highest bidder ' || top.bidder_id
    FROM auctions a
    JOIN LATERAL (SELECT b.bidder_id FROM bids b WHERE b.auction_id = a.id
                  ORDER BY b.amount DESC, b.id LIMIT 1) top ON true
    WHERE a.status = 'closed' AND a.winner_id IS DISTINCT FROM top.bidder_id

    UNION ALL
    -- late bid: accepted after the deadline or after the close
    SELECT 'no_bid_after_close', b.auction_id, b.bidder_id,
           'bid ' || b.id || ' at ' || b.created_at || ', ends_at ' || a.ends_at
    FROM bids b JOIN auctions a ON a.id = b.auction_id
    WHERE b.created_at >= a.ends_at OR b.created_at > a.closed_at

    UNION ALL
    -- bids must strictly increase per auction, in the order they were stored
    SELECT 'bids_strictly_increasing', x.auction_id, x.bidder_id,
           'bid ' || x.id || ' = ' || x.amount || ' after ' || x.prev_amount
    FROM (SELECT b.*, lag(b.amount) OVER (PARTITION BY b.auction_id ORDER BY b.id) AS prev_amount
          FROM bids b) x
    WHERE x.amount <= x.prev_amount

    UNION ALL
    -- wallet: held_amount equals the sum of that user's holds
    SELECT 'held_equals_sum_of_holds', NULL, w.user_id,
           'held ' || w.held_amount || ', holds ' || COALESCE(h.total, 0)
    FROM wallets w
    LEFT JOIN (SELECT h.user_id, sum(h.amount) AS total FROM holds h GROUP BY h.user_id) h
      ON h.user_id = w.user_id
    WHERE w.held_amount <> COALESCE(h.total, 0)

    UNION ALL
    -- holds: only the leader of an OPEN auction holds money, exactly the high bid
    SELECT 'hold_matches_leader', h.auction_id, h.user_id,
           'hold ' || h.amount || ' by ' || h.user_id || ', leader ' || COALESCE(a.current_high_bidder::text, '-')
           || ' at ' || COALESCE(a.current_high_bid::text, '-') || ', status ' || a.status
    FROM holds h JOIN auctions a ON a.id = h.auction_id
    WHERE a.status <> 'open' OR h.user_id <> a.current_high_bidder OR h.amount <> a.current_high_bid

    UNION ALL
    -- and every open auction with a leader has that hold
    SELECT 'leader_has_hold', a.id, a.current_high_bidder, 'no hold for the leader'
    FROM auctions a
    WHERE a.status = 'open' AND a.current_high_bidder IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM holds h
                      WHERE h.auction_id = a.id AND h.user_id = a.current_high_bidder)

    UNION ALL
    -- anti-sniping: an extension moves the deadline to (bid time + extend_by),
    -- so it can never be further than that from the last bid. Two late bids
    -- that each ADD extend_by (the naive version) break this ("stacking").
    -- 1 second of slack for the time between the bid row and the update.
    SELECT 'deadline_not_stacked', a.id, NULL::bigint,
           'ends_at ' || a.ends_at || ' is ' || (a.ends_at - lb.last_bid) || ' after the last bid, extend_by '
           || a.extend_by || ', ' || a.extension_count || ' extensions'
    FROM auctions a
    JOIN LATERAL (SELECT max(b.created_at) AS last_bid FROM bids b WHERE b.auction_id = a.id) lb ON true
    WHERE a.extension_count > 0
      AND a.ends_at > lb.last_bid + a.extend_by + interval '1 second';
$$;
