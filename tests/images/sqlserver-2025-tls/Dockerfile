# SQL Server 2025 with a certificate of its own: TDS 8.0 (TLS before PRELOGIN) needs one. For the checks of connections
# (dbspecs test, connect). The certificate is made when the image is built, self-signed and for tests only.
FROM mcr.microsoft.com/mssql/server:2025-latest
USER root
RUN mkdir /tls && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=dbspecs-test \
      -keyout /tls/server.key -out /tls/server.crt \
 && chown -R mssql /tls && chmod 400 /tls/server.key && mkdir -p /var/opt/mssql \
 && printf '[network]\ntlscert = /tls/server.crt\ntlskey = /tls/server.key\n' > /var/opt/mssql/mssql.conf \
 && chown -R mssql /var/opt/mssql
USER mssql
