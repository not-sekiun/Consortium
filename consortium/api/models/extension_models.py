from typing import Literal

ExtensionSort = Literal["label", "-label", "name", "-name"]
"""The order of a list of plugins, event hooks or agent handlers: a field, or `-field`
for descending."""
