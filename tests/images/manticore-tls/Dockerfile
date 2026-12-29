# Manticore with TLS (off by default), for the checks of connections (dbspecs test, connect). The certificate is made when
# the image is built, self-signed and for tests only.
FROM docker.io/manticoresearch/manticore:latest
USER root
RUN (command -v openssl || (apt-get update && apt-get install -y --no-install-recommends openssl)) && mkdir /tls && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=dbspecs-test \
      -keyout /tls/server.key -out /tls/server.crt \
 && chown -R manticore /tls
# the image's entry script writes searchd_* variables into the searchd section
ENV searchd_ssl_cert=/tls/server.crt searchd_ssl_key=/tls/server.key
