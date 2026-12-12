SELECT
    e.EVENT_SCHEMA                                                  AS schema_name,
    e.EVENT_NAME                                                    AS event_name,
    e.DEFINER                                                       AS definer,
    e.TIME_ZONE                                                     AS time_zone,
    CASE e.EVENT_TYPE WHEN 'ONE TIME' THEN 'one_time' ELSE 'recurring' END
                                                                    AS event_type,
    DATE_FORMAT(e.EXECUTE_AT, '%Y-%m-%d %H:%i:%s')                  AS execute_at,
    CASE
        WHEN e.INTERVAL_VALUE IS NULL THEN NULL
        WHEN e.INTERVAL_FIELD = 'QUARTER'       THEN CAST(e.INTERVAL_VALUE DIV 3 AS CHAR)
        WHEN e.INTERVAL_FIELD = 'WEEK'          THEN CAST(e.INTERVAL_VALUE DIV 7 AS CHAR)
        WHEN e.INTERVAL_FIELD = 'YEAR_MONTH'    THEN CONCAT(e.INTERVAL_VALUE DIV 12, '-', e.INTERVAL_VALUE MOD 12)
        WHEN e.INTERVAL_FIELD = 'DAY_HOUR'      THEN CONCAT(e.INTERVAL_VALUE DIV 24, ' ', e.INTERVAL_VALUE MOD 24)
        WHEN e.INTERVAL_FIELD = 'DAY_MINUTE'    THEN CONCAT(e.INTERVAL_VALUE DIV 1440, ' ', e.INTERVAL_VALUE MOD 1440 DIV 60, ':',
                                                        e.INTERVAL_VALUE MOD 60)
        WHEN e.INTERVAL_FIELD = 'DAY_SECOND'    THEN CONCAT(e.INTERVAL_VALUE DIV 86400, ' ', e.INTERVAL_VALUE MOD 86400 DIV 3600, ':',
                                                        e.INTERVAL_VALUE MOD 3600 DIV 60, ':', e.INTERVAL_VALUE MOD 60)
        WHEN e.INTERVAL_FIELD = 'HOUR_MINUTE'   THEN CONCAT(e.INTERVAL_VALUE DIV 60, ':', e.INTERVAL_VALUE MOD 60)
        WHEN e.INTERVAL_FIELD = 'HOUR_SECOND'   THEN CONCAT(e.INTERVAL_VALUE DIV 3600, ':', e.INTERVAL_VALUE MOD 3600 DIV 60, ':',
                                                        e.INTERVAL_VALUE MOD 60)
        WHEN e.INTERVAL_FIELD = 'MINUTE_SECOND' THEN CONCAT(e.INTERVAL_VALUE DIV 60, ':', e.INTERVAL_VALUE MOD 60)
        ELSE CAST(e.INTERVAL_VALUE AS CHAR)
    END                                                             AS interval_value,
    e.INTERVAL_FIELD                                                AS interval_field,
    DATE_FORMAT(e.STARTS, '%Y-%m-%d %H:%i:%s')                      AS starts,
    DATE_FORMAT(e.ENDS, '%Y-%m-%d %H:%i:%s')                        AS ends,
    CASE e.STATUS WHEN 'ENABLED' THEN 'enabled' WHEN 'DISABLED' THEN 'disabled'
                  ELSE 'replica_side_disabled' END                  AS status,
    CASE e.ON_COMPLETION WHEN 'PRESERVE' THEN 'preserve' ELSE 'drop' END
                                                                    AS on_completion,
    DATE_FORMAT(e.LAST_EXECUTED, '%Y-%m-%d %H:%i:%s')               AS last_executed,
    e.EVENT_DEFINITION                                              AS definition,
    e.SQL_MODE                                                      AS sql_mode,
    NULLIF(e.EVENT_COMMENT, '')                                     AS comment
FROM information_schema.EVENTS e
WHERE e.EVENT_SCHEMA = :schema
ORDER BY e.EVENT_NAME
