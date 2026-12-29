# MariaDB 10.6 with TLS (off by default before 11.4), for the checks of connections (dbspecs test, connect).
# The certificate is made when the image is built, self-signed and for tests only.
FROM docker.io/library/mariadb:10.6
RUN mkdir /tls && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=dbspecs-test \
      -keyout /tls/server.key -out /tls/server.crt \
 && chown -R mysql:mysql /tls && chmod 600 /tls/server.key
CMD ["mariadbd", "--ssl-cert=/tls/server.crt", "--ssl-key=/tls/server.key"]
