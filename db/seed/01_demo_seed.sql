-- =====================================================================
-- 01_demo_seed.sql : small, hand-made data set for trying things in psql
-- =====================================================================
-- Deadlines are relative to the moment you rebuild, so the auctions are
-- live right after a rebuild. Bids go through the real procedures, so
-- the audit log and holds are consistent from the start.
--
-- The large Faker data set (10k users, 50k items, 500k bids) for the
-- benchmarks is generated separately (next step).
-- =====================================================================

-- ---------------------------------------------------------------------
-- Category tree
-- ---------------------------------------------------------------------
INSERT INTO categories (name, parent_id) VALUES
    ('Electronics', NULL), ('Vehicles', NULL), ('Collectibles', NULL);

INSERT INTO categories (name, parent_id)
SELECT c.name, p.id
FROM (VALUES ('Phones', 'Electronics'), ('Laptops', 'Electronics'),
             ('Cars', 'Vehicles'), ('Motorbikes', 'Vehicles'),
             ('Coins', 'Collectibles'), ('Stamps', 'Collectibles')) AS c(name, parent)
JOIN categories p ON p.name = c.parent AND p.parent_id IS NULL;

INSERT INTO categories (name, parent_id)
SELECT 'Gaming laptops', id FROM categories WHERE name = 'Laptops';

-- ---------------------------------------------------------------------
-- Users and wallets (ids 1..9 on a fresh database)
-- ---------------------------------------------------------------------
INSERT INTO users (name, email, role) VALUES
    ('Admin',          'admin@example.test',   'admin'),    -- 1
    ('Sara Seller',    'sara@example.test',    'seller'),   -- 2
    ('Omar Seller',    'omar@example.test',    'seller'),   -- 3
    ('Ayesha Bidder',  'ayesha@example.test',  'bidder'),   -- 4
    ('Bilal Bidder',   'bilal@example.test',   'bidder'),   -- 5
    ('Hina Bidder',    'hina@example.test',    'bidder'),   -- 6
    ('Usman Bidder',   'usman@example.test',   'bidder'),   -- 7
    ('Zara Bidder',    'zara@example.test',    'bidder'),   -- 8
    ('Poor Bidder',    'poor@example.test',    'bidder');   -- 9: tiny balance, for insufficient_funds

INSERT INTO wallets (user_id, balance)
SELECT id, CASE email WHEN 'poor@example.test' THEN 50
                      WHEN 'admin@example.test' THEN 0
                      ELSE 5000000 END
FROM users;

-- ---------------------------------------------------------------------
-- Auctions (through create_auction, so each gets its subtype row)
-- ---------------------------------------------------------------------
SELECT auction_pkg.create_auction(
    2, (SELECT id FROM categories WHERE name = 'Phones'), 'electronics',
    'Used smartphone, 128 GB', 20000, 500, clock_timestamp() + interval '2 hours',
    ROW('used', 0.19, '15x7x0.8 cm')::item_details,
    '{"brand":"Generic","model":"X12","warranty_months":3}');                       -- auction 1

SELECT auction_pkg.create_auction(
    2, (SELECT id FROM categories WHERE name = 'Gaming laptops'), 'electronics',
    'Gaming laptop, RTX GPU', 150000, 2000, clock_timestamp() + interval '1 day',
    ROW('refurbished', 2.4, '36x25x2.5 cm')::item_details,
    '{"brand":"Generic","model":"G15","warranty_months":12}');                       -- auction 2

SELECT auction_pkg.create_auction(
    3, (SELECT id FROM categories WHERE name = 'Cars'), 'vehicle',
    '2018 hatchback, 82,000 km', 2500000, 25000, clock_timestamp() + interval '3 days',
    ROW('used', 1050, NULL)::item_details,
    '{"make":"Generic","model":"Hatch","year":2018,"mileage_km":82000,"vin":"DEMO000000000001"}',
    'One owner, full service history');                                                -- auction 3

SELECT auction_pkg.create_auction(
    3, (SELECT id FROM categories WHERE name = 'Coins'), 'collectible',
    'Silver coin, 1947', 5000, 250, clock_timestamp() + interval '10 minutes',
    ROW('very fine', 0.011, '3 cm diameter')::item_details,
    '{"era":"1940s","rarity":"rare","certified":true}');                              -- auction 4

SELECT auction_pkg.create_auction(
    2, (SELECT id FROM categories WHERE name = 'Stamps'), 'collectible',
    'Stamp album, 200 stamps', 3000, 100, clock_timestamp() + interval '5 minutes',
    ROW('good', 1.2, '30x22x3 cm')::item_details,
    '{"era":"1960s-1980s","rarity":"common"}', NULL,
    interval '5 seconds', interval '20 seconds');                                       -- auction 5 (custom anti-sniping)

SELECT auction_pkg.create_auction(
    3, (SELECT id FROM categories WHERE name = 'Motorbikes'), 'vehicle',
    '125cc motorbike', 180000, 5000, clock_timestamp() + interval '1 hour',
    ROW('used', 110, NULL)::item_details,
    '{"make":"Generic","model":"125","year":2021,"mileage_km":15000}');             -- auction 6 (closed below)

-- ---------------------------------------------------------------------
-- Bidding activity through the safe procedures
-- ---------------------------------------------------------------------
SELECT auction_pkg.place_bid(1, 4, 20000);      -- Ayesha opens
SELECT auction_pkg.place_bid(1, 5, 21000);      -- Bilal outbids
SELECT auction_pkg.set_max_bid(1, 6, 25000);    -- Hina sets a proxy max: leads at 21500
SELECT auction_pkg.place_bid(1, 4, 23000);      -- Ayesha bids; Hina's proxy answers at 23500

SELECT auction_pkg.set_max_bid(4, 7, 8000);     -- Usman proxy on the coin: leads at 5000
SELECT auction_pkg.set_max_bid(4, 8, 7000);     -- Zara proxy: Usman's proxy answers at 7250

SELECT auction_pkg.place_bid(3, 5, 2500000);    -- Bilal on the car
SELECT auction_pkg.place_bid(2, 9, 150000);     -- Poor bidder: insufficient_funds (logged)
SELECT auction_pkg.place_bid(2, 4, 100);        -- too_low (logged)

SELECT auction_pkg.place_bid(6, 7, 180000);     -- Usman on the motorbike
SELECT auction_pkg.place_bid(6, 8, 190000);     -- Zara outbids
SELECT auction_pkg.close_auction(6, true);      -- seller closes early (forced): Zara wins and pays
