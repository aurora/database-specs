SELECT
    COALESCE(e.extname, a.name)                                  AS extension_name,
    e.extversion                                                 AS installed_version,
    a.default_version                                            AS default_version,
    n.nspname                                                    AS schema_name,
    COALESCE(e.extrelocatable, v.relocatable)                    AS is_relocatable,
    v.superuser                                                  AS requires_superuser,
    v.trusted                                                    AS is_trusted,
    r.rolname                                                    AS owner,
    CASE WHEN e.oid IS NOT NULL THEN obj_description(e.oid, 'pg_extension') ELSE a.comment END
                                                                 AS comment
FROM pg_catalog.pg_available_extensions a
FULL JOIN pg_catalog.pg_extension e ON e.extname = a.name
LEFT JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
LEFT JOIN pg_catalog.pg_roles r     ON r.oid = e.extowner
LEFT JOIN pg_catalog.pg_available_extension_versions v
       ON v.name = COALESCE(e.extname, a.name) AND v.version = COALESCE(e.extversion, a.default_version)
ORDER BY 1
