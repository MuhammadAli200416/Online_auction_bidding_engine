# Indexing and query-processing results

Generated 2026-12-16 04:50 by `python lab/query_lab.py` on PostgreSQL 16.15. Data: 476,290 bids (4,231 pages), 50,006 auctions, 50,006 items. Times are the median of 5 runs, from a warm cache. Pages = 8 KB buffers touched (hit + read), which does not depend on caching.

## 1. Key queries without and with their index

| Query | Index | Without: plan | ms | pages | With: plan | ms | pages | Faster |
| --- | --- | --- | ---: | ---: | --- | ---: | ---: | ---: |
| Top bids for an auction | `bids_auction_amount_idx` | Limit → Seq Scan | 13.586 | 4,303 | Limit → Index Scan (bids_auction_amount_idx) | 0.011 | 11 | 1235.1× |
| Auctions ending soon | `auctions_open_ends_at_idx` | Limit → Seq Scan | 3.798 | 1,110 | Limit → Index Scan (auctions_open_ends_at_idx) | 0.017 | 21 | 223.4× |
| A user's bid history | `bids_bidder_time_idx` | Limit → Seq Scan | 12.139 | 4,305 | Limit → Sort → Bitmap Heap Scan → Bitmap Index Scan (bids_bidder_time_idx) | 0.071 | 78 | 171.0× |
| Audit log for one auction | `audit_log_auction_at_idx` | Gather Merge → Seq Scan | 11.725 | 4,078 | Sort → Bitmap Heap Scan → Bitmap Index Scan (audit_log_auction_at_idx) | 0.053 | 17 | 221.2× |

Partial index: `auctions(ends_at) WHERE status = 'open'` is 168 KB; the same index on all auctions would be 1,080 KB. It only holds open auctions, so it stays small as auctions close.

<details><summary>Plans: Top bids for an auction</summary>

```sql
SELECT bidder_id, amount FROM bids WHERE auction_id = %s ORDER BY amount DESC LIMIT 10
```

Without index:
```
Limit  (cost=7711.80..7712.97 rows=10 width=16) (actual time=10.528..13.792 rows=10 loops=1)
  Buffers: shared hit=680 read=3623
  ->  Gather Merge  (cost=7711.80..7713.43 rows=14 width=16) (actual time=10.527..13.789 rows=10 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=680 read=3623
        ->  Sort  (cost=6711.78..6711.79 rows=7 width=16) (actual time=8.633..8.634 rows=7 loops=3)
              Sort Key: amount DESC
              Sort Method: top-N heapsort  Memory: 26kB
              Buffers: shared hit=680 read=3623
              Worker 0:  Sort Method: top-N heapsort  Memory: 26kB
              Worker 1:  Sort Method: top-N heapsort  Memory: 26kB
              ->  Parallel Seq Scan on bids  (cost=0.00..6711.68 rows=7 width=16) (actual time=4.027..8.556 rows=38 loops=3)
                    Filter: (auction_id = '10272'::smallint)
                    Rows Removed by Filter: 158726
                    Buffers: shared hit=608 read=3623
Planning Time: 0.062 ms
Execution Time: 14.300 ms
```
With index:
```
Limit  (cost=0.42..43.09 rows=10 width=16) (actual time=0.004..0.007 rows=10 loops=1)
  Buffers: shared hit=11
  ->  Index Scan using bids_auction_amount_idx on bids  (cost=0.42..68.70 rows=16 width=16) (actual time=0.003..0.006 rows=10 loops=1)
        Index Cond: (auction_id = '10272'::smallint)
        Buffers: shared hit=11
Planning Time: 0.015 ms
Execution Time: 0.010 ms
```
</details>

<details><summary>Plans: Auctions ending soon</summary>

```sql
SELECT id, ends_at FROM auctions WHERE status = 'open' AND ends_at < now() + interval '2 hours' ORDER BY ends_at LIMIT 20
```

Without index:
```
Limit  (cost=2228.37..2228.42 rows=20 width=16) (actual time=3.323..3.326 rows=20 loops=1)
  Buffers: shared hit=1110
  ->  Sort  (cost=2228.37..2239.48 rows=4444 width=16) (actual time=3.322..3.323 rows=20 loops=1)
        Sort Key: ends_at
        Sort Method: quicksort  Memory: 26kB
        Buffers: shared hit=1110
        ->  Seq Scan on auctions  (cost=0.00..2110.12 rows=4444 width=16) (actual time=0.007..3.309 rows=30 loops=1)
              Filter: ((status = 'open'::auction_status) AND (ends_at < (now() + '02:00:00'::interval)))
              Rows Removed by Filter: 49976
              Buffers: shared hit=1110
Planning Time: 0.053 ms
Execution Time: 3.337 ms
```
With index:
```
Limit  (cost=0.29..20.96 rows=20 width=16) (actual time=0.003..0.010 rows=20 loops=1)
  Buffers: shared hit=21
  ->  Index Scan using auctions_open_ends_at_idx on auctions  (cost=0.29..4593.70 rows=4444 width=16) (actual time=0.003..0.008 rows=20 loops=1)
        Index Cond: (ends_at < (now() + '02:00:00'::interval))
        Buffers: shared hit=21
Planning Time: 0.029 ms
Execution Time: 0.015 ms
```
</details>

<details><summary>Plans: A user's bid history</summary>

```sql
SELECT auction_id, amount, created_at FROM bids WHERE bidder_id = %s ORDER BY created_at DESC LIMIT 50
```

Without index:
```
Limit  (cost=7712.16..7717.06 rows=42 width=24) (actual time=12.440..14.221 rows=50 loops=1)
  Buffers: shared hit=1266 read=3039
  ->  Gather Merge  (cost=7712.16..7717.06 rows=42 width=24) (actual time=12.439..14.214 rows=50 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=1266 read=3039
        ->  Sort  (cost=6712.14..6712.19 rows=21 width=24) (actual time=10.226..10.228 rows=20 loops=3)
              Sort Key: created_at DESC
              Sort Method: quicksort  Memory: 27kB
              Buffers: shared hit=1266 read=3039
              Worker 0:  Sort Method: quicksort  Memory: 26kB
              Worker 1:  Sort Method: quicksort  Memory: 26kB
              ->  Parallel Seq Scan on bids  (cost=0.00..6711.68 rows=21 width=24) (actual time=0.426..10.149 rows=25 loops=3)
                    Filter: (bidder_id = '6099'::smallint)
                    Rows Removed by Filter: 158738
                    Buffers: shared hit=1192 read=3039
Planning Time: 0.065 ms
Execution Time: 14.243 ms
```
With index:
```
Limit  (cost=190.54..190.66 rows=50 width=24) (actual time=0.048..0.054 rows=50 loops=1)
  Buffers: shared hit=78
  ->  Sort  (cost=190.54..190.66 rows=50 width=24) (actual time=0.048..0.050 rows=50 loops=1)
        Sort Key: created_at DESC
        Sort Method: quicksort  Memory: 30kB
        Buffers: shared hit=78
        ->  Bitmap Heap Scan on bids  (cost=4.81..189.13 rows=50 width=24) (actual time=0.008..0.036 rows=76 loops=1)
              Recheck Cond: (bidder_id = '6099'::smallint)
              Heap Blocks: exact=75
              Buffers: shared hit=78
              ->  Bitmap Index Scan on bids_bidder_time_idx  (cost=0.00..4.80 rows=50 width=0) (actual time=0.004..0.004 rows=76 loops=1)
                    Index Cond: (bidder_id = '6099'::smallint)
                    Buffers: shared hit=3
Planning Time: 0.019 ms
Execution Time: 0.060 ms
```
</details>

<details><summary>Plans: Audit log for one auction</summary>

```sql
SELECT id, action, outcome, at FROM audit_log WHERE auction_id = %s ORDER BY at
```

Without index:
```
Gather Merge  (cost=6566.93..6567.63 rows=6 width=35) (actual time=8.514..10.999 rows=10 loops=1)
  Workers Planned: 2
  Workers Launched: 2
  Buffers: shared hit=4078
  ->  Sort  (cost=5566.91..5566.92 rows=3 width=35) (actual time=6.767..6.769 rows=3 loops=3)
        Sort Key: at
        Sort Method: quicksort  Memory: 25kB
        Buffers: shared hit=4078
        Worker 0:  Sort Method: quicksort  Memory: 25kB
        Worker 1:  Sort Method: quicksort  Memory: 25kB
        ->  Parallel Seq Scan on audit_log  (cost=0.00..5566.89 rows=3 width=35) (actual time=2.666..6.716 rows=3 loops=3)
              Filter: (auction_id = '10272'::smallint)
              Rows Removed by Filter: 100021
              Buffers: shared hit=4004
Planning Time: 0.066 ms
Execution Time: 11.024 ms
```
With index:
```
Sort  (cost=32.04..32.06 rows=7 width=35) (actual time=0.025..0.026 rows=4 loops=1)
  Sort Key: at
  Sort Method: quicksort  Memory: 25kB
  Buffers: shared hit=17
  ->  Bitmap Heap Scan on audit_log  (cost=4.48..31.94 rows=7 width=35) (actual time=0.019..0.022 rows=4 loops=1)
        Recheck Cond: (auction_id = '10272'::smallint)
        Heap Blocks: exact=14
        Buffers: shared hit=17
        ->  Bitmap Index Scan on audit_log_auction_at_idx  (cost=0.00..4.48 rows=7 width=0) (actual time=0.008..0.008 rows=14 loops=1)
              Index Cond: (auction_id = '10272'::smallint)
              Buffers: shared hit=3
Planning Time: 0.041 ms
Execution Time: 0.037 ms
```
</details>

## 2. CLUSTER bids by auction

Bids are stored in arrival order, so one auction's bids are scattered over many pages (correlation of `auction_id` with physical order: 0.0133). `CLUSTER bids USING bids_auction_amount_idx` rewrites the table in index order (correlation 1.0).

| Fetch all bids of 200 random auctions | Plan | ms | pages |
| --- | --- | ---: | ---: |
| before CLUSTER | Bitmap Heap Scan → Bitmap Index Scan (bids_auction_amount_idx) | 2.731 | 2,264 |
| after CLUSTER | Index Scan (bids_auction_amount_idx) | 1.011 | 791 |

After clustering the same query touches 2.9× fewer pages. CLUSTER is a one-time rewrite: new bids are appended at the end again, so it has to be repeated, and it locks the table while it runs.

<details><summary>Plans</summary>

Before:
```
Bitmap Heap Scan on bids  (cost=885.28..5806.96 rows=3138 width=32) (actual time=0.552..1.650 rows=2176 loops=1)
  Recheck Cond: (auction_id = ANY ('{40706,18585,24471,36221,49450,26800,7374,45129,3295,4266,22227,2375,1473,9148,17633,44254,21763,40987,35826,36748,30918,35995,15400,24313,42134,35330,4989,27663,34355,33081,31868,33836,4900,5985,43779,39814,32479,27443,21534,16611,47746,12960,41785,30225,8839,47631,14995,3226,7560,22132,14195,7330,48983,12991,42337,7554,7871,18980,34418,24967,32051,7122,30066,28308,4771,43455,4016,5208,7815,32753,16276,36271,46476,29185,520,14432,46391,1841,29480,17050,30858,33202,10668,1492,15823,13281,7505,35102,11169,32643,41770,33800,49148,47033,19831,26651,110,26947,22706,18020,27462,14063,35288,3374,31676,11199,8862,10743,36322,23846,38637,40928,29590,28972,4262,39378,1989,31259,33098,49920,28353,33100,8041,24402,32199,18914,34431,38763,13778,23820,22892,23867,43420,22031,34056,49945,7977,41814,29772,20945,41737,16718,28251,11740,30232,39084,33955,11821,25168,4446,2608,8354,14630,11461,47447,21222,41081,5307,30410,22113,6416,10333,15603,2575,39171,33018,30674,31743,36517,9738,41914,24404,41824,33441,25929,31575,7488,38977,38465,47404,2163,49642,798,42345,27630,3780,30889,7499,8835,16421,48837,42847,21448,10565,3845,48430,13289,39852,9760,14273}'::integer[]))
  Heap Blocks: exact=1663
  Buffers: shared hit=2264
  ->  Bitmap Index Scan on bids_auction_amount_idx  (cost=0.00..884.50 rows=3138 width=0) (actual time=0.340..0.340 rows=2176 loops=1)
        Index Cond: (auction_id = ANY ('{40706,18585,24471,36221,49450,26800,7374,45129,3295,4266,22227,2375,1473,9148,17633,44254,21763,40987,35826,36748,30918,35995,15400,24313,42134,35330,4989,27663,34355,33081,31868,33836,4900,5985,43779,39814,32479,27443,21534,16611,47746,12960,41785,30225,8839,47631,14995,3226,7560,22132,14195,7330,48983,12991,42337,7554,7871,18980,34418,24967,32051,7122,30066,28308,4771,43455,4016,5208,7815,32753,16276,36271,46476,29185,520,14432,46391,1841,29480,17050,30858,33202,10668,1492,15823,13281,7505,35102,11169,32643,41770,33800,49148,47033,19831,26651,110,26947,22706,18020,27462,14063,35288,3374,31676,11199,8862,10743,36322,23846,38637,40928,29590,28972,4262,39378,1989,31259,33098,49920,28353,33100,8041,24402,32199,18914,34431,38763,13778,23820,22892,23867,43420,22031,34056,49945,7977,41814,29772,20945,41737,16718,28251,11740,30232,39084,33955,11821,25168,4446,2608,8354,14630,11461,47447,21222,41081,5307,30410,22113,6416,10333,15603,2575,39171,33018,30674,31743,36517,9738,41914,24404,41824,33441,25929,31575,7488,38977,38465,47404,2163,49642,798,42345,27630,3780,30889,7499,8835,16421,48837,42847,21448,10565,3845,48430,13289,39852,9760,14273}'::integer[]))
        Buffers: shared hit=601
Planning Time: 0.103 ms
Execution Time: 1.740 ms
```
After:
```
Index Scan using bids_auction_amount_idx on bids  (cost=0.42..5014.30 rows=3230 width=32) (actual time=0.029..0.638 rows=2176 loops=1)
  Index Cond: (auction_id = ANY ('{40706,18585,24471,36221,49450,26800,7374,45129,3295,4266,22227,2375,1473,9148,17633,44254,21763,40987,35826,36748,30918,35995,15400,24313,42134,35330,4989,27663,34355,33081,31868,33836,4900,5985,43779,39814,32479,27443,21534,16611,47746,12960,41785,30225,8839,47631,14995,3226,7560,22132,14195,7330,48983,12991,42337,7554,7871,18980,34418,24967,32051,7122,30066,28308,4771,43455,4016,5208,7815,32753,16276,36271,46476,29185,520,14432,46391,1841,29480,17050,30858,33202,10668,1492,15823,13281,7505,35102,11169,32643,41770,33800,49148,47033,19831,26651,110,26947,22706,18020,27462,14063,35288,3374,31676,11199,8862,10743,36322,23846,38637,40928,29590,28972,4262,39378,1989,31259,33098,49920,28353,33100,8041,24402,32199,18914,34431,38763,13778,23820,22892,23867,43420,22031,34056,49945,7977,41814,29772,20945,41737,16718,28251,11740,30232,39084,33955,11821,25168,4446,2608,8354,14630,11461,47447,21222,41081,5307,30410,22113,6416,10333,15603,2575,39171,33018,30674,31743,36517,9738,41914,24404,41824,33441,25929,31575,7488,38977,38465,47404,2163,49642,798,42345,27630,3780,30889,7499,8835,16421,48837,42847,21448,10565,3845,48430,13289,39852,9760,14273}'::integer[]))
  Buffers: shared hit=791
Planning Time: 0.161 ms
Execution Time: 0.725 ms
```
</details>

## 3. Join algorithms

Each join forced with the planner switches (`SET LOCAL enable_hashjoin = off` and so on). Textbook estimates are block transfers (Silberschatz et al., Database System Concepts, ch. 15): block nested loop b_r·b_s + b_r; indexed nested loop b_r + n_r·c (c = B+-tree height + 1); hash join b_r + b_s in memory, 3(b_r + b_s) when partitioned; merge join b_r + b_s plus external sort cost if the inputs are not already sorted. PostgreSQL's cost unit is close to one sequential page read.

### Top sellers by revenue (auctions ⋈ items)

Outer `auctions`: 1,110 pages, 50,006 rows. Inner `items`: 1,315 pages, 50,006 rows. work_mem = 512 pages. The optimizer picks **Hash Join** on its own.

| Method | Join node used | ms | pages | Planner cost | Textbook (block transfers) |
| --- | --- | ---: | ---: | ---: | --- |
| Nested loop | Nested Loop | 51.718 | 122,928 | 13,469 | block 1,460,760; indexed 151,128 |
| Hash join | Hash Join | 37.593 | 2,425 | 4,387 | in memory 2,425; partitioned 7,275 |
| Merge join | Merge Join | 53.236 | 2,959 | 6,000 | sorted 2,425; with sort 12,125 |

<details><summary>Nested loop plan</summary>

```
Limit  (cost=13469.39..13469.41 rows=10 width=48) (actual time=37.703..39.738 rows=10 loops=1)
  Buffers: shared hit=122928
  ->  Sort  (cost=13469.39..13470.64 rows=502 width=48) (actual time=37.701..39.735 rows=10 loops=1)
        Sort Key: (sum(a.final_price)) DESC
        Sort Method: top-N heapsort  Memory: 26kB
        Buffers: shared hit=122928
        ->  Finalize GroupAggregate  (cost=13389.51..13458.54 rows=502 width=48) (actual time=37.163..39.637 rows=501 loops=1)
              Group Key: i.seller_id
              Buffers: shared hit=122928
              ->  Gather Merge  (cost=13389.51..13447.24 rows=502 width=48) (actual time=37.153..39.301 rows=1001 loops=1)
                    Workers Planned: 1
                    Workers Launched: 1
                    Buffers: shared hit=122928
                    ->  Sort  (cost=12389.50..12390.76 rows=502 width=48) (actual time=35.294..35.318 rows=500 loops=2)
                          Sort Key: i.seller_id
                          Sort Method: quicksort  Memory: 79kB
                          Buffers: shared hit=122928
                          Worker 0:  Sort Method: quicksort  Memory: 79kB
                          ->  Partial HashAggregate  (cost=12360.71..12366.98 rows=502 width=48) (actual time=35.102..35.194 rows=500 loops=2)
                                Group Key: i.seller_id
                                Batches: 1  Memory Usage: 297kB
                                Buffers: shared hit=122920
                                Worker 0:  Batches: 1  Memory Usage: 297kB
                                ->  Nested Loop  (cost=0.29..12181.29 rows=23922 width=16) (actual time=0.028..30.902 rows=20302 loops=2)
                                      Buffers: shared hit=122920
                                      ->  Parallel Seq Scan on auctions a  (cost=0.00..1404.15 rows=23922 width=16) (actual time=0.008..4.042 rows=20302 loops=2)
                                            Filter: (winner_id IS NOT NULL)
                                            Rows Removed by Filter: 4702
                                            Buffers: shared hit=1110
                                      ->  Index Scan using items_pkey on items i  (cost=0.29..0.45 rows=1 width=16) (actual time=0.001..0.001 rows=1 loops=40603)
                                            Index Cond: (id = a.item_id)
                                            Buffers: shared hit=121810
Planning Time: 0.176 ms
Execution Time: 39.782 ms
```
</details>

<details><summary>Hash join plan</summary>

```
Limit  (cost=4386.88..4386.90 rows=10 width=48) (actual time=30.644..30.647 rows=10 loops=1)
  Buffers: shared hit=2425
  ->  Sort  (cost=4386.88..4388.13 rows=502 width=48) (actual time=30.642..30.645 rows=10 loops=1)
        Sort Key: (sum(a.final_price)) DESC
        Sort Method: top-N heapsort  Memory: 26kB
        Buffers: shared hit=2425
        ->  HashAggregate  (cost=4369.76..4376.03 rows=502 width=48) (actual time=30.469..30.541 rows=501 loops=1)
              Group Key: i.seller_id
              Batches: 1  Memory Usage: 297kB
              Buffers: shared hit=2425
              ->  Hash Join  (cost=2118.41..4064.75 rows=40668 width=16) (actual time=10.776..24.872 rows=40603 loops=1)
                    Hash Cond: (i.id = a.item_id)
                    Buffers: shared hit=2425
                    ->  Seq Scan on items i  (cost=0.00..1815.06 rows=50006 width=16) (actual time=0.005..3.028 rows=50006 loops=1)
                          Buffers: shared hit=1315
                    ->  Hash  (cost=1610.06..1610.06 rows=40668 width=16) (actual time=10.741..10.742 rows=40603 loops=1)
                          Buckets: 65536  Batches: 1  Memory Usage: 2585kB
                          Buffers: shared hit=1110
                          ->  Seq Scan on auctions a  (cost=0.00..1610.06 rows=40668 width=16) (actual time=0.006..6.255 rows=40603 loops=1)
                                Filter: (winner_id IS NOT NULL)
                                Rows Removed by Filter: 9403
                                Buffers: shared hit=1110
Planning Time: 0.182 ms
Execution Time: 30.686 ms
```
</details>

<details><summary>Merge join plan</summary>

```
Limit  (cost=5999.73..5999.75 rows=10 width=48) (actual time=42.441..42.444 rows=10 loops=1)
  Buffers: shared hit=2959
  ->  Sort  (cost=5999.73..6000.98 rows=502 width=48) (actual time=42.440..42.441 rows=10 loops=1)
        Sort Key: (sum(a.final_price)) DESC
        Sort Method: top-N heapsort  Memory: 26kB
        Buffers: shared hit=2959
        ->  HashAggregate  (cost=5982.60..5988.88 rows=502 width=48) (actual time=42.222..42.313 rows=501 loops=1)
              Group Key: i.seller_id
              Batches: 1  Memory Usage: 297kB
              Buffers: shared hit=2959
              ->  Merge Join  (cost=0.74..5677.59 rows=40668 width=16) (actual time=0.020..31.599 rows=40603 loops=1)
                    Merge Cond: (a.item_id = i.id)
                    Buffers: shared hit=2959
                    ->  Index Scan using auctions_item_id_key on auctions a  (cost=0.29..2419.40 rows=40668 width=16) (actual time=0.011..11.987 rows=40603 loops=1)
                          Filter: (winner_id IS NOT NULL)
                          Rows Removed by Filter: 9403
                          Buffers: shared hit=1359
                    ->  Index Scan using items_pkey on items i  (cost=0.29..2624.95 rows=50006 width=16) (actual time=0.006..8.640 rows=50006 loops=1)
                          Buffers: shared hit=1600
Planning:
  Buffers: shared hit=13
Planning Time: 0.296 ms
Execution Time: 42.487 ms
```
</details>

### Most active bidders on open auctions (bids ⋈ auctions)

Outer `bids`: 4,231 pages, 476,290 rows. Inner `auctions`: 1,110 pages, 50,006 rows. work_mem = 512 pages. The optimizer picks **Hash Join** on its own.

| Method | Join node used | ms | pages | Planner cost | Textbook (block transfers) |
| --- | --- | ---: | ---: | ---: | --- |
| Nested loop | Nested Loop | 39.395 | 61,915 | 22,410 | block 4,700,641; indexed 1,433,101 |
| Hash join | Hash Join | 40.723 | 5,357 | 11,511 | in memory 5,341; partitioned 16,023 |
| Merge join | Merge Join | 100.69 | 7,603 | 33,350 | sorted 5,341; with sort 26,705 |

<details><summary>Nested loop plan</summary>

```
Limit  (cost=22409.94..22409.97 rows=10 width=16) (actual time=29.948..30.058 rows=10 loops=1)
  Buffers: shared hit=61915
  ->  Sort  (cost=22409.94..22433.63 rows=9474 width=16) (actual time=29.947..30.055 rows=10 loops=1)
        Sort Key: (count(*)) DESC
        Sort Method: top-N heapsort  Memory: 25kB
        Buffers: shared hit=61915
        ->  Finalize HashAggregate  (cost=22110.47..22205.21 rows=9474 width=16) (actual time=28.639..29.378 rows=9433 loops=1)
              Group Key: b.bidder_id
              Batches: 1  Memory Usage: 1169kB
              Buffers: shared hit=61915
              ->  Gather  (cost=21020.96..22063.10 rows=9474 width=16) (actual time=24.549..26.522 rows=17245 loops=1)
                    Workers Planned: 1
                    Workers Launched: 1
                    Buffers: shared hit=61915
                    ->  Partial HashAggregate  (cost=20020.96..20115.70 rows=9474 width=16) (actual time=22.736..23.558 rows=8622 loops=2)
                          Group Key: b.bidder_id
                          Batches: 1  Memory Usage: 1169kB
                          Buffers: shared hit=61915
                          Worker 0:  Batches: 1  Memory Usage: 1169kB
                          ->  Nested Loop  (cost=110.56..19883.02 rows=27588 width=8) (actual time=0.258..18.704 rows=23507 loops=2)
                                Buffers: shared hit=61915
                                ->  Parallel Bitmap Heap Scan on auctions a  (cost=110.13..1256.34 rows=2896 width=8) (actual time=0.233..1.669 rows=2499 loops=2)
                                      Recheck Cond: (status = 'open'::auction_status)
                                      Heap Blocks: exact=660
                                      Buffers: shared hit=1120
                                      ->  Bitmap Index Scan on auctions_open_ends_at_idx  (cost=0.00..108.90 rows=4924 width=0) (actual time=0.332..0.332 rows=4998 loops=1)
                                            Buffers: shared hit=20
                                ->  Index Scan using bids_auction_amount_idx on bids b  (cost=0.42..6.27 rows=16 width=16) (actual time=0.002..0.006 rows=9 loops=4998)
                                      Index Cond: (auction_id = a.id)
                                      Buffers: shared hit=60795
Planning Time: 0.167 ms
Execution Time: 30.127 ms
```
</details>

<details><summary>Hash join plan</summary>

```
Limit  (cost=11510.52..11510.55 rows=10 width=16) (actual time=45.949..46.125 rows=10 loops=1)
  Buffers: shared hit=5357
  ->  Sort  (cost=11510.52..11534.21 rows=9474 width=16) (actual time=45.947..46.121 rows=10 loops=1)
        Sort Key: (count(*)) DESC
        Sort Method: top-N heapsort  Memory: 25kB
        Buffers: shared hit=5357
        ->  Finalize HashAggregate  (cost=11211.05..11305.79 rows=9474 width=16) (actual time=44.272..45.288 rows=9433 loops=1)
              Group Key: b.bidder_id
              Batches: 1  Memory Usage: 1169kB
              Buffers: shared hit=5357
              ->  Gather  (cost=9126.77..11116.31 rows=18948 width=16) (actual time=38.018..40.634 rows=22875 loops=1)
                    Workers Planned: 2
                    Workers Launched: 2
                    Buffers: shared hit=5357
                    ->  Partial HashAggregate  (cost=8126.77..8221.51 rows=9474 width=16) (actual time=35.653..36.532 rows=7625 loops=3)
                          Group Key: b.bidder_id
                          Batches: 1  Memory Usage: 913kB
                          Buffers: shared hit=5357
                          Worker 0:  Batches: 1  Memory Usage: 913kB
                          Worker 1:  Batches: 1  Memory Usage: 913kB
                          ->  Parallel Hash Join  (cost=1292.54..8029.07 rows=19541 width=8) (actual time=17.780..32.534 rows=15671 loops=3)
                                Hash Cond: (b.auction_id = a.id)
                                Buffers: shared hit=5357
                                ->  Parallel Seq Scan on bids b  (cost=0.00..6215.54 rows=198454 width=16) (actual time=0.005..11.698 rows=158763 loops=3)
                                      Buffers: shared hit=4231
                                ->  Parallel Hash  (cost=1256.34..1256.34 rows=2896 width=8) (actual time=1.377..1.378 rows=1666 loops=3)
                                      Buckets: 8192  Batches: 1  Memory Usage: 288kB
                                      Buffers: shared hit=1120
                                      ->  Parallel Bitmap Heap Scan on auctions a  (cost=110.13..1256.34 rows=2896 width=8) (actual time=0.277..1.575 rows=2499 loops=2)
                                            Recheck Cond: (status = 'open'::auction_status)
                                            Heap Blocks: exact=988
                                            Buffers: shared hit=1120
                                            ->  Bitmap Index Scan on auctions_open_ends_at_idx  (cost=0.00..108.90 rows=4924 width=0) (actual time=0.407..0.408 rows=4998 loops=1)
                                                  Buffers: shared hit=20
Planning Time: 0.279 ms
Execution Time: 46.229 ms
```
</details>

<details><summary>Merge join plan</summary>

```
Limit  (cost=33350.35..33350.37 rows=10 width=16) (actual time=99.439..99.545 rows=10 loops=1)
  Buffers: shared hit=7603, temp read=1520 written=1526
  ->  Sort  (cost=33350.35..33374.03 rows=9474 width=16) (actual time=99.438..99.542 rows=10 loops=1)
        Sort Key: (count(*)) DESC
        Sort Method: top-N heapsort  Memory: 25kB
        Buffers: shared hit=7603, temp read=1520 written=1526
        ->  Finalize HashAggregate  (cost=33050.88..33145.62 rows=9474 width=16) (actual time=97.829..98.728 rows=9433 loops=1)
              Group Key: b.bidder_id
              Batches: 1  Memory Usage: 1169kB
              Buffers: shared hit=7603, temp read=1520 written=1526
              ->  Gather  (cost=30966.60..32956.14 rows=18948 width=16) (actual time=91.464..94.516 rows=20344 loops=1)
                    Workers Planned: 2
                    Workers Launched: 2
                    Buffers: shared hit=7603, temp read=1520 written=1526
                    ->  Partial HashAggregate  (cost=29966.60..30061.34 rows=9474 width=16) (actual time=81.363..82.181 rows=6781 loops=3)
                          Group Key: b.bidder_id
                          Batches: 1  Memory Usage: 1169kB
                          Buffers: shared hit=7603, temp read=1520 written=1526
                          Worker 0:  Batches: 1  Memory Usage: 657kB
                          Worker 1:  Batches: 1  Memory Usage: 1169kB
                          ->  Merge Join  (cost=28656.67..29868.89 rows=19541 width=8) (actual time=56.106..78.162 rows=15671 loops=3)
                                Merge Cond: (b.auction_id = a.id)
                                Buffers: shared hit=7603, temp read=1520 written=1526
                                ->  Sort  (cost=27072.95..27569.09 rows=198454 width=16) (actual time=52.890..64.227 rows=158763 loops=3)
                                      Sort Key: b.auction_id
                                      Sort Method: external merge  Disk: 4864kB
                                      Buffers: shared hit=4241, temp read=1520 written=1526
                                      Worker 0:  Sort Method: external merge  Disk: 3368kB
                                      Worker 1:  Sort Method: external merge  Disk: 3928kB
                                      ->  Parallel Seq Scan on bids b  (cost=0.00..6215.54 rows=198454 width=16) (actual time=0.012..15.477 rows=158763 loops=3)
                                            Buffers: shared hit=4231
                                ->  Sort  (cost=1583.66..1595.97 rows=4924 width=8) (actual time=3.207..3.490 rows=4998 loops=3)
                                      Sort Key: a.id
                                      Sort Method: quicksort  Memory: 193kB
                                      Buffers: shared hit=3362
                                      Worker 0:  Sort Method: quicksort  Memory: 193kB
                                      Worker 1:  Sort Method: quicksort  Memory: 193kB
                                      ->  Bitmap Heap Scan on auctions a  (cost=110.13..1281.68 rows=4924 width=8) (actual time=0.396..2.836 rows=4998 loops=3)
                                            Recheck Cond: (status = 'open'::auction_status)
                                            Heap Blocks: exact=1100
                                            Buffers: shared hit=3362
                                            ->  Bitmap Index Scan on auctions_open_ends_at_idx  (cost=0.00..108.90 rows=4924 width=0) (actual time=0.272..0.273 rows=4998 loops=3)
                                                  Buffers: shared hit=62
Planning:
  Buffers: shared hit=15
Planning Time: 0.292 ms
Execution Time: 100.069 ms
```
</details>

**Reading the join numbers.** The textbook formulas are worst cases for a fixed outer and inner relation. The optimizer is free to filter first (for example only open auctions) and to put the smaller input on the outer side of a nested loop with an index on the inner side, so a forced nested loop can touch far fewer pages than b_r·b_s. The hash join's page count is close to b_r + b_s, the in-memory case, because the build side fits in work_mem. Merge join pays for sorting an input that is not already in key order, unless an index provides that order. Planner cost is in the optimizer's own units (about one sequential page read), and it is what the optimizer compares when it picks a plan on its own.

## 4. What indexes cost on writes

| Table with | Rows inserted | ms | Rows per second |
| --- | ---: | ---: | ---: |
| no index | 100,000 | 52.1 | 1,920,291 |
| primary key only | 100,000 | 140.7 | 710,597 |
| primary key + 2 secondary (as on bids) | 100,000 | 596.0 | 167,782 |

Every index must be updated on every insert. With the three indexes `bids` has, inserting is 11.4× slower than into a bare table. In a bid-heavy system, only keep the indexes that a real query needs.
