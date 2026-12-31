from __future__ import annotations

import ast
import json
import importlib.util
import re
import tomllib
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from packaging.version import Version


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SUPPORT_PLATFORMS = ["aiocqhttp", "qq_official"]


def load_package_module():
    spec = importlib.util.spec_from_file_location(
        "package_plugin", ROOT / "scripts" / "package_plugin.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dev_version_includes_local_hour_and_minute(monkeypatch) -> None:
    package_plugin = load_package_module()

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 7, 15, 9, 5, tzinfo=tz)

    monkeypatch.setattr(package_plugin, "datetime", FixedDateTime)

    assert package_plugin.build_dev_version("v0.2.0") == "v0.2.0-test.20260715.0905"


def test_dev_version_can_include_recognizable_label(monkeypatch) -> None:
    package_plugin = load_package_module()

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 7, 15, 9, 5, tzinfo=tz)

    monkeypatch.setattr(package_plugin, "datetime", FixedDateTime)

    assert (
        package_plugin.build_dev_version("v0.2.0", "template-manager")
        == "v0.2.0-test.20260715.0905.template-manager"
    )


def test_dev_version_rejects_invalid_label() -> None:
    package_plugin = load_package_module()

    with pytest.raises(ValueError, match="test-label"):
        package_plugin.build_dev_version("v0.2.0", "模板 管理")


def test_stable_versions_are_pep440_equivalent() -> None:
    package_plugin = load_package_module()

    assert package_plugin.versions_equivalent("v1.0.0", "1.0.0")
    assert package_plugin.project_version_for_package("v1.0.0") == "1.0.0"
    assert package_plugin.versions_equivalent("v1.1.0", "1.1.0")
    assert package_plugin.project_version_for_package("v1.1.0") == "1.1.0"
    assert package_plugin.versions_equivalent("v1.2.0", "1.2.0")
    assert package_plugin.project_version_for_package("v1.2.0") == "1.2.0"
    assert package_plugin.versions_equivalent("v1.3.0", "1.3.0")
    assert package_plugin.project_version_for_package("v1.3.0") == "1.3.0"
    assert package_plugin.versions_equivalent("v1.1.0-rc.1", "1.1.0rc1")
    assert package_plugin.project_version_for_package("v1.1.0-rc.1") == "1.1.0rc1"


def test_dev_version_has_valid_pep440_project_version() -> None:
    package_plugin = load_package_module()

    project_version = package_plugin.project_version_for_package(
        "v1.0.0-test.20260720.0905.template-manager"
    )

    assert project_version == "1.0.0.dev202607200905+template.manager"


def test_historical_test_fixture_builds_with_valid_project_version(
    tmp_path: Path,
) -> None:
    package_plugin = load_package_module()
    output = tmp_path / "historical-test.zip"

    package_plugin.build_archive(
        output,
        flat=False,
        package_version="0.2.0-test.phase1-template-page",
    )

    with zipfile.ZipFile(output) as archive:
        project_name = next(
            name for name in archive.namelist() if name.endswith("/pyproject.toml")
        )
        project = tomllib.loads(archive.read(project_name).decode("utf-8"))

    project_version = project["project"]["version"]
    assert project_version == "0.2.0.dev0+test.phase1.template.page"
    assert Version(project_version) == Version("0.2.0.dev0+test.phase1.template.page")


def test_dev_version_with_label_builds_end_to_end(tmp_path: Path, monkeypatch) -> None:
    package_plugin = load_package_module()
    base_version = package_plugin.read_plugin_version()

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 7, 20, 9, 5, tzinfo=tz)

    monkeypatch.setattr(package_plugin, "datetime", FixedDateTime)
    output = tmp_path / "labeled-dev.zip"

    assert (
        package_plugin.main(
            [
                "--dev-version",
                "--test-label",
                "template-manager",
                "--output",
                str(output),
            ]
        )
        == 0
    )

    with zipfile.ZipFile(output) as archive:
        root = archive.namelist()[0].rstrip("/")
        metadata = yaml.safe_load(archive.read(f"{root}/metadata.yaml"))
        main_text = archive.read(f"{root}/main.py").decode("utf-8")
        project = tomllib.loads(archive.read(f"{root}/pyproject.toml").decode("utf-8"))

    plugin_version = f"{base_version}-test.20260720.0905.template-manager"
    assert metadata["version"] == plugin_version
    assert re.search(rf'"{re.escape(plugin_version)}"', main_text)
    project_version = project["project"]["version"]
    assert project_version == (
        f"{Version(base_version)}.dev202607200905+template.manager"
    )
    Version(project_version)


def test_builtin_card_templates_are_in_package_file_list() -> None:
    package_plugin = load_package_module()

    files = package_plugin.iter_package_files()
    assert "templates/help_card.html" in files
    assert "templates/endpoint_card.html" in files
    assert "core/endpoint_cards.py" in files
    assert not any(path.startswith("templates/preview/") for path in files)
    assert "templates/github_card.html" in files
    assert "core/onebot_delivery.py" in files


def test_rebind_cli_is_explicitly_in_package_file_list() -> None:
    package_plugin = load_package_module()

    package_files = package_plugin.iter_package_files()
    assert "scripts/rebind_platform_id.py" in package_files
    assert not any(
        path.startswith("scripts/") and path != "scripts/rebind_platform_id.py"
        for path in package_files
    )


def test_packaged_python_does_not_use_stdlib_logging() -> None:
    package_plugin = load_package_module()
    python_files = [
        path for path in package_plugin.iter_package_files() if path.endswith(".py")
    ]
    assert "main.py" in python_files
    assert any(path.startswith("core/") for path in python_files)
    assert "scripts/rebind_platform_id.py" in python_files
    violations = []
    for relative_path in python_files:
        tree = ast.parse(
            (ROOT / relative_path).read_text(encoding="utf-8"),
            filename=relative_path,
        )
        for node in ast.walk(tree):
            imports_logging = (
                isinstance(node, ast.Import)
                and any(alias.name.split(".")[0] == "logging" for alias in node.names)
            ) or (
                isinstance(node, ast.ImportFrom)
                and (node.module or "").split(".")[0] == "logging"
            )
            calls_logging = isinstance(node, ast.Call) and any(
                isinstance(part, ast.Name) and part.id == "logging"
                for part in ast.walk(node.func)
            )
            if imports_logging or calls_logging:
                violations.append(f"{relative_path}:{node.lineno}")

    assert not violations, "Runtime logging usage: " + ", ".join(violations)


def test_opencode_runtime_and_config_are_in_package_file_list() -> None:
    package_plugin = load_package_module()
    package_files = package_plugin.iter_package_files()

    assert "integrations/opencode/webhook-notifier.ts" in package_files
    assert "integrations/opencode/opencode.jsonc" in package_files
    assert "integrations/opencode/webhook-notifier.test.ts" not in package_files


def test_omp_client_package_ships_entry_import_closure_without_tests() -> None:
    package_plugin = load_package_module()
    package_files = set(package_plugin.iter_package_files())
    client = ROOT / "integrations/omp"
    manifest = json.loads((client / "package.json").read_text(encoding="utf-8"))
    pending = [(client / entry).resolve() for entry in manifest["omp"]["extensions"]]
    reached: set[Path] = set()
    while pending:
        module = pending.pop()
        if module in reached:
            continue
        reached.add(module)
        source = module.read_text(encoding="utf-8")
        pending.extend((module.parent / spec).resolve() for spec in re.findall(r'from "(\.\.?/[^"]+)"', source))

    assert "integrations/omp/package.json" in package_files
    assert {path.relative_to(ROOT).as_posix() for path in reached} <= package_files
    assert all(path.parent == client for path in reached)
    assert not any(path.startswith("integrations/omp/") and path.endswith(".test.ts") for path in package_files)


def test_metadata_declares_exact_verified_platforms() -> None:
    metadata = yaml.safe_load((ROOT / "metadata.yaml").read_text(encoding="utf-8"))

    assert isinstance(metadata["support_platforms"], list)
    # These are AstrBot ADAPTER_NAME_2_TYPE keys; WebSocket is not a separate key.
    assert metadata["support_platforms"] == EXPECTED_SUPPORT_PLATFORMS


def test_dev_version_metadata_patch_preserves_support_platforms(
    tmp_path: Path,
) -> None:
    package_plugin = load_package_module()
    output = tmp_path / "plugin-dev.zip"

    package_plugin.build_archive(
        output,
        flat=False,
        package_version="v0.2.0-test.20260718.1200",
    )

    with zipfile.ZipFile(output) as archive:
        metadata_name = next(
            name for name in archive.namelist() if name.endswith("/metadata.yaml")
        )
        metadata = yaml.safe_load(archive.read(metadata_name))
        project_name = next(
            name for name in archive.namelist() if name.endswith("/pyproject.toml")
        )
        project_text = archive.read(project_name).decode("utf-8")

    assert metadata["version"] == "v0.2.0-test.20260718.1200"
    assert metadata["support_platforms"] == EXPECTED_SUPPORT_PLATFORMS
    assert 'version = "0.2.0.dev202607181200"' in project_text


def test_package_metadata_preserves_support_platforms(tmp_path: Path) -> None:
    package_plugin = load_package_module()
    output = tmp_path / "plugin.zip"

    package_plugin.build_archive(output, flat=False)

    with zipfile.ZipFile(output) as archive:
        metadata_name = next(
            name for name in archive.namelist() if name.endswith("/metadata.yaml")
        )
        metadata = yaml.safe_load(archive.read(metadata_name))

    assert metadata["support_platforms"] == EXPECTED_SUPPORT_PLATFORMS
