from starlette.staticfiles import StaticFiles

from consortium.extensions.plugins.repository_webui.api import build_api_app
from consortium.framework.plugins import BasePlugin

UI_MOUNT_PATH = "/repository"
API_MOUNT_PATH = "/repository/api"


class Plugin(BasePlugin):
    label = "consortium.plugins.repository_webui"
    name = "Repository Web UI"
    description = (
        "Provides a browser-based file viewer and manager for Consortium repository "
        "resources (Assets, Artifacts, and Payloads) with drag-and-drop upload, "
        "download, metadata inspection, and rich in-browser previews."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Consortium"}
    autostart = True

    async def on_setup(self) -> None:
        static_directory = self.root_directory / "static"
        api_app = build_api_app(
            services=self.services, auth=self.services.extension_app_service.auth
        )

        # Register the authenticated API mount before the public SPA mount so that
        # `/repository/api/*` always resolves to the `auth="required"` mount first.
        self.services.extension_app_service.mount(
            path=API_MOUNT_PATH,
            app=api_app,
            auth="required",
        )
        self.services.extension_app_service.mount(
            path=UI_MOUNT_PATH,
            app=StaticFiles(directory=static_directory, html=True),
            auth="public",
        )

    async def on_started(self) -> None:
        config = self.services.server_config_service.server_config
        scheme = "https" if config.ssl_certfile and config.ssl_keyfile else "http"
        host = (
            "127.0.0.1" if config.local_host in ("0.0.0.0", "::") else config.local_host
        )
        self.event_logger.info(
            f"Repository Web UI available at {scheme}://{host}:{config.local_port}{UI_MOUNT_PATH}/"
        )

    async def on_running(self) -> None:
        await self.stop_event.wait()

    async def on_stopped(self) -> None:
        self.event_logger.info("Repository Web UI plugin stopped.")
