import secrets

# JSON Web Token generation config variables
JSON_WEB_TOKEN_SECRET_KEY = secrets.token_hex(32)
JSON_WEB_TOKEN_ALGORITHMS = ["HS256"]
