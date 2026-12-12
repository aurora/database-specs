SELECT
    p.name                                                  AS variable_name,
    p.value                                                 AS value,
    NULL                                                    AS reset_value,
    NULL                                                    AS pending_value,
    NULL                                                    AS pending_restart,
    NULL                                                    AS default_value,
    p.scope                                                 AS scope,
    p.changeable                                            AS changeable,
    p.data_type                                             AS data_type,
    NULL                                                    AS unit,
    NULL                                                    AS allowed_values,
    NULL                                                    AS min_value,
    NULL                                                    AS max_value,
    NULL                                                    AS source,
    NULL                                                    AS category,
    NULL                                                    AS description
FROM (
    SELECT 'analysis_limit' AS name, CAST((SELECT * FROM pragma_analysis_limit) AS TEXT) AS value, 'session' AS scope, 'session' AS changeable, 'integer' AS data_type
    UNION ALL SELECT 'application_id', CAST((SELECT * FROM pragma_application_id) AS TEXT), 'database', 'session', 'integer'
    UNION ALL SELECT 'auto_vacuum', CAST((SELECT * FROM pragma_auto_vacuum) AS TEXT), 'database', 'session', 'enum'
    UNION ALL SELECT 'automatic_index', CAST((SELECT * FROM pragma_automatic_index) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'busy_timeout', CAST((SELECT * FROM pragma_busy_timeout) AS TEXT), 'session', 'session', 'integer'
    UNION ALL SELECT 'cache_size', CAST((SELECT * FROM pragma_cache_size) AS TEXT), 'session', 'session', 'integer'
    UNION ALL SELECT 'cache_spill', CAST((SELECT * FROM pragma_cache_spill) AS TEXT), 'session', 'session', 'integer'
    UNION ALL SELECT 'cell_size_check', CAST((SELECT * FROM pragma_cell_size_check) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'checkpoint_fullfsync', CAST((SELECT * FROM pragma_checkpoint_fullfsync) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'data_version', CAST((SELECT * FROM pragma_data_version) AS TEXT), 'session', 'read_only', 'integer'
    UNION ALL SELECT 'defer_foreign_keys', CAST((SELECT * FROM pragma_defer_foreign_keys) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'encoding', CAST((SELECT * FROM pragma_encoding) AS TEXT), 'database', 'read_only', 'enum'
    UNION ALL SELECT 'foreign_keys', CAST((SELECT * FROM pragma_foreign_keys) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'freelist_count', CAST((SELECT * FROM pragma_freelist_count) AS TEXT), 'database', 'read_only', 'integer'
    UNION ALL SELECT 'fullfsync', CAST((SELECT * FROM pragma_fullfsync) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'hard_heap_limit', CAST((SELECT * FROM pragma_hard_heap_limit) AS TEXT), 'global', 'global', 'integer'
    UNION ALL SELECT 'ignore_check_constraints', CAST((SELECT * FROM pragma_ignore_check_constraints) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'journal_mode', CAST((SELECT * FROM pragma_journal_mode) AS TEXT), 'session', 'session', 'enum'
    UNION ALL SELECT 'journal_size_limit', CAST((SELECT * FROM pragma_journal_size_limit) AS TEXT), 'session', 'session', 'integer'
    UNION ALL SELECT 'legacy_alter_table', CAST((SELECT * FROM pragma_legacy_alter_table) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'locking_mode', CAST((SELECT * FROM pragma_locking_mode) AS TEXT), 'session', 'session', 'enum'
    UNION ALL SELECT 'max_page_count', CAST((SELECT * FROM pragma_max_page_count) AS TEXT), 'session', 'session', 'integer'
    UNION ALL SELECT 'page_count', CAST((SELECT * FROM pragma_page_count) AS TEXT), 'database', 'read_only', 'integer'
    UNION ALL SELECT 'page_size', CAST((SELECT * FROM pragma_page_size) AS TEXT), 'database', 'session', 'integer'
    UNION ALL SELECT 'query_only', CAST((SELECT * FROM pragma_query_only) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'read_uncommitted', CAST((SELECT * FROM pragma_read_uncommitted) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'recursive_triggers', CAST((SELECT * FROM pragma_recursive_triggers) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'reverse_unordered_selects', CAST((SELECT * FROM pragma_reverse_unordered_selects) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'schema_version', CAST((SELECT * FROM pragma_schema_version) AS TEXT), 'database', 'session', 'integer'
    UNION ALL SELECT 'secure_delete', CAST((SELECT * FROM pragma_secure_delete) AS TEXT), 'session', 'session', 'enum'
    UNION ALL SELECT 'soft_heap_limit', CAST((SELECT * FROM pragma_soft_heap_limit) AS TEXT), 'global', 'global', 'integer'
    UNION ALL SELECT 'synchronous', CAST((SELECT * FROM pragma_synchronous) AS TEXT), 'session', 'session', 'enum'
    UNION ALL SELECT 'temp_store', CAST((SELECT * FROM pragma_temp_store) AS TEXT), 'session', 'session', 'enum'
    UNION ALL SELECT 'threads', CAST((SELECT * FROM pragma_threads) AS TEXT), 'session', 'session', 'integer'
    UNION ALL SELECT 'trusted_schema', CAST((SELECT * FROM pragma_trusted_schema) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'writable_schema', CAST((SELECT * FROM pragma_writable_schema) AS TEXT), 'session', 'session', 'boolean'
    UNION ALL SELECT 'user_version', CAST((SELECT * FROM pragma_user_version) AS TEXT), 'database', 'session', 'integer'
) AS p
ORDER BY p.name
