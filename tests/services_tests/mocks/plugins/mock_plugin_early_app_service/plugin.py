from consortium.framework.plugins import BasePlugin
from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppNotPreparedError,
)


class Plugin(BasePlugin):
    label = "consortium.tests.services.mock_plugin_early_app_service"
    name = "Mock Early App Service Plugin"
    description = "Plugin that uses its app service before the base constructor runs."
    version = "0.1.0"
    authors = {"test"}
    autostart = False

    def __init__(self):
        # Before `super().__init__()`, so `plugin_id` does not exist yet.
        try:
            self.services.extension_app_service.get_openapi_schema()
        except AppNotPreparedError:
            self.app_not_prepared_seen_in_init = True
        super().__init__()
