SELECT
    c.collname                                                         AS collation_name,
    n.nspname                                                          AS schema_name,
    CASE WHEN c.collencoding <> -1 THEN pg_catalog.pg_encoding_to_char(c.collencoding) END
                                                                       AS charset_name,
    CAST(NULL AS integer)                                              AS collation_id,
    CAST(NULL AS boolean)                                              AS is_default,
    c.collprovider = 'd'                                               AS is_database_default,
    CASE CASE WHEN c.collprovider = 'd' THEN d.datlocprovider ELSE c.collprovider END WHEN 'c' THEN 'libc' WHEN 'i' THEN 'icu' WHEN 'b' THEN 'builtin' END
                                                                       AS provider,
    CASE WHEN c.collprovider = 'd' THEN COALESCE(d.daticulocale, d.datcollate) ELSE COALESCE(c.colliculocale, c.collcollate) END
                                                                       AS locale,
    CASE WHEN c.collprovider = 'c' THEN c.collctype WHEN c.collprovider = 'd' AND d.datlocprovider = 'c' THEN d.datctype END
                                                                       AS ctype,
    CASE WHEN c.collprovider = 'd' THEN d.daticurules ELSE c.collicurules END
                                                                       AS icu_rules,
    c.collisdeterministic                                              AS is_deterministic,
    CASE WHEN c.collisdeterministic THEN TRUE END                      AS is_case_sensitive,
    CASE WHEN c.collisdeterministic THEN TRUE END                      AS is_accent_sensitive,
    CASE WHEN c.collisdeterministic THEN 'no_pad' END                  AS pad_attribute,
    CASE WHEN c.collprovider = 'd' THEN d.datcollversion ELSE c.collversion END
                                                                       AS version,
    CASE WHEN c.collprovider = 'd' THEN pg_catalog.pg_database_collation_actual_version(d.oid) ELSE pg_catalog.pg_collation_actual_version(c.oid) END
                                                                       AS actual_version,
    CAST(NULL AS integer)                                              AS code_page,
    pg_catalog.obj_description(c.oid, 'pg_collation')                  AS comment
FROM pg_catalog.pg_collation c
JOIN pg_catalog.pg_namespace n ON n.oid = c.collnamespace
LEFT JOIN pg_catalog.pg_database d ON c.collprovider = 'd' AND d.datname = pg_catalog.current_database()
WHERE c.collencoding IN (-1, pg_catalog.pg_char_to_encoding(pg_catalog.getdatabaseencoding()))
  AND NOT (c.collprovider = 'i' AND pg_catalog.getdatabaseencoding() = 'SQL_ASCII')
ORDER BY n.nspname, c.collname
