SELECT
    v.name                                                  AS variable_name,
    v.value                                                 AS value,
    v.global_value                                          AS reset_value,
    CAST(NULL AS CHAR)                                      AS pending_value,
    CAST(NULL AS CHAR)                                      AS default_value,
    CASE m.VARIABLE_SCOPE WHEN 'GLOBAL' THEN 'global' WHEN 'SESSION' THEN 'session' WHEN 'SESSION_ONLY' THEN 'session_only' END
                                                            AS scope,
    CAST(NULL AS CHAR)                                      AS changeable,
    CASE m.DATA_TYPE WHEN 'Boolean' THEN 'boolean' WHEN 'Integer' THEN 'integer' WHEN 'Numeric' THEN 'real' WHEN 'String' THEN 'string' WHEN 'Enumeration' THEN 'enum' WHEN 'Set' THEN 'set' END
                                                            AS data_type,
    CAST(NULL AS CHAR)                                      AS unit,
    CAST(NULL AS CHAR)                                      AS allowed_values,
    NULLIF(m.MIN_VALUE, '')                                 AS min_value,
    NULLIF(m.MAX_VALUE, '')                                 AS max_value,
    LOWER(i.VARIABLE_SOURCE)                                AS source,
    CAST(NULL AS CHAR)                                      AS category,
    m.DOCUMENTATION                                         AS description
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
LEFT JOIN performance_schema.variables_metadata m ON m.VARIABLE_NAME = v.name
ORDER BY v.name
