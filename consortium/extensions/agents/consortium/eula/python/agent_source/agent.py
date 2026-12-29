"""Full Eula Python agent assembled from disjoint capability modules.

Importing or executing this module assembles all capabilities so tests and
direct local runs work identically to a generated standalone script.
"""

import importlib.util
from pathlib import Path

_AGENT_SOURCE_DIR = Path(__file__).resolve().parent
_ASSEMBLER_SPEC = importlib.util.spec_from_file_location(
    "_eula_python_assembler",
    _AGENT_SOURCE_DIR / "assembler.py",
)
assert _ASSEMBLER_SPEC is not None and _ASSEMBLER_SPEC.loader is not None
_ASSEMBLER_MODULE = importlib.util.module_from_spec(_ASSEMBLER_SPEC)
_ASSEMBLER_SPEC.loader.exec_module(_ASSEMBLER_MODULE)

_ASSEMBLED_SOURCE = _ASSEMBLER_MODULE.assemble_agent_source(
    agent_source_dir=_AGENT_SOURCE_DIR,
)
exec(compile(_ASSEMBLED_SOURCE, str(Path(__file__).resolve()), "exec"), globals())
