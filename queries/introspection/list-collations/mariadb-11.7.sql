SELECT
    a.FULL_COLLATION_NAME                                   AS collation_name,
    CAST(NULL AS CHAR)                                      AS schema_name,
    a.CHARACTER_SET_NAME                                    AS charset_name,
    a.ID                                                    AS collation_id,
    a.IS_DEFAULT = 'Yes'                                    AS is_default,
    a.FULL_COLLATION_NAME = @@collation_database            AS is_database_default,
    CAST(NULL AS CHAR)                                      AS provider,
    CAST(NULL AS CHAR)                                      AS locale,
    CAST(NULL AS CHAR)                                      AS ctype,
    CAST(NULL AS CHAR)                                      AS icu_rules,
    CAST(NULL AS SIGNED)                                    AS is_deterministic,
    CASE WHEN a.FULL_COLLATION_NAME REGEXP '_ci$' THEN FALSE
         WHEN a.FULL_COLLATION_NAME REGEXP '_cs(_|$)|_bin$' OR a.FULL_COLLATION_NAME = 'binary' THEN TRUE END
                                                            AS is_case_sensitive,
    CASE WHEN a.FULL_COLLATION_NAME REGEXP '_ai(_|$)' THEN FALSE
         WHEN a.FULL_COLLATION_NAME REGEXP '_as(_|$)|_cs(_|$)|_bin$' OR a.FULL_COLLATION_NAME = 'binary' THEN TRUE END
                                                            AS is_accent_sensitive,
    CASE WHEN a.FULL_COLLATION_NAME = 'binary' OR a.FULL_COLLATION_NAME REGEXP 'nopad|_0900_' THEN 'no_pad' ELSE 'pad_space' END AS pad_attribute,
    CAST(NULL AS CHAR)                                      AS version,
    CAST(NULL AS CHAR)                                      AS actual_version,
    CAST(NULL AS SIGNED)                                    AS code_page,
    NULLIF(c.COMMENT, '')                                   AS comment
FROM information_schema.COLLATION_CHARACTER_SET_APPLICABILITY a
JOIN information_schema.COLLATIONS c ON c.COLLATION_NAME = a.COLLATION_NAME
ORDER BY a.FULL_COLLATION_NAME
