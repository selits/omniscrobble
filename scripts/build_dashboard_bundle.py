#!/usr/bin/env python3
"""Bundle ordered dashboard ES source modules into a standalone browser script."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_DIR = ROOT / "app" / "static" / "dashboard_modules"
OUTPUT = ROOT / "app" / "static" / "dashboard.js"
DOCS_OUTPUT = ROOT / "docs" / "assets" / "dashboard.js"
MODULES = (
    "api.js",
    "ui.js",
    "up_next.js",
    "incognito.js",
    "core.js",
    "accounts.js",
    "settings_notifications.js",
    "settings_reconcile.js",
    "settings_rules.js",
    "settings_trackers.js",
    "settings.js",
    "reconciliation.js",
    "playback.js",
    "activity.js",
    "cowatch.js",
    "diagnostics.js",
    "webhook_tests.js",
    "arr.js",
    "tracker_auth.js",
    "webhook_inspector.js",
    "analytics_export.js",
    "watch_lists.js",
    "automation_rules.js",
    "command_palette.js",
    "stream.js",
)

_IMPORT_RE = re.compile(
    r"^[ \t]*import\s*\{([^}]+)\}\s*from\s*['\"](\./[A-Za-z0-9_.-]+\.js)['\"]\s*;?[ \t]*\n?",
    re.MULTILINE,
)
_EXPORT_DECL_RE = re.compile(
    r"^([ \t]*)export\s+(?:(async\s+)?function|class|(const|let))\s+([A-Za-z_$][A-Za-z0-9_$]*)\b",
    re.MULTILINE,
)
_EXPORT_LIST_RE = re.compile(
    r"^[ \t]*export\s*\{([^}]+)\}\s*;?[ \t]*\n?",
    re.MULTILINE,
)
_FN_DEF_RE = re.compile(
    r"^[ \t]*(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(",
    re.MULTILINE,
)


@dataclass(frozen=True)
class ModuleImport:
    source: str
    bindings: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ModuleExport:
    exported: str
    local: str
    kind: str  # "function" | "value"


@dataclass(frozen=True)
class ParsedModule:
    name: str
    imports: tuple[ModuleImport, ...]
    exports: dict[str, ModuleExport]
    body: str
    is_esm: bool


def _parse_specifiers(raw: str) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        if " as " in cleaned:
            left, right = cleaned.split(" as ", 1)
            pairs.append((left.strip(), right.strip()))
        else:
            pairs.append((cleaned, cleaned))
    return tuple(pairs)


def parse_module(name: str, source: str) -> ParsedModule:
    """Parse top-level ES module imports and exports from a dashboard module."""
    imports: list[ModuleImport] = []
    exports: dict[str, ModuleExport] = {}
    has_esm = False

    def collect_import(match: re.Match[str]) -> str:
        nonlocal has_esm
        has_esm = True
        bindings = _parse_specifiers(match.group(1))
        dep_path = match.group(2)
        if not bindings:
            raise ValueError(f"{name}: empty import list from {dep_path}")
        imports.append(ModuleImport(source=dep_path, bindings=bindings))
        return ""

    transformed = _IMPORT_RE.sub(collect_import, source)
    declared_functions = set(_FN_DEF_RE.findall(transformed))

    def strip_export_decl(match: re.Match[str]) -> str:
        nonlocal has_esm
        has_esm = True
        indent = match.group(1)
        is_async = match.group(2)
        var_kind = match.group(3)
        symbol = match.group(4)
        if symbol in exports:
            raise ValueError(f"{name}: duplicate export '{symbol}'")
        if var_kind:
            kind = "value"
            decl = f"{var_kind} {symbol}"
        elif "class" in match.group(0):
            kind = "value"
            decl = f"class {symbol}"
        else:
            kind = "function"
            decl = f"{is_async or ''}function {symbol}"
            declared_functions.add(symbol)
        exports[symbol] = ModuleExport(exported=symbol, local=symbol, kind=kind)
        return f"{indent}{decl}"

    transformed = _EXPORT_DECL_RE.sub(strip_export_decl, transformed)

    def collect_export_list(match: re.Match[str]) -> str:
        nonlocal has_esm
        has_esm = True
        for local, exported in _parse_specifiers(match.group(1)):
            if exported in exports:
                raise ValueError(f"{name}: duplicate export '{exported}'")
            kind = "function" if local in declared_functions else "value"
            exports[exported] = ModuleExport(exported=exported, local=local, kind=kind)
        return ""

    transformed = _EXPORT_LIST_RE.sub(collect_export_list, transformed)
    return ParsedModule(
        name=name,
        imports=tuple(imports),
        exports=exports,
        body=transformed.rstrip(),
        is_esm=has_esm,
    )


def validate_module_graph(parsed_modules: list[ParsedModule]) -> None:
    """Verify every imported module and symbol exists and respects load-order safety."""
    index_by_id = {f"./{mod.name}": idx for idx, mod in enumerate(parsed_modules)}
    by_id = {f"./{mod.name}": mod for mod in parsed_modules}

    for idx, mod in enumerate(parsed_modules):
        for imp in mod.imports:
            if imp.source not in by_id:
                raise ValueError(f"{mod.name}: imports unknown module '{imp.source}'")
            target = by_id[imp.source]
            target_idx = index_by_id[imp.source]
            for orig, _local in imp.bindings:
                if orig not in target.exports:
                    raise ValueError(f"{mod.name}: '{orig}' is not exported by '{imp.source}'")
                if target_idx >= idx and target.exports[orig].kind != "function":
                    raise ValueError(
                        f"{mod.name}: forward import '{orig}' from '{imp.source}' must be a function export"
                    )


def _emit_esm_module(mod: ParsedModule, index_by_id: dict[str, int]) -> str:
    mod_id = f"./{mod.name}"
    mod_idx = index_by_id[mod_id]
    lines: list[str] = [
        f"// ---- {mod.name} ----",
        f"__registerModule('{mod_id}', (__exports, __require, __export) => {{",
    ]

    if mod.exports:
        export_pairs = ", ".join(f"{exp.exported}: () => {exp.local}" for exp in mod.exports.values())
        lines.append(f"    __export(__exports, {{ {export_pairs} }});")

    for imp in mod.imports:
        target_idx = index_by_id[imp.source]
        if target_idx < mod_idx:
            binding_parts = [orig if orig == local else f"{orig}: {local}" for orig, local in imp.bindings]
            lines.append(f"    const {{ {', '.join(binding_parts)} }} = __require('{imp.source}');")
        else:
            for orig, local in imp.bindings:
                lines.append(f"    const {local} = (...__args) => __omniExports['{imp.source}'].{orig}(...__args);")

    lines.append(mod.body)
    lines.append("});")
    return "\n".join(lines) + "\n"


def build_bundle(module_dir: Path = MODULE_DIR, modules: tuple[str, ...] = MODULES) -> str:
    """Compile and validate ordered dashboard ES modules into a standalone browser script."""
    parsed_modules: list[ParsedModule] = []
    for module in modules:
        module_path = module_dir / module
        if not module_path.is_file():
            raise FileNotFoundError(f"Dashboard source module missing: {module_path}")
        parsed_modules.append(parse_module(module, module_path.read_text(encoding="utf-8")))

    validate_module_graph(parsed_modules)
    index_by_id = {f"./{mod.name}": idx for idx, mod in enumerate(parsed_modules)}
    esm_modules = [mod for mod in parsed_modules if mod.is_esm]
    legacy_modules = [mod for mod in parsed_modules if not mod.is_esm]

    if not esm_modules:
        return "\n".join(f"// ---- {mod.name} ----\n{mod.body}\n" for mod in parsed_modules)

    runtime_header = """(() => {
    'use strict';
    const __omniFactories = Object.create(null);
    const __omniExports = Object.create(null);
    const __omniLoaded = Object.create(null);

    function __export(target, bindings) {
        for (const [name, getter] of Object.entries(bindings)) {
            Object.defineProperty(target, name, {
                enumerable: true,
                configurable: true,
                get: getter,
            });
        }
    }

    function __registerModule(id, factory) {
        __omniFactories[id] = factory;
        if (!__omniExports[id]) {
            __omniExports[id] = Object.create(null);
        }
    }

    function __require(id) {
        if (!__omniLoaded[id]) {
            const factory = __omniFactories[id];
            if (!factory) {
                throw new Error(`Unknown dashboard module: ${id}`);
            }
            __omniLoaded[id] = true;
            factory(__omniExports[id], __require, __export);
        }
        return __omniExports[id];
    }

    function __exposeModuleFunctions(exportsObj) {
        for (const key of Object.keys(exportsObj)) {
            const value = exportsObj[key];
            if (typeof value === 'function') {
                window[key] = value;
            }
        }
    }
"""

    sections: list[str] = [runtime_header]
    for mod in esm_modules:
        sections.append(_emit_esm_module(mod, index_by_id))

    boot_lines = ["    // Initialize ES modules in declared order and publish explicit DOM/public function exports."]
    for mod in esm_modules:
        mod_id = f"./{mod.name}"
        boot_lines.append(f"    __exposeModuleFunctions(__require('{mod_id}'));")
    boot_lines.append("    window.OmniscrobbleModules = Object.freeze(__omniExports);")
    boot_lines.append("})();\n")
    sections.append("\n".join(boot_lines))

    for mod in legacy_modules:
        sections.append(f"// ---- {mod.name} ----\n{mod.body}\n")

    return "\n".join(sections)


def sync_bundle(
    output: Path = OUTPUT,
    docs_output: Path = DOCS_OUTPUT,
    *,
    check: bool = False,
    module_dir: Path = MODULE_DIR,
    modules: tuple[str, ...] = MODULES,
) -> int:
    """Build or verify both the app bundle and the GitHub Pages mirror."""
    bundle = build_bundle(module_dir=module_dir, modules=modules)
    targets = (output, docs_output)
    if check:
        stale = [target for target in targets if not target.is_file() or target.read_text(encoding="utf-8") != bundle]
        if stale:
            stale_display = ", ".join(_display_path(path) for path in stale)
            print(
                f"Dashboard JavaScript bundle is out of date ({stale_display}); run scripts/build_dashboard_bundle.py"
            )
            return 1
        print("Dashboard JavaScript bundle and docs mirror are up to date.")
        return 0
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(bundle, encoding="utf-8")
    target_display = " and ".join(_display_path(path) for path in targets)
    print(f"Bundled {len(modules)} dashboard modules into {target_display}")
    return 0


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the browser bundle or docs mirror is out of date",
    )
    args = parser.parse_args()
    return sync_bundle(check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
