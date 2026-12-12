SELECT
    name                                                    AS collation_name,
    NULL                                                    AS schema_name,
    NULL                                                    AS charset_name,
    NULL                                                    AS collation_id,
    name = 'BINARY'                                         AS is_default,
    name = 'BINARY'                                         AS is_database_default,
    NULL                                                    AS provider,
    NULL                                                    AS locale,
    NULL                                                    AS ctype,
    NULL                                                    AS icu_rules,
    NULL                                                    AS is_deterministic,
    CASE name WHEN 'BINARY' THEN 1 WHEN 'RTRIM' THEN 1 WHEN 'NOCASE' THEN 0 END
                                                            AS is_case_sensitive,
    CASE WHEN name IN ('BINARY', 'RTRIM', 'NOCASE') THEN 1 END
                                                            AS is_accent_sensitive,
    CASE name WHEN 'RTRIM' THEN 'pad_space' WHEN 'BINARY' THEN 'no_pad' WHEN 'NOCASE' THEN 'no_pad' END
                                                            AS pad_attribute,
    NULL                                                    AS version,
    NULL                                                    AS actual_version,
    NULL                                                    AS code_page,
    NULL                                                    AS comment
FROM pragma_collation_list
ORDER BY name
