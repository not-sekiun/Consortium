import ast
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
CONSORTIUM_ROOT = REPO_ROOT / "consortium"

# Existing framework -> server edges that must be tracked explicitly.
# Each entry is (source_rel_path, target_module, is_type_checking).
# This set may only shrink: adding a new edge fails the test, and removing an
# edge from the code requires removing it here too.
FRAMEWORK_TO_SERVER_ALLOWLIST: frozenset[tuple[str, str, bool]] = frozenset(
    {
        (
            "framework/_core/extensions/extension_services_mixin.py",
            "consortium.server.server_services",
            True,
        ),
        (
            "framework/agents/_agent_communicator.py",
            "consortium.server.objects.agent_objects",
            True,
        ),
        (
            "framework/agents/_agent_communicator.py",
            "consortium.server.objects.task_objects",
            True,
        ),
        (
            "framework/agents/base_agent_capability.py",
            "consortium.server.objects.agent_objects",
            True,
        ),
        (
            "framework/agents/base_agent_capability.py",
            "consortium.server.objects.mitre_attack_objects",
            False,
        ),
        (
            "framework/agents/base_agent_capability.py",
            "consortium.server.objects.task_objects",
            True,
        ),
        (
            "framework/agents/base_agent_generator.py",
            "consortium.server.models.logging_models",
            False,
        ),
        (
            "framework/event_hooks/base_event_hook.py",
            "consortium.server.exceptions.service_exceptions.events_service_exceptions",
            False,
        ),
        (
            "framework/listeners/base_listener.py",
            "consortium.server.models.logging_models",
            False,
        ),
        (
            "framework/listeners/base_listener.py",
            "consortium.server.objects.agent_objects",
            True,
        ),
        (
            "framework/plugins/base_plugin.py",
            "consortium.server.models.logging_models",
            False,
        ),
        (
            "framework/agents/base_agent_capability.py",
            "consortium.server.server_services",
            True,
        ),
        (
            "framework/agents/base_agent_generator.py",
            "consortium.server.server_services",
            True,
        ),
        (
            "framework/agents/base_agent_template.py",
            "consortium.server.server_services",
            False,
        ),
        (
            "framework/listeners/base_listener.py",
            "consortium.server.server_services",
            True,
        ),
        (
            "framework/listeners/base_listener_template.py",
            "consortium.server.server_services",
            False,
        ),
    }
)


def _is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _resolve_relative_import(
    file_path: pathlib.Path,
    level: int,
    module: str | None,
) -> str:
    rel_parts = file_path.relative_to(REPO_ROOT).with_suffix("").parts
    package_parts = rel_parts[:-1]
    if level > len(package_parts):
        return module or ""
    base = package_parts[: len(package_parts) - level + 1]
    if module:
        return ".".join((*base, module))
    return ".".join(base)


def _collect_imports(
    package_dir: pathlib.Path,
) -> list[tuple[str, str, bool]]:
    """Return sorted list of (rel_path, imported_module, is_type_checking)."""
    if not package_dir.exists():
        return []

    edges: set[tuple[str, str, bool]] = set()
    for py_file in sorted(package_dir.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        rel_path = py_file.relative_to(CONSORTIUM_ROOT).as_posix()

        type_checking_node_ids: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and _is_type_checking_guard(node):
                for sub in ast.walk(node):
                    type_checking_node_ids.add(id(sub))

        for node in ast.walk(tree):
            is_tc = id(node) in type_checking_node_ids
            if isinstance(node, ast.Import):
                for alias in node.names:
                    edges.add((rel_path, alias.name, is_tc))
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    resolved = _resolve_relative_import(
                        py_file,
                        node.level,
                        node.module,
                    )
                else:
                    resolved = node.module or ""

                if resolved == "consortium":
                    for alias in node.names:
                        edges.add((rel_path, f"consortium.{alias.name}", is_tc))
                elif resolved == "consortium.api":
                    for alias in node.names:
                        edges.add((rel_path, f"consortium.api.{alias.name}", is_tc))
                elif resolved:
                    edges.add((rel_path, resolved, is_tc))

    return sorted(edges)


def _format_edge(edge: tuple[str, str, bool]) -> str:
    src, target, is_tc = edge
    kind = "TYPE_CHECKING" if is_tc else "runtime"
    return f"[{kind}] {src} -> {target}"


def _is_module_or_submodule(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(f"{prefix}.")


def test_api_models_boundary():
    """consortium.api.models may only import stdlib, pydantic, and consortium.api.models.

    pydantic_core counts as pydantic: it is pydantic's own required core, and it is where
    `PydanticCustomError` (for custom validation error types) lives.
    """
    models_dir = CONSORTIUM_ROOT / "api" / "models"
    allowed_top_level = set(sys.stdlib_module_names) | {"pydantic", "pydantic_core"}

    violations: list[str] = []
    for edge in _collect_imports(models_dir):
        _, target, _ = edge
        top_level = target.split(".")[0]
        if top_level == "consortium":
            if not _is_module_or_submodule(target, "consortium.api.models"):
                violations.append(_format_edge(edge))
        elif top_level not in allowed_top_level:
            violations.append(_format_edge(edge))

    assert not violations, "Disallowed imports in consortium.api.models:\n" + "\n".join(
        violations
    )


def test_api_package_boundary():
    """consortium.api may only import stdlib, consortium.api.*, pydantic, aiohttp, websockets, loguru."""
    api_dir = CONSORTIUM_ROOT / "api"
    allowed_top_level = set(sys.stdlib_module_names) | {
        "pydantic",
        "pydantic_core",
        "aiohttp",
        "websockets",
        "loguru",
    }

    violations: list[str] = []
    for edge in _collect_imports(api_dir):
        _, target, _ = edge
        top_level = target.split(".")[0]
        if top_level == "consortium":
            if not _is_module_or_submodule(target, "consortium.api"):
                violations.append(_format_edge(edge))
        elif top_level not in allowed_top_level:
            violations.append(_format_edge(edge))

    assert not violations, "Disallowed imports in consortium.api:\n" + "\n".join(
        violations
    )


def test_terminal_boundary():
    """consortium.terminal may only import stdlib and consortium.terminal.*."""
    terminal_dir = CONSORTIUM_ROOT / "terminal"
    violations: list[str] = []

    for edge in _collect_imports(terminal_dir):
        _, target, _ = edge
        if _is_module_or_submodule(target, "consortium.terminal"):
            continue
        if target.split(".")[0] in sys.stdlib_module_names:
            continue
        violations.append(_format_edge(edge))

    assert not violations, "Disallowed imports in consortium.terminal:\n" + "\n".join(
        violations
    )


def test_framework_boundary():
    """consortium.framework may import consortium.framework.*, consortium.api.models.*, and allowlisted server edges."""
    framework_dir = CONSORTIUM_ROOT / "framework"
    violations: list[str] = []
    observed_server_edges: set[tuple[str, str, bool]] = set()

    for edge in _collect_imports(framework_dir):
        _, target, _ = edge
        if not target.startswith("consortium."):
            continue
        if _is_module_or_submodule(target, "consortium.framework"):
            continue
        if _is_module_or_submodule(target, "consortium.api.models"):
            continue
        if _is_module_or_submodule(target, "consortium.server"):
            observed_server_edges.add(edge)
            continue
        violations.append(_format_edge(edge))

    assert not violations, "Disallowed imports in consortium.framework:\n" + "\n".join(
        violations
    )

    unexpected = sorted(observed_server_edges - FRAMEWORK_TO_SERVER_ALLOWLIST)
    stale = sorted(FRAMEWORK_TO_SERVER_ALLOWLIST - observed_server_edges)

    assert not unexpected, (
        "New framework -> server imports are not allowed:\n"
        + "\n".join(_format_edge(e) for e in unexpected)
    )
    assert not stale, (
        "Stale entries in FRAMEWORK_TO_SERVER_ALLOWLIST must be removed:\n"
        + "\n".join(_format_edge(e) for e in stale)
    )


def test_server_boundary():
    """consortium.server may import consortium.server.*, consortium.framework.*, consortium.api.models.*, and consortium.terminal.* only."""
    server_dir = CONSORTIUM_ROOT / "server"
    violations: list[str] = []

    for edge in _collect_imports(server_dir):
        _, target, _ = edge
        if not target.startswith("consortium."):
            continue
        if (
            _is_module_or_submodule(target, "consortium.server")
            or _is_module_or_submodule(target, "consortium.framework")
            or _is_module_or_submodule(target, "consortium.api.models")
            or _is_module_or_submodule(target, "consortium.terminal")
        ):
            continue
        violations.append(_format_edge(edge))

    assert not violations, "Disallowed imports in consortium.server:\n" + "\n".join(
        violations
    )


def test_client_boundary():
    """consortium.client may import consortium.client.*, consortium.api.*, and consortium.terminal.* only (never consortium.server)."""
    client_dir = CONSORTIUM_ROOT / "client"
    violations: list[str] = []

    for edge in _collect_imports(client_dir):
        _, target, _ = edge
        if not target.startswith("consortium."):
            continue
        if (
            _is_module_or_submodule(target, "consortium.client")
            or _is_module_or_submodule(target, "consortium.api")
            or _is_module_or_submodule(target, "consortium.terminal")
        ):
            continue
        violations.append(_format_edge(edge))

    assert not violations, "Disallowed imports in consortium.client:\n" + "\n".join(
        violations
    )


def test_harness_boundary():
    """consortium.harness may import consortium.harness.*, consortium.api.*, and consortium.terminal.* only."""
    harness_dir = CONSORTIUM_ROOT / "harness"
    violations: list[str] = []

    for edge in _collect_imports(harness_dir):
        _, target, _ = edge
        if not target.startswith("consortium."):
            continue
        if (
            _is_module_or_submodule(target, "consortium.harness")
            or _is_module_or_submodule(target, "consortium.api")
            or _is_module_or_submodule(target, "consortium.terminal")
        ):
            continue
        violations.append(_format_edge(edge))

    assert not violations, "Disallowed imports in consortium.harness:\n" + "\n".join(
        violations
    )


def test_harness_internal_layering():
    """Enforce internal package boundaries inside consortium.harness:
    - Only start_harness.py may import consortium.harness.ui (and only lazily).
    - consortium.harness.tools may not import ui or engine.
    - consortium.harness.permissions may not import ui, tools, or engine.
    """
    harness_dir = CONSORTIUM_ROOT / "harness"
    start_harness_file = harness_dir / "start_harness.py"
    violations: list[str] = []

    for edge in _collect_imports(harness_dir):
        rel_path, target, _ = edge
        if not rel_path.startswith("harness/ui/") and _is_module_or_submodule(
            target, "consortium.harness.ui"
        ):
            if rel_path != "harness/start_harness.py":
                violations.append(
                    f"Only start_harness.py may import consortium.harness.ui: "
                    f"{_format_edge(edge)}"
                )

        if rel_path.startswith("harness/tools/") and (
            _is_module_or_submodule(target, "consortium.harness.ui")
            or _is_module_or_submodule(target, "consortium.harness.engine")
        ):
            violations.append(
                f"consortium.harness.tools must not import ui or engine: "
                f"{_format_edge(edge)}"
            )

        if rel_path.startswith("harness/permissions/") and (
            _is_module_or_submodule(target, "consortium.harness.ui")
            or _is_module_or_submodule(target, "consortium.harness.tools")
            or _is_module_or_submodule(target, "consortium.harness.engine")
        ):
            violations.append(
                f"consortium.harness.permissions must not import ui, tools, or engine: "
                f"{_format_edge(edge)}"
            )

    # start_harness.py must not import consortium.harness.ui at module top level so
    # one-shot `--prompt` runs never load prompt_toolkit.
    tree = ast.parse(start_harness_file.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_module_or_submodule(alias.name, "consortium.harness.ui"):
                    violations.append(
                        f"Top-level ui import in start_harness.py:{node.lineno}: "
                        f"{alias.name}"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            if _is_module_or_submodule(node.module, "consortium.harness.ui"):
                violations.append(
                    f"Top-level ui import in start_harness.py:{node.lineno}: "
                    f"{node.module}"
                )

    assert not violations, "Harness internal layering violations:\n" + "\n".join(
        violations
    )


def test_api_models_import_isolation():
    """Importing consortium.api and all consortium.api.models.* modules must not pull forbidden modules."""
    api_dir = CONSORTIUM_ROOT / "api"
    models_dir = api_dir / "models"
    if not models_dir.exists():
        return

    module_names = ["consortium.api", "consortium.api.models"]
    for py_file in sorted(models_dir.rglob("*.py")):
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(REPO_ROOT).with_suffix("")
        module_names.append(".".join(rel.parts))

    forbidden_prefixes = (
        "fastapi",
        "aiohttp",
        "websockets",
        "consortium.server",
        "consortium.client",
        "consortium.framework",
        "consortium.harness",
        "consortium.cli",
    )

    script = (
        "import importlib, sys\n"
        f"modules = {module_names!r}\n"
        "for name in modules:\n"
        "    importlib.import_module(name)\n"
        f"forbidden = {forbidden_prefixes!r}\n"
        "leaked = sorted(\n"
        "    mod for mod in sys.modules\n"
        "    if any(mod == prefix or mod.startswith(prefix + '.') for prefix in forbidden)\n"
        ")\n"
        "if leaked:\n"
        "    print('LEAKED:' + ','.join(leaked))\n"
        "    sys.exit(1)\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"Import isolation check failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_api_transports_import_isolation():
    """The typed transports stand alone: importing them pulls in no server, client,
    framework or FastAPI code, so a client such as the harness can depend on
    consortium.api alone."""
    script = (
        "import sys\n"
        "import consortium.api.events, consortium.api.exceptions, consortium.api.rest\n"
        "forbidden = ('fastapi', 'starlette', 'consortium.server', 'consortium.client',\n"
        "             'consortium.framework', 'consortium.harness', 'consortium.cli')\n"
        "leaked = sorted(\n"
        "    mod for mod in sys.modules\n"
        "    if any(mod == prefix or mod.startswith(prefix + '.') for prefix in forbidden)\n"
        ")\n"
        "if leaked:\n"
        "    print('LEAKED:' + ','.join(leaked))\n"
        "    sys.exit(1)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"Import isolation check failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
