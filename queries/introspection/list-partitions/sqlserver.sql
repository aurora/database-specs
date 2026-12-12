SELECT
    CAST(NULL AS nvarchar(128))                                         AS partition_name,
    CAST(NULL AS nvarchar(128))                                         AS subpartition_name,
    CAST(NULL AS nvarchar(128))                                         AS partition_schema,
    p.partition_number                                                  AS partition_position,
    CAST(NULL AS int)                                                   AS subpartition_position,
    'range'                                                             AS method,
    CAST(NULL AS varchar(20))                                           AS subpartition_method,
    c.name                                                              AS expression,
    CAST(NULL AS nvarchar(4000))                                        AS subpartition_expression,
    CASE
        WHEN lo.value IS NULL AND hi.value IS NULL THEN NULL
        WHEN f.boundary_value_on_right = 1 THEN
            CONCAT(CASE WHEN lo.value IS NOT NULL THEN N'>= ' + v.lo_text END,
                   CASE WHEN lo.value IS NOT NULL AND hi.value IS NOT NULL THEN N' AND ' END,
                   CASE WHEN hi.value IS NOT NULL THEN N'< ' + v.hi_text END)
        ELSE
            CONCAT(CASE WHEN lo.value IS NOT NULL THEN N'> ' + v.lo_text END,
                   CASE WHEN lo.value IS NOT NULL AND hi.value IS NOT NULL THEN N' AND ' END,
                   CASE WHEN hi.value IS NOT NULL THEN N'<= ' + v.hi_text END)
    END                                                                 AS bound,
    CAST(NULL AS nvarchar(4000))                                        AS subpartition_bound,
    CAST(0 AS bit)                                                      AS is_default,
    CAST(p.rows AS bigint)                                              AS row_estimate,
    CAST(NULL AS nvarchar(4000))                                        AS comment
FROM sys.tables t
JOIN sys.schemas sc          ON sc.schema_id = t.schema_id
JOIN sys.indexes i           ON i.object_id = t.object_id AND i.index_id IN (0, 1)
JOIN sys.partition_schemes ps ON ps.data_space_id = i.data_space_id
JOIN sys.partition_functions f ON f.function_id = ps.function_id
JOIN sys.partitions p        ON p.object_id = t.object_id AND p.index_id = i.index_id
JOIN sys.index_columns ic    ON ic.object_id = i.object_id AND ic.index_id = i.index_id AND ic.partition_ordinal = 1
JOIN sys.columns c           ON c.object_id = ic.object_id AND c.column_id = ic.column_id
LEFT JOIN sys.partition_range_values lo ON lo.function_id = f.function_id AND lo.boundary_id = p.partition_number - 1
LEFT JOIN sys.partition_range_values hi ON hi.function_id = f.function_id AND hi.boundary_id = p.partition_number
CROSS APPLY (SELECT
    CASE WHEN SQL_VARIANT_PROPERTY(lo.value, 'BaseType') = 'date' THEN CONVERT(nvarchar(10), CAST(lo.value AS date), 23)
         WHEN SQL_VARIANT_PROPERTY(lo.value, 'BaseType') IN ('datetime', 'datetime2', 'smalldatetime')
              THEN CONVERT(nvarchar(27), CAST(lo.value AS datetime2), 121)
         ELSE CONVERT(nvarchar(4000), lo.value) END AS lo_text,
    CASE WHEN SQL_VARIANT_PROPERTY(hi.value, 'BaseType') = 'date' THEN CONVERT(nvarchar(10), CAST(hi.value AS date), 23)
         WHEN SQL_VARIANT_PROPERTY(hi.value, 'BaseType') IN ('datetime', 'datetime2', 'smalldatetime')
              THEN CONVERT(nvarchar(27), CAST(hi.value AS datetime2), 121)
         ELSE CONVERT(nvarchar(4000), hi.value) END AS hi_text) v
WHERE sc.name = :schema AND t.name = :table
ORDER BY p.partition_number
