from consortium.framework.plugins import BasePlugin


# The label is not valid, so defining the class raises InvalidExtensionLabelError.
class Plugin(BasePlugin):
    label = "mock plugin bad label"
