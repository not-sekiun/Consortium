from typing import TYPE_CHECKING

from consortium.server.services.plugin_app_service import PluginAppService

if TYPE_CHECKING:
    from consortium.framework.plugins.base_plugin import BasePlugin
    from consortium.server.services.app_service import AppService
    from consortium.server.services.plugin_store_service import PluginStoreService


def bind_plugin_services(
    plugin: BasePlugin,
    app_service: AppService,
    plugin_store_service: PluginStoreService,
) -> None:
    """Gives a plugin its server provided services, leaving any already bound intact."""
    if plugin._app_service is None:
        plugin._app_service = PluginAppService(plugin=plugin, app_service=app_service)
    if plugin._database_service is None:
        plugin._database_service = plugin_store_service.for_plugin(plugin.label)
