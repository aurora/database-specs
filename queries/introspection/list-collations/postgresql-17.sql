SELECT
    c.collname                                                         AS collation_name,
    n.nspname                                                          AS schema_name,
    CASE WHEN c.collencoding <> -1 THEN pg_catalog.pg_encoding_to_char(c.collencoding) END
                                                                       AS charset_name,
    CAST(NULL AS integer)                                              AS collation_id,
    CAST(NULL AS boolean)                                              AS is_default,
    CASE c.collprovider WHEN 'c' THEN 'libc' WHEN 'i' THEN 'icu' WHEN 'b' THEN 'builtin' WHEN 'd' THEN 'default' END
                                                                       AS provider,
    COALESCE(c.colllocale, c.collcollate)                              AS locale,
    c.collisdeterministic                                              AS is_deterministic,
    CASE WHEN c.collisdeterministic THEN TRUE END                              AS is_case_sensitive,
    CASE WHEN c.collisdeterministic THEN TRUE END                              AS is_accent_sensitive,
    'no_pad'                                                           AS pad_attribute,
    c.collversion                                                      AS version,
    pg_catalog.pg_collation_actual_version(c.oid)                      AS actual_version,
    CAST(NULL AS integer)                                              AS code_page,
    pg_catalog.obj_description(c.oid, 'pg_collation')                  AS comment
FROM pg_catalog.pg_collation c
JOIN pg_catalog.pg_namespace n ON n.oid = c.collnamespace
WHERE c.collencoding IN (-1, pg_catalog.pg_char_to_encoding(pg_catalog.getdatabaseencoding()))
ORDER BY n.nspname, c.collname
