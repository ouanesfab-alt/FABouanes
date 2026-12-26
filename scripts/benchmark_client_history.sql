BEGIN;
CREATE TEMP TABLE statement_benchmark (LIKE client_history) ON COMMIT DROP;
INSERT INTO statement_benchmark (
    id, client_id, operation_date, designation, ordre_import, source,
    montant_achat, montant_verse, solde_cumule, created_at
)
SELECT seq, 1, current_date - (seq % 730), 'Operation', seq,
       CASE WHEN seq <= 50000 THEN 'import_excel' ELSE 'app' END,
       10, 0, seq * 10, current_timestamp
FROM generate_series(1, 100000) AS seq;

CREATE INDEX ON statement_benchmark (client_id, operation_date, ordre_import, id);
ANALYZE statement_benchmark;
SET LOCAL plan_cache_mode = force_generic_plan;
PREPARE statement_page(bigint) AS
SELECT * FROM statement_benchmark WHERE client_id = $1
ORDER BY CASE WHEN source = 'import_excel' THEN 0 ELSE 1 END,
         CASE WHEN source = 'import_excel' THEN NULL ELSE operation_date END,
         ordre_import, id
OFFSET 90000 LIMIT 15;
EXPLAIN (ANALYZE, BUFFERS) EXECUTE statement_page(1);

CREATE INDEX ON statement_benchmark (
    client_id,
    (CASE WHEN source = 'import_excel' THEN 0 ELSE 1 END),
    (CASE WHEN source = 'import_excel' THEN NULL ELSE operation_date END),
    ordre_import, id
);
ANALYZE statement_benchmark;
EXPLAIN (ANALYZE, BUFFERS) EXECUTE statement_page(1);
DEALLOCATE statement_page;
ROLLBACK;
