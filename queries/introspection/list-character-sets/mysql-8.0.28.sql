SELECT
    cs.CHARACTER_SET_NAME                                   AS charset_name,
    cs.DEFAULT_COLLATE_NAME                                 AS default_collation,
    cs.MAXLEN                                               AS max_bytes_per_char,
    cs.DESCRIPTION                                          AS description,
    CASE cs.CHARACTER_SET_NAME WHEN 'utf8' THEN 'utf8mb3' WHEN 'utf8mb3' THEN 'utf8' END
                                                            AS aliases,
    cs.CHARACTER_SET_NAME IN ('dec8', 'hp8', 'macce', 'macroman', 'ucs2', 'utf8', 'utf8mb3')
                                                            AS is_deprecated,
    cs.CHARACTER_SET_NAME = @@character_set_database        AS is_database_default,
    cs.CHARACTER_SET_NAME NOT IN ('ucs2', 'utf16', 'utf16le', 'utf32') AS is_client_charset
FROM information_schema.CHARACTER_SETS cs
ORDER BY cs.CHARACTER_SET_NAME
