SELECT
    LOWER(v.VARIABLE_NAME)                                  AS variable_name,
    COALESCE(v.SESSION_VALUE, v.GLOBAL_VALUE)               AS value,
    v.GLOBAL_VALUE                                          AS reset_value,
    CAST(NULL AS CHAR)                                      AS pending_value,
    CAST(NULL AS SIGNED)                                    AS pending_restart,
    v.DEFAULT_VALUE                                         AS default_value,
    CASE v.VARIABLE_SCOPE WHEN 'GLOBAL' THEN 'global' WHEN 'SESSION' THEN 'session' WHEN 'SESSION ONLY' THEN 'session_only' END
                                                            AS scope,
    CASE WHEN v.READ_ONLY = 'YES' AND v.COMMAND_LINE_ARGUMENT IS NOT NULL THEN 'restart'
         WHEN v.READ_ONLY = 'YES' AND (v.VARIABLE_SCOPE = 'SESSION ONLY' OR v.VARIABLE_NAME LIKE 'VERSION%'
              OR v.VARIABLE_NAME LIKE 'HAVE!_%' ESCAPE '!' OR v.VARIABLE_NAME IN ('HOSTNAME', 'LICENSE', 'PROTOCOL_VERSION',
              'LARGE_FILES_SUPPORT', 'LOWER_CASE_FILE_SYSTEM', 'SERVER_UID', 'CHARACTER_SET_SYSTEM', 'GTID_BINLOG_POS',
              'GTID_CURRENT_POS', 'ARIA_USED_FOR_TEMP_TABLES', 'WSREP_PATCH_VERSION')) THEN 'read_only'
         WHEN v.READ_ONLY = 'YES' THEN NULL
         WHEN v.VARIABLE_SCOPE = 'GLOBAL' THEN 'global'
         ELSE 'session' END                                 AS changeable,
    CASE WHEN v.VARIABLE_TYPE = 'BOOLEAN' THEN 'boolean'
         WHEN v.VARIABLE_TYPE LIKE '%INT%' THEN 'integer'
         WHEN v.VARIABLE_TYPE = 'DOUBLE' THEN 'real'
         WHEN v.VARIABLE_TYPE = 'VARCHAR' THEN 'string'
         WHEN v.VARIABLE_TYPE = 'ENUM' THEN 'enum'
         WHEN v.VARIABLE_TYPE IN ('SET', 'FLAGSET') THEN 'set' END
                                                            AS data_type,
    CAST(NULL AS CHAR)                                      AS unit,
    v.ENUM_VALUE_LIST                                       AS allowed_values,
    v.NUMERIC_MIN_VALUE                                     AS min_value,
    v.NUMERIC_MAX_VALUE                                     AS max_value,
    LOWER(v.GLOBAL_VALUE_ORIGIN)                            AS source,
    CAST(NULL AS CHAR)                                      AS category,
    v.VARIABLE_COMMENT                                      AS description
FROM information_schema.SYSTEM_VARIABLES v
ORDER BY LOWER(v.VARIABLE_NAME)
