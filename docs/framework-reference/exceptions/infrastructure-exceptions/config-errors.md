# Config Loading Errors

Server and logging configuration loaders raise these errors when files cannot be read,
contain invalid JSON, have a non-object JSON root, or fail schema validation. Each error
includes the configuration file's path in `detail["path"]`.

::: consortium.server.exceptions.infrastructure_exceptions.config_exceptions
