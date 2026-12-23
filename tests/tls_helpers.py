import pathlib

# A throwaway self-signed certificate for localhost and 127.0.0.1, and its key. They are
# used by tests only and protect nothing. Made with:
#   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes
#     -keyout localhost.key -out localhost.pem -days 36500 -subj "/CN=localhost"
#     -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
_TLS_FILES = pathlib.Path(__file__).parent / "tls_files"
TLS_CERTIFICATE = str(_TLS_FILES / "localhost.pem")
TLS_KEY = str(_TLS_FILES / "localhost.key")
