SELECT
    h.name                                                              AS collation_name,
    CAST(NULL AS nvarchar(128))                                         AS schema_name,
    CAST(NULL AS nvarchar(128))                                         AS charset_name,
    CAST(NULL AS int)                                                   AS collation_id,
    CAST(NULL AS bit)                                                   AS is_default,
    CAST(CASE WHEN h.name = CAST(DATABASEPROPERTYEX(DB_NAME(), 'Collation') AS nvarchar(128)) THEN 1 ELSE 0 END AS bit)
                                                                        AS is_database_default,
    CAST(NULL AS varchar(10))                                           AS provider,
    CAST(NULL AS nvarchar(128))                                         AS locale,
    CAST(NULL AS nvarchar(128))                                         AS ctype,
    CAST(NULL AS nvarchar(4000))                                        AS icu_rules,
    CAST(NULL AS bit)                                                   AS is_deterministic,
    CAST(CASE WHEN s.style & 1 = 1 THEN 0 ELSE 1 END AS bit)            AS is_case_sensitive,
    CAST(CASE WHEN s.style & 2 = 2 THEN 0 ELSE 1 END AS bit)            AS is_accent_sensitive,
    'pad_space'                                                         AS pad_attribute,
    CAST(NULL AS nvarchar(128))                                         AS version,
    CAST(NULL AS nvarchar(128))                                         AS actual_version,
    CAST(COLLATIONPROPERTY(h.name, 'CodePage') AS int)                  AS code_page,
    h.description                                                       AS comment
FROM sys.fn_helpcollations() h
CROSS APPLY (SELECT CAST(COLLATIONPROPERTY(h.name, 'ComparisonStyle') AS int) AS style) s
ORDER BY h.name
