SELECT
    x.extname                                                    AS extension_name,
    o.type                                                       AS object_type,
    o.schema                                                     AS schema_name,
    o.name                                                       AS object_name,
    o.identity                                                   AS identity,
    (d.classid = 'pg_catalog.pg_class'::regclass
     AND d.objid = ANY (x.extconfig))                            AS is_config_table
FROM pg_catalog.pg_extension x
JOIN pg_catalog.pg_depend d
  ON d.refclassid = 'pg_catalog.pg_extension'::regclass AND d.refobjid = x.oid AND d.deptype = 'e'
CROSS JOIN LATERAL pg_catalog.pg_identify_object(d.classid, d.objid, 0) o
WHERE x.extname = :extension
ORDER BY o.type, o.identity
