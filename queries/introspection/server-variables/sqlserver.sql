SELECT variable_name, value, reset_value, pending_value, pending_restart, default_value, scope, changeable, data_type, unit,
       allowed_values, min_value, max_value, source, category, description
FROM (
    -- server configuration (sp_configure)
    SELECT
        CAST(c.name AS nvarchar(128)) COLLATE DATABASE_DEFAULT          AS variable_name,
        CAST(c.value_in_use AS nvarchar(4000)) COLLATE DATABASE_DEFAULT AS value,
        CAST(NULL AS nvarchar(4000)) COLLATE DATABASE_DEFAULT           AS reset_value,
        CASE WHEN CAST(c.value AS nvarchar(4000)) <> CAST(c.value_in_use AS nvarchar(4000))
             THEN CAST(c.value AS nvarchar(4000)) END COLLATE DATABASE_DEFAULT AS pending_value,
        CAST(CASE WHEN c.is_dynamic = 0 AND CAST(c.value AS nvarchar(4000)) <> CAST(c.value_in_use AS nvarchar(4000)) THEN 1 ELSE 0 END AS bit)
                                                                        AS pending_restart,
        CAST(NULL AS nvarchar(4000)) COLLATE DATABASE_DEFAULT           AS default_value,
        'global'                                                        AS scope,
        CASE WHEN c.is_dynamic = 1 THEN 'global' ELSE 'restart' END     AS changeable,
        'integer'                                                       AS data_type,
        CAST(NULL AS nvarchar(20))                                      AS unit,
        CAST(NULL AS nvarchar(4000))                                    AS allowed_values,
        CAST(c.minimum AS nvarchar(100)) COLLATE DATABASE_DEFAULT       AS min_value,
        CAST(c.maximum AS nvarchar(100)) COLLATE DATABASE_DEFAULT       AS max_value,
        CAST(NULL AS nvarchar(30))                                      AS source,
        CASE WHEN c.is_advanced = 1 THEN N'server configuration (advanced)' ELSE N'server configuration' END COLLATE DATABASE_DEFAULT
                                                                        AS category,
        CAST(c.description AS nvarchar(4000)) COLLATE DATABASE_DEFAULT  AS description
    FROM sys.configurations c
    UNION ALL
    -- database scoped configuration (ALTER DATABASE SCOPED CONFIGURATION)
    SELECT CAST(d.name AS nvarchar(128)), CAST(d.value AS nvarchar(4000)), NULL, NULL, NULL,
           CASE WHEN d.is_value_default = 1 THEN CAST(d.value AS nvarchar(4000)) END,
           'database', 'global',
           CASE CAST(SQL_VARIANT_PROPERTY(d.value, 'BaseType') AS nvarchar(30)) WHEN 'bit' THEN 'boolean'
                WHEN 'int' THEN 'integer' WHEN 'smallint' THEN 'integer' WHEN 'nvarchar' THEN 'string' END, NULL, NULL, NULL, NULL, NULL, N'database scoped configuration', NULL
    FROM sys.database_scoped_configurations d
    UNION ALL
    -- database options (ALTER DATABASE ... SET)
    SELECT o.name, o.value, NULL, NULL, NULL, NULL, 'database', 'global', o.data_type, NULL, NULL, NULL, NULL, NULL, N'database option', NULL
    FROM sys.databases db
    CROSS APPLY (VALUES
        (N'COMPATIBILITY_LEVEL', CAST(db.compatibility_level AS nvarchar(10)), 'integer'),
        (N'READ_COMMITTED_SNAPSHOT', CASE WHEN db.is_read_committed_snapshot_on = 1 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'ALLOW_SNAPSHOT_ISOLATION', CAST(db.snapshot_isolation_state_desc AS nvarchar(60)), 'enum')
    ) o(name, value, data_type)
    WHERE db.database_id = DB_ID()
    UNION ALL
    -- session SET options
    SELECT o.name, o.value, NULL, NULL, NULL, NULL, 'session', 'session', o.data_type, NULL, NULL, NULL, NULL, NULL, N'session option', NULL
    FROM sys.dm_exec_sessions es
    CROSS APPLY (VALUES
        (N'ANSI_NULL_DFLT_OFF', CASE WHEN @@OPTIONS & 2048 = 2048 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'ANSI_NULL_DFLT_ON', CASE WHEN @@OPTIONS & 1024 = 1024 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'ANSI_NULLS', CASE WHEN @@OPTIONS & 32 = 32 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'ANSI_PADDING', CASE WHEN @@OPTIONS & 16 = 16 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'ANSI_WARNINGS', CASE WHEN @@OPTIONS & 8 = 8 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'ARITHABORT', CASE WHEN @@OPTIONS & 64 = 64 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'ARITHIGNORE', CASE WHEN @@OPTIONS & 128 = 128 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'CONCAT_NULL_YIELDS_NULL', CASE WHEN @@OPTIONS & 4096 = 4096 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'CURSOR_CLOSE_ON_COMMIT', CASE WHEN @@OPTIONS & 4 = 4 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'IMPLICIT_TRANSACTIONS', CASE WHEN @@OPTIONS & 2 = 2 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'NOCOUNT', CASE WHEN @@OPTIONS & 512 = 512 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'NUMERIC_ROUNDABORT', CASE WHEN @@OPTIONS & 8192 = 8192 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'QUOTED_IDENTIFIER', CASE WHEN @@OPTIONS & 256 = 256 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'XACT_ABORT', CASE WHEN @@OPTIONS & 16384 = 16384 THEN N'ON' ELSE N'OFF' END, 'boolean'),
        (N'DATEFIRST', CAST(@@DATEFIRST AS nvarchar(10)), 'integer'),
        (N'DATEFORMAT', es.date_format, 'string'),
        (N'DEADLOCK_PRIORITY', CAST(es.deadlock_priority AS nvarchar(10)), 'integer'),
        (N'LANGUAGE', CAST(@@LANGUAGE AS nvarchar(128)), 'string'),
        (N'LOCK_TIMEOUT', CAST(@@LOCK_TIMEOUT AS nvarchar(20)), 'integer'),
        (N'TEXTSIZE', CAST(@@TEXTSIZE AS nvarchar(20)), 'integer'),
        (N'TRANSACTION ISOLATION LEVEL', CASE es.transaction_isolation_level WHEN 1 THEN N'READ UNCOMMITTED' WHEN 2 THEN N'READ COMMITTED'
            WHEN 3 THEN N'REPEATABLE READ' WHEN 4 THEN N'SERIALIZABLE' WHEN 5 THEN N'SNAPSHOT' END, 'enum')
    ) o(name, value, data_type)
    WHERE es.session_id = @@SPID
) v
ORDER BY variable_name
