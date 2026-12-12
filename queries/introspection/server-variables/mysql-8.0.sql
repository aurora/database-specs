SELECT
    v.name                                                  AS variable_name,
    v.value                                                 AS value,
    v.global_value                                          AS reset_value,
    CAST(NULL AS CHAR)                                      AS pending_value,
    CAST(NULL AS SIGNED)                                    AS pending_restart,
    CAST(NULL AS CHAR)                                      AS default_value,
    CASE WHEN v.global_value IS NULL THEN 'session_only' END
                                                            AS scope,
    CAST(NULL AS CHAR)                                      AS changeable,
    CAST(NULL AS CHAR)
                                                            AS data_type,
    CAST(NULL AS CHAR)                                      AS unit,
    CAST(NULL AS CHAR)                                      AS allowed_values,
    CASE WHEN v.name NOT IN ('innodb_max_dirty_pages_pct', 'innodb_max_dirty_pages_pct_lwm', 'innodb_segment_reserve_factor', 'long_query_time', 'secondary_engine_cost_threshold', 'timestamp')
              AND NOT (i.MIN_VALUE = '0' AND i.MAX_VALUE = '0') THEN i.MIN_VALUE END
                                                            AS min_value,
    CASE WHEN v.name NOT IN ('innodb_max_dirty_pages_pct', 'innodb_max_dirty_pages_pct_lwm', 'innodb_segment_reserve_factor', 'long_query_time', 'secondary_engine_cost_threshold', 'timestamp')
              AND NOT (i.MIN_VALUE = '0' AND i.MAX_VALUE = '0') THEN i.MAX_VALUE END
                                                            AS max_value,
    LOWER(i.VARIABLE_SOURCE)                                AS source,
    CAST(NULL AS CHAR)                                      AS category,
    CAST(NULL AS CHAR)                                      AS description
FROM (
    SELECT LOWER(s.VARIABLE_NAME) AS name, s.VARIABLE_VALUE AS value, g.VARIABLE_VALUE AS global_value
    FROM performance_schema.session_variables s
    LEFT JOIN performance_schema.global_variables g ON g.VARIABLE_NAME = s.VARIABLE_NAME
    UNION ALL
    SELECT LOWER(g.VARIABLE_NAME), g.VARIABLE_VALUE, g.VARIABLE_VALUE
    FROM performance_schema.global_variables g
    WHERE NOT EXISTS (SELECT 1 FROM performance_schema.session_variables s WHERE s.VARIABLE_NAME = g.VARIABLE_NAME)
) v
LEFT JOIN performance_schema.variables_info i ON i.VARIABLE_NAME = v.name
ORDER BY v.name
