from loguru import logger

# Keep library logging off by default; applications that want transport logs
# opt in with `logger.enable("consortium.api")` after importing this package.
logger.disable("consortium.api")
