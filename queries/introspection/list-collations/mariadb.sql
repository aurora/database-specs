SELECT
    c.COLLATION_NAME                                        AS collation_name,
    CAST(NULL AS CHAR)                                      AS schema_name,
    c.CHARACTER_SET_NAME                                    AS charset_name,
    c.ID                                                    AS collation_id,
    c.IS_DEFAULT = 'Yes'                                    AS is_default,
    c.COLLATION_NAME = @@collation_database                 AS is_database_default,
    CAST(NULL AS CHAR)                                      AS provider,
    CAST(NULL AS CHAR)                                      AS locale,
    CAST(NULL AS CHAR)                                      AS ctype,
    CAST(NULL AS CHAR)                                      AS icu_rules,
    CAST(NULL AS SIGNED)                                    AS is_deterministic,
    CASE WHEN c.COLLATION_NAME REGEXP '_ci$' THEN FALSE
         WHEN c.COLLATION_NAME REGEXP '_cs(_|$)|_bin$' OR c.COLLATION_NAME = 'binary' THEN TRUE END
                                                            AS is_case_sensitive,
    CASE WHEN c.COLLATION_NAME REGEXP '_ai(_|$)' THEN FALSE
         WHEN c.COLLATION_NAME REGEXP '_as(_|$)|_cs(_|$)|_bin$' OR c.COLLATION_NAME = 'binary' THEN TRUE END
                                                            AS is_accent_sensitive,
    CASE WHEN c.COLLATION_NAME = 'binary' OR c.COLLATION_NAME LIKE '%nopad%' THEN 'no_pad' ELSE 'pad_space' END AS pad_attribute,
    CAST(NULL AS CHAR)                                      AS version,
    CAST(NULL AS CHAR)                                      AS actual_version,
    CAST(NULL AS SIGNED)                                    AS code_page,
    CAST(NULL AS CHAR)                                      AS comment
FROM information_schema.COLLATIONS c
ORDER BY c.COLLATION_NAME
