# This module raises at import time to exercise the InternalExtensionError path.
raise RuntimeError("deliberate module-level import error")
