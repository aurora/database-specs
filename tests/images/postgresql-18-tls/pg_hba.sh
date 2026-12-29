#!/bin/sh
# One account per method (dbspecs test makes and drops them); these lines come before those of the image.
{
  for method in trust password md5; do echo "host all dbspecs_$method all $method"; done
  echo "hostssl all dbspecs_cert all cert"
  echo "hostssl all dbspecs_tls all scram-sha-256"
  echo "hostnossl all dbspecs_tls all reject"
  cat "$PGDATA/pg_hba.conf"
} > "$PGDATA/pg_hba.new" && mv "$PGDATA/pg_hba.new" "$PGDATA/pg_hba.conf"
