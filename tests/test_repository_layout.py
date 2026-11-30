"""Boundaries between the shared package and the independent services (README, Project layout).

- `rezerv_common` imports no service and no tests or tools: services depend on it, never
  the other way round.
- A service's application code imports no other service, and no tests or tools (no fake
  data in production).
- A service's tests and tools import no other service either: each service is built,
  tested and deployed on its own.
"""

import ast
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
COMMON_PACKAGE = REPOSITORY / "packages" / "rezerv_common" / "src" / "rezerv_common"
# services/<folder>/src/<package>: the service folder name -> its application package.
SERVICES = {
    path.parent.parent.name: path
    for path in REPOSITORY.glob("services/*/src/*")
    if path.is_dir() and not path.name.startswith((".", "_"))
}
SERVICE_PACKAGES = {path.name for path in SERVICES.values()}


def imported_modules(directory: Path) -> dict[str, set[str]]:
    """The absolute module names each Python file under the directory imports."""
    found: dict[str, set[str]] = {}
    for source_file in directory.rglob("*.py"):
        tree = ast.parse(source_file.read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names.add(node.module)
        found[source_file.relative_to(REPOSITORY).as_posix()] = names
    return found


def violations(directory: Path, is_forbidden) -> dict[str, list[str]]:
    """Files under the directory that import a forbidden module, with those modules."""
    result = {}
    for path, modules in imported_modules(directory).items():
        bad = sorted(name for name in modules if is_forbidden(name))
        if bad:
            result[path] = bad
    return result


def other_service(service_folder: str):
    """A rule: the module belongs to a service other than this one."""
    others = SERVICE_PACKAGES - {SERVICES[service_folder].name}
    other_folders = set(SERVICES) - {service_folder}

    def is_forbidden(name: str) -> bool:
        parts = name.split(".")
        return parts[0] in others or (
            parts[0] == "services" and len(parts) > 1 and parts[1] in other_folders
        )

    return is_forbidden


def test_the_layout_is_found() -> None:
    assert COMMON_PACKAGE.is_dir()
    assert "whatsapp_ai" in SERVICES


def test_shared_package_imports_no_service_tests_or_tools() -> None:
    forbidden = SERVICE_PACKAGES | {"tests", "tools", "services"}

    assert violations(COMMON_PACKAGE, lambda name: name.split(".")[0] in forbidden) == {}


def test_application_code_imports_no_other_service_tests_or_tools() -> None:
    found = {}
    for folder, package in SERVICES.items():
        crosses = other_service(folder)
        found |= violations(
            package,
            lambda name, crosses=crosses: (
                crosses(name) or name.split(".")[0] in {"tests", "tools", "services"}
            ),
        )

    assert found == {}


def test_tests_and_tools_import_no_other_service() -> None:
    found = {}
    for folder in SERVICES:
        for part in ("tests", "tools"):
            directory = REPOSITORY / "services" / folder / part
            if directory.is_dir():
                found |= violations(directory, other_service(folder))

    assert found == {}
