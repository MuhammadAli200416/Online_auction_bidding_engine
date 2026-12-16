# Crash-recovery test

Run 2026-12-16 05:22 UTC with `python lab/crash_test.py`.

An immediate shutdown (no checkpoint, like a power cut) hit the server while auctions were being closed. The server was restarted, replayed its WAL, and the checks below ran.

| | |
| --- | --- |
| Auctions to close | 60 |
| Closes acknowledged before the crash | 30 |
| Bids acknowledged before the crash | 64 |
| Close in flight at the crash | 5136 |
| Uncommitted close (stuck transaction) | auction 5166 |
| Time until the server accepted connections | 0.1 s |

| Check | Result | Detail |
| --- | --- | --- |
| server restarted | PASS | postmaster start time 05:22:37 -> 05:22:49 |
| durability: acknowledged closes | PASS | 30 acknowledged, 0 lost |
| durability: acknowledged bids | PASS | 64 acknowledged, 0 lost |
| atomicity: uncommitted close rolled back | PASS | close ran (closed) but never committed; after restart status=open, hold kept, close audit rows 0 |
| atomicity: close in flight at the crash | PASS | auction 5136: open, 1 holds, 0 close audit rows (all or nothing) |
| atomicity: no half-settled auction | PASS | 0 closed auctions still hold money |
| invariants | PASS | 0 violations on this test's auctions and users; whole database 116 before, 116 after |
| money conserved | PASS | total balance 7000000.00 -> 7000000.00; held 28580.00 = holds 28580.00 |
| audit matches data | PASS | 30 closed auctions, 30 with a close audit row |
| still works after recovery | PASS | closed the remaining 31 auctions (incl. the stuck one); 0 still open, 0 violations |
