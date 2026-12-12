SELECT
    COALESCE(e.extname, a.name)                                  AS extension_name,
    e.extversion                                                 AS installed_version,
    a.default_version                                            AS default_version,
    CASE WHEN e.oid IS NULL OR a.name IS NULL THEN NULL
         WHEN e.extversion = a.default_version THEN false
         ELSE EXISTS (SELECT 1 FROM pg_catalog.pg_extension_update_paths(e.extname) p
                       WHERE p.source = e.extversion AND p.target = a.default_version AND p.path IS NOT NULL)
    END                                                          AS update_available,
    n.nspname                                                    AS schema_name,
    COALESCE(vi.schema, vd.schema)::text                         AS fixed_schema,
    COALESCE(e.extrelocatable, vi.relocatable, vd.relocatable)   AS is_relocatable,
    COALESCE(vi.superuser, vd.superuser)                         AS requires_superuser,
    COALESCE(vi.trusted, vd.trusted)                             AS is_trusted,
    array_to_string(COALESCE(vi.requires, vd.requires), ', ')    AS requires,
    r.rolname                                                    AS owner,
    CASE WHEN e.oid IS NOT NULL THEN obj_description(e.oid, 'pg_extension') ELSE a.comment END
                                                                 AS comment
FROM pg_catalog.pg_available_extensions a
FULL JOIN pg_catalog.pg_extension e ON e.extname = a.name
LEFT JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
LEFT JOIN pg_catalog.pg_roles r     ON r.oid = e.extowner
LEFT JOIN pg_catalog.pg_available_extension_versions vi
       ON vi.name = e.extname AND vi.version = e.extversion
LEFT JOIN pg_catalog.pg_available_extension_versions vd
       ON vd.name = a.name AND vd.version = a.default_version
ORDER BY 1
