WITH parent AS (
    SELECT c.oid
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = :schema AND c.relname = :table AND c.relkind = 'p'
),
lvl1 AS (
    SELECT c.oid, c.relname, n.nspname, c.reltuples, c.relpartbound,
           pk.partstrat AS strat, pg_catalog.pg_get_partkeydef(i.inhparent) AS keydef,
           spk.partstrat AS sub_strat,
           CASE WHEN spk.partrelid IS NOT NULL THEN pg_catalog.pg_get_partkeydef(c.oid) END AS sub_keydef
    FROM parent
    JOIN pg_catalog.pg_inherits i  ON i.inhparent = parent.oid
    JOIN pg_catalog.pg_class c     ON c.oid = i.inhrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_catalog.pg_partitioned_table pk ON pk.partrelid = i.inhparent
    LEFT JOIN pg_catalog.pg_partitioned_table spk ON spk.partrelid = c.oid
)
SELECT
    l.relname                                                          AS partition_name,
    s.relname                                                          AS subpartition_name,
    l.nspname                                                          AS partition_schema,
    s.nspname                                                          AS subpartition_schema,
    CAST(NULL AS integer)                                              AS partition_position,
    CAST(NULL AS integer)                                              AS subpartition_position,
    CASE l.strat WHEN 'r' THEN 'range' WHEN 'l' THEN 'list' WHEN 'h' THEN 'hash' END
                                                                       AS method,
    CASE l.sub_strat WHEN 'r' THEN 'range' WHEN 'l' THEN 'list' WHEN 'h' THEN 'hash' END
                                                                       AS subpartition_method,
    substring(l.keydef FROM '[(](.*)[)]$')                             AS expression,
    substring(l.sub_keydef FROM '[(](.*)[)]$')                         AS subpartition_expression,
    pg_catalog.pg_get_expr(l.relpartbound, l.oid)                      AS bound,
    pg_catalog.pg_get_expr(s.relpartbound, s.oid)                      AS subpartition_bound,
    pg_catalog.pg_get_expr(l.relpartbound, l.oid) = 'DEFAULT'          AS is_default,
    pg_catalog.pg_get_expr(s.relpartbound, s.oid) = 'DEFAULT'          AS subpartition_is_default,
    CASE WHEN COALESCE(s.reltuples, l.reltuples) < 0 THEN NULL
         ELSE CAST(COALESCE(s.reltuples, l.reltuples) AS bigint) END   AS row_estimate,
    obj_description(COALESCE(s.oid, l.oid), 'pg_class')                AS comment
FROM lvl1 l
LEFT JOIN LATERAL (
    SELECT c.oid, c.relname, n.nspname, c.reltuples, c.relpartbound
    FROM pg_catalog.pg_inherits i
    JOIN pg_catalog.pg_class c     ON c.oid = i.inhrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE i.inhparent = l.oid
) s ON l.sub_strat IS NOT NULL
ORDER BY l.relname, l.nspname, s.relname, s.nspname
