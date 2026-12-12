SELECT
    cs.CHARACTER_SET_NAME                                   AS charset_name,
    cs.DEFAULT_COLLATE_NAME                                 AS default_collation,
    cs.MAXLEN                                               AS max_bytes_per_char,
    cs.DESCRIPTION                                          AS description,
    CASE WHEN cs.CHARACTER_SET_NAME = 'utf8' THEN 'utf8mb3'
         WHEN cs.CHARACTER_SET_NAME = 'utf8mb3' AND FIND_IN_SET('UTF8_IS_UTF8MB3', @@old_mode) > 0 THEN 'utf8'
         WHEN cs.CHARACTER_SET_NAME = 'utf8mb4' AND FIND_IN_SET('UTF8_IS_UTF8MB3', @@old_mode) = 0
              AND NOT EXISTS (SELECT 1 FROM information_schema.CHARACTER_SETS u WHERE u.CHARACTER_SET_NAME = 'utf8') THEN 'utf8'
    END                                                     AS aliases,
    FALSE                                                   AS is_deprecated,
    cs.CHARACTER_SET_NAME = @@character_set_database        AS is_database_default,
    cs.CHARACTER_SET_NAME NOT IN ('ucs2', 'utf16', 'utf16le', 'utf32') AS is_client_charset
FROM information_schema.CHARACTER_SETS cs
ORDER BY cs.CHARACTER_SET_NAME
