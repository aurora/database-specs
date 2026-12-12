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
    CAST(NULL AS CHAR)                                      AS min_value,
    CAST(NULL AS CHAR)                                      AS max_value,
    CAST(NULL AS CHAR)                                      AS source,
    CAST(NULL AS CHAR)                                      AS category,
    CAST(NULL AS CHAR)                                      AS description
FROM (
    SELECT LOWER(s.VARIABLE_NAME) AS name, s.VARIABLE_VALUE AS value, g.VARIABLE_VALUE AS global_value
    FROM information_schema.SESSION_VARIABLES s
    LEFT JOIN information_schema.GLOBAL_VARIABLES g ON g.VARIABLE_NAME = s.VARIABLE_NAME
    UNION ALL
    SELECT LOWER(g.VARIABLE_NAME), g.VARIABLE_VALUE, g.VARIABLE_VALUE
    FROM information_schema.GLOBAL_VARIABLES g
    WHERE NOT EXISTS (SELECT 1 FROM information_schema.SESSION_VARIABLES s WHERE s.VARIABLE_NAME = g.VARIABLE_NAME)
) v
ORDER BY v.name
