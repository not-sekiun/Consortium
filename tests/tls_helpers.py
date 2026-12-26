import pathlib

# A throwaway self-signed certificate for localhost and 127.0.0.1, and its key. They are
# used by tests only and protect nothing. Made with:
#   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes
#     -keyout localhost.key -out localhost.pem -days 36500 -subj "/CN=localhost"
#     -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
_TLS_FILES = pathlib.Path(__file__).parent / "tls_files"
TLS_CERTIFICATE = str(_TLS_FILES / "localhost.pem")
TLS_KEY = str(_TLS_FILES / "localhost.key")
# As throwaway as the above: the certificate of a remote provider, its key, and the
# certificate of the authority that signed it, whose key was not kept. Made with:
#   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes
#     -keyout ca.key -out provider_ca.pem -days 36500 -subj "/CN=Test provider CA"
#   openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes
#     -keyout provider.key -out provider.csr -subj "/CN=build-box"
#   openssl x509 -req -in provider.csr -CA provider_ca.pem -CAkey ca.key -days 36500
#     -out provider.pem
PROVIDER_TLS_CA = str(_TLS_FILES / "provider_ca.pem")
PROVIDER_TLS_CERTIFICATE = str(_TLS_FILES / "provider.pem")
PROVIDER_TLS_KEY = str(_TLS_FILES / "provider.key")
