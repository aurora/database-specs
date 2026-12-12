SELECT
    p.PARTITION_NAME                                        AS partition_name,
    p.SUBPARTITION_NAME                                     AS subpartition_name,
    CAST(NULL AS CHAR)                                      AS partition_schema,
    CAST(NULL AS CHAR)                                      AS subpartition_schema,
    p.PARTITION_ORDINAL_POSITION                            AS partition_position,
    p.SUBPARTITION_ORDINAL_POSITION                         AS subpartition_position,
    LOWER(REPLACE(p.PARTITION_METHOD, ' ', '_'))            AS method,
    LOWER(REPLACE(p.SUBPARTITION_METHOD, ' ', '_'))         AS subpartition_method,
    NULLIF(p.PARTITION_EXPRESSION, '')                      AS expression,
    NULLIF(p.SUBPARTITION_EXPRESSION, '')                   AS subpartition_expression,
    p.PARTITION_DESCRIPTION                                 AS bound,
    CAST(NULL AS CHAR)                                      AS subpartition_bound,
    CASE WHEN p.PARTITION_METHOD = 'LIST COLUMNS'
              THEN p.PARTITION_DESCRIPTION = 'MAXVALUE' OR p.PARTITION_DESCRIPTION LIKE '(MAXVALUE,%'
         WHEN p.PARTITION_METHOD = 'LIST' AND p.PARTITION_DESCRIPTION = '0' THEN NULL
         ELSE FALSE END                                     AS is_default,
    CASE WHEN p.SUBPARTITION_NAME IS NULL THEN NULL ELSE FALSE END AS subpartition_is_default,
    p.TABLE_ROWS                                            AS row_estimate,
    NULLIF(p.PARTITION_COMMENT, '')                         AS comment
FROM information_schema.PARTITIONS p
WHERE p.TABLE_SCHEMA = :schema
  AND p.TABLE_NAME = :table
  AND p.PARTITION_NAME IS NOT NULL
ORDER BY p.PARTITION_ORDINAL_POSITION, p.SUBPARTITION_ORDINAL_POSITION
