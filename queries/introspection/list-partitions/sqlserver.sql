SELECT
    CAST(NULL AS nvarchar(128))                                         AS partition_name,
    CAST(NULL AS nvarchar(128))                                         AS subpartition_name,
    CAST(NULL AS nvarchar(128))                                         AS partition_schema,
    CAST(NULL AS nvarchar(128))                                         AS subpartition_schema,
    p.partition_number                                                  AS partition_position,
    CAST(NULL AS int)                                                   AS subpartition_position,
    'range'                                                             AS method,
    CAST(NULL AS varchar(20))                                           AS subpartition_method,
    c.name                                                              AS expression,
    CAST(NULL AS nvarchar(4000))                                        AS subpartition_expression,
    CASE
        WHEN lo.boundary_id IS NULL AND hi.boundary_id IS NULL THEN NULL
        WHEN f.boundary_value_on_right = 1 THEN
            CONCAT(CASE WHEN lo.boundary_id IS NOT NULL THEN N'>= ' + vlo.txt END,
                   CASE WHEN lo.boundary_id IS NOT NULL AND hi.boundary_id IS NOT NULL THEN N' AND ' END,
                   CASE WHEN hi.boundary_id IS NOT NULL THEN N'< ' + vhi.txt END)
        ELSE
            CONCAT(CASE WHEN lo.boundary_id IS NOT NULL THEN N'> ' + vlo.txt END,
                   CASE WHEN lo.boundary_id IS NOT NULL AND hi.boundary_id IS NOT NULL THEN N' AND ' END,
                   CASE WHEN hi.boundary_id IS NOT NULL THEN N'<= ' + vhi.txt END)
    END                                                                 AS bound,
    CAST(NULL AS nvarchar(4000))                                        AS subpartition_bound,
    CAST(0 AS bit)                                                      AS is_default,
    CAST(NULL AS bit)                                                   AS subpartition_is_default,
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
OUTER APPLY (SELECT
    CASE
        WHEN bv.x IS NULL THEN N'NULL'
        WHEN bv.bt IN ('char', 'varchar', 'nchar', 'nvarchar', 'uniqueidentifier')
            THEN N'''' + REPLACE(CONVERT(nvarchar(4000), bv.x), N'''', N'''''') + N''''
        WHEN bv.bt = 'date'           THEN N'''' + CONVERT(nvarchar(10), CAST(bv.x AS date), 23) + N''''
        WHEN bv.bt = 'datetime'       THEN N'''' + CONVERT(nvarchar(23), CAST(bv.x AS datetime), 121) + N''''
        WHEN bv.bt = 'smalldatetime'  THEN N'''' + CONVERT(nvarchar(19), CAST(bv.x AS smalldatetime), 120) + N''''
        WHEN bv.bt = 'datetime2'      THEN N'''' + CONVERT(nvarchar(27), CAST(bv.x AS datetime2(7)), 121) + N''''
        WHEN bv.bt = 'datetimeoffset' THEN N'''' + CONVERT(nvarchar(34), CAST(bv.x AS datetimeoffset(7)), 121) + N''''
        WHEN bv.bt = 'time'           THEN N'''' + CONVERT(nvarchar(16), CAST(bv.x AS time(7)), 121) + N''''
        WHEN bv.bt = 'float'          THEN CONVERT(nvarchar(30), CAST(bv.x AS float), 3)
        WHEN bv.bt = 'real'           THEN CONVERT(nvarchar(30), CAST(bv.x AS real), 3)
        WHEN bv.bt IN ('money', 'smallmoney') THEN CONVERT(nvarchar(30), CAST(bv.x AS money), 2)
        WHEN bv.bt IN ('binary', 'varbinary') THEN CONVERT(nvarchar(4000), CAST(bv.x AS varbinary(8000)), 1)
        ELSE CONVERT(nvarchar(4000), bv.x)
    END AS txt
    FROM (SELECT lo.value AS x, CAST(SQL_VARIANT_PROPERTY(lo.value, 'BaseType') AS sysname) AS bt) bv) vlo
OUTER APPLY (SELECT
    CASE
        WHEN bv.x IS NULL THEN N'NULL'
        WHEN bv.bt IN ('char', 'varchar', 'nchar', 'nvarchar', 'uniqueidentifier')
            THEN N'''' + REPLACE(CONVERT(nvarchar(4000), bv.x), N'''', N'''''') + N''''
        WHEN bv.bt = 'date'           THEN N'''' + CONVERT(nvarchar(10), CAST(bv.x AS date), 23) + N''''
        WHEN bv.bt = 'datetime'       THEN N'''' + CONVERT(nvarchar(23), CAST(bv.x AS datetime), 121) + N''''
        WHEN bv.bt = 'smalldatetime'  THEN N'''' + CONVERT(nvarchar(19), CAST(bv.x AS smalldatetime), 120) + N''''
        WHEN bv.bt = 'datetime2'      THEN N'''' + CONVERT(nvarchar(27), CAST(bv.x AS datetime2(7)), 121) + N''''
        WHEN bv.bt = 'datetimeoffset' THEN N'''' + CONVERT(nvarchar(34), CAST(bv.x AS datetimeoffset(7)), 121) + N''''
        WHEN bv.bt = 'time'           THEN N'''' + CONVERT(nvarchar(16), CAST(bv.x AS time(7)), 121) + N''''
        WHEN bv.bt = 'float'          THEN CONVERT(nvarchar(30), CAST(bv.x AS float), 3)
        WHEN bv.bt = 'real'           THEN CONVERT(nvarchar(30), CAST(bv.x AS real), 3)
        WHEN bv.bt IN ('money', 'smallmoney') THEN CONVERT(nvarchar(30), CAST(bv.x AS money), 2)
        WHEN bv.bt IN ('binary', 'varbinary') THEN CONVERT(nvarchar(4000), CAST(bv.x AS varbinary(8000)), 1)
        ELSE CONVERT(nvarchar(4000), bv.x)
    END AS txt
    FROM (SELECT hi.value AS x, CAST(SQL_VARIANT_PROPERTY(hi.value, 'BaseType') AS sysname) AS bt) bv) vhi
WHERE sc.name = :schema AND t.name = :table
ORDER BY p.partition_number
