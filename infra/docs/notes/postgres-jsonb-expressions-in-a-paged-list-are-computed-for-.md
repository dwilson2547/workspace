---
title: Postgres: jsonb expressions in a paged list are computed for every row before the sort; pick the page's ids first
date: 2026-12-06
tags: postgres,performance,toast,jsonb,dashboard
domains: ai
source: ai/gpu-scheduler/docs/issues/2026_12_06_dashboard_pool_exhaustion.md
---

A list query like SELECT ..., big_jsonb - 'key', octet_length(big_jsonb->>'k') FROM t ORDER BY created_at DESC LIMIT 51 evaluates those projections for EVERY row below the Sort (cheap-looking jsonb operators aren't postponed past the sort), so Postgres detoasts every row's big column to return 51. gpu-scheduler's dashboard read 3.7 GB of TOAST per page load (~2 min) and starved its 4-connection pool. Fix shape: SELECT <cols> FROM t WHERE id IN (SELECT id FROM t <filters> ORDER BY ... LIMIT n) ORDER BY ... -> heap only (0.85 s with no index), and an index on the sort key makes it ms. Also: a dashboard on a small pool needs a statement_timeout and polls that don't overlap, or one slow query takes the whole page down. Check with EXPLAIN VERBOSE: if the jsonb expressions appear in the Output of the Seq Scan under the Sort, you have it.
