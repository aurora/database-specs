# PostgreSQL 16 with TLS (off by default in the official image) and one account per authentication method, for the checks
# of connections (dbspecs test, connect). The certificate is made when the image is built, self-signed and for tests only.
FROM docker.io/library/postgres:16
RUN mkdir /tls && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=dbspecs-test \
      -keyout /tls/server.key -out /tls/server.crt \
 && chown -R postgres:postgres /tls && chmod 600 /tls/server.key
COPY pg_hba.sh /docker-entrypoint-initdb.d/
CMD ["postgres", "-c", "ssl=on", "-c", "ssl_cert_file=/tls/server.crt", "-c", "ssl_key_file=/tls/server.key", "-c", "ssl_ca_file=/tls/server.crt"]
