SELECT
    s.name                                                             AS variable_name,
    s.setting                                                          AS value,
    s.reset_val                                                        AS reset_value,
    CAST(NULL AS text)                                                 AS pending_value,
    s.pending_restart                                                  AS pending_restart,
    s.boot_val                                                         AS default_value,
    CASE WHEN s.context IN ('internal', 'postmaster', 'sighup') THEN 'global' ELSE 'session' END
                                                                       AS scope,
    CASE s.context WHEN 'user' THEN 'session' WHEN 'superuser' THEN 'superuser'
                   WHEN 'backend' THEN 'connect' WHEN 'superuser-backend' THEN 'superuser_connect'
                   WHEN 'sighup' THEN 'reload' WHEN 'postmaster' THEN 'restart'
                   WHEN 'internal' THEN 'read_only' END                AS changeable,
    CASE s.vartype WHEN 'bool' THEN 'boolean' ELSE s.vartype END       AS data_type,
    s.unit                                                             AS unit,
    array_to_string(s.enumvals, ',')                                   AS allowed_values,
    s.min_val                                                          AS min_value,
    s.max_val                                                          AS max_value,
    s.source                                                           AS source,
    s.category                                                         AS category,
    s.short_desc                                                       AS description
FROM pg_catalog.pg_settings s
ORDER BY s.name
