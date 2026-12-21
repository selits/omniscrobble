"""Unit and graph-validation tests for the pure-Python dashboard ES module bundler (CQ-031)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import build_dashboard_bundle as bundler


def test_all_dashboard_modules_are_valid_explicit_es_modules() -> None:
    """Every dashboard module uses explicit ES module syntax and passes graph validation."""
    parsed = [
        bundler.parse_module(name, (bundler.MODULE_DIR / name).read_text(encoding="utf-8")) for name in bundler.MODULES
    ]
    assert len(parsed) == len(bundler.MODULES)
    for mod in parsed:
        assert mod.is_esm, f"{mod.name} must declare explicit ES module imports/exports"
        assert mod.exports, f"{mod.name} must declare at least one export"
    bundler.validate_module_graph(parsed)


def test_validate_module_graph_rejects_missing_module(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text("import { missing } from './nope.js';\nexport function run() {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown module './nope.js'"):
        bundler.build_bundle(module_dir=tmp_path, modules=("a.js",))


def test_validate_module_graph_rejects_unexported_symbol(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text("function secret() {}\nexport function pub() {}\n", encoding="utf-8")
    (tmp_path / "b.js").write_text(
        "import { secret } from './a.js';\nexport function run() { return secret(); }\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="'secret' is not exported by './a.js'"):
        bundler.build_bundle(module_dir=tmp_path, modules=("a.js", "b.js"))


def test_validate_module_graph_rejects_duplicate_exports(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text("export function dup() {}\nexport { dup };\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate export 'dup'"):
        bundler.build_bundle(module_dir=tmp_path, modules=("a.js",))


def test_validate_module_graph_rejects_forward_non_function_import(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text(
        "import { VALUE } from './b.js';\nexport function read() { return VALUE; }\n", encoding="utf-8"
    )
    (tmp_path / "b.js").write_text("export const VALUE = 42;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="forward import 'VALUE' from './b.js' must be a function export"):
        bundler.build_bundle(module_dir=tmp_path, modules=("a.js", "b.js"))


def test_bundler_compiles_backward_and_forward_function_imports(tmp_path: Path) -> None:
    (tmp_path / "a.js").write_text(
        "import { ping } from './b.js';\nexport function callPing(x) { return ping(x); }\n", encoding="utf-8"
    )
    (tmp_path / "b.js").write_text(
        "import { callPing as invoke } from './a.js';\n"
        "export function ping(x) { return x + 1; }\n"
        "export function roundTrip(x) { return invoke(x); }\n",
        encoding="utf-8",
    )
    output = bundler.build_bundle(module_dir=tmp_path, modules=("a.js", "b.js"))
    assert "const ping = (...__args) => __omniExports['./b.js'].ping(...__args);" in output
    assert "const { callPing: invoke } = __require('./a.js');" in output
    assert "window.OmniscrobbleModules = Object.freeze(__omniExports);" in output


def test_sync_bundle_writes_and_checks_both_outputs(tmp_path: Path) -> None:
    module_dir = tmp_path / "modules"
    module_dir.mkdir()
    (module_dir / "a.js").write_text("export function hello() { return 'ok'; }\n", encoding="utf-8")
    output = tmp_path / "app" / "static" / "dashboard.js"
    docs_output = tmp_path / "docs" / "assets" / "dashboard.js"

    assert (
        bundler.sync_bundle(
            output=output, docs_output=docs_output, check=False, module_dir=module_dir, modules=("a.js",)
        )
        == 0
    )
    assert output.is_file() and docs_output.is_file()
    assert output.read_text(encoding="utf-8") == docs_output.read_text(encoding="utf-8")

    assert (
        bundler.sync_bundle(
            output=output, docs_output=docs_output, check=True, module_dir=module_dir, modules=("a.js",)
        )
        == 0
    )

    docs_output.write_text("// stale mirror\n", encoding="utf-8")
    assert (
        bundler.sync_bundle(
            output=output, docs_output=docs_output, check=True, module_dir=module_dir, modules=("a.js",)
        )
        == 1
    )

    docs_output.unlink()
    assert (
        bundler.sync_bundle(
            output=output, docs_output=docs_output, check=True, module_dir=module_dir, modules=("a.js",)
        )
        == 1
    )

    bundler.sync_bundle(output=output, docs_output=docs_output, check=False, module_dir=module_dir, modules=("a.js",))
    output.write_text("// stale app bundle\n", encoding="utf-8")
    assert (
        bundler.sync_bundle(
            output=output, docs_output=docs_output, check=True, module_dir=module_dir, modules=("a.js",)
        )
        == 1
    )
