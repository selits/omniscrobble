"""Reject new Ruff diagnostics while recording legacy debt explicitly."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "ruff_baseline.json"
SCOPE = ("app", "tests", "scripts")


@dataclass(frozen=True)
class Diagnostic:
    path: str
    code: str
    message: str
    line: int
    fingerprint: str


def fingerprint(path: str, code: str, message: str, source_line: str) -> str:
    """Keep debt stable when lines move, without accepting changed violations."""
    message = re.sub(r"\bline \d+\b", "line <number>", message)
    value = json.dumps([path, code, message, source_line.strip()], ensure_ascii=True)
    return hashlib.sha256(value.encode()).hexdigest()


def compare_counts(current: Mapping[str, int], baseline: Mapping[str, int]) -> tuple[Counter[str], Counter[str]]:
    """Preserve multiplicity so duplicating a grandfathered line still fails."""
    return Counter(current) - Counter(baseline), Counter(baseline) - Counter(current)


def read_diagnostics() -> tuple[str, list[Diagnostic]]:
    version = subprocess.run(
        [sys.executable, "-m", "ruff", "--version"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *SCOPE, "--output-format=json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode not in (0, 1):
        raise ValueError(result.stderr.strip() or "Ruff did not complete")
    records: list[dict[str, Any]] = json.loads(result.stdout)
    sources: dict[str, list[str]] = {}
    diagnostics = []
    for record in records:
        file = Path(record["filename"]).resolve()
        path = file.relative_to(ROOT).as_posix()
        if path not in sources:
            sources[path] = file.read_text(encoding="utf-8").splitlines()
        line = int(record["location"]["row"])
        source_line = sources[path][line - 1] if line <= len(sources[path]) else ""
        code, message = str(record["code"]), str(record["message"])
        diagnostics.append(Diagnostic(path, code, message, line, fingerprint(path, code, message, source_line)))
    return version, diagnostics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-baseline", action="store_true", help="Explicitly record debt for review; never used by CI"
    )
    args = parser.parse_args(argv)
    try:
        version, diagnostics = read_diagnostics()
        counts = Counter(item.fingerprint for item in diagnostics)
        details = {item.fingerprint: item for item in diagnostics}
        if args.write_baseline:
            entries = [
                {"fingerprint": key, "path": details[key].path, "code": details[key].code, "count": count}
                for key, count in sorted(counts.items(), key=lambda pair: (details[pair[0]].path, pair[0]))
            ]
            BASELINE.write_text(
                json.dumps({"version": 1, "ruff": version, "scope": list(SCOPE), "entries": entries}, indent=2) + "\n",
                encoding="utf-8",
            )
            print(
                f"Recorded {sum(counts.values())} existing Ruff diagnostics. Review baseline changes before committing."
            )
            return 0
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        if baseline.get("version") != 1 or baseline.get("ruff") != version or baseline.get("scope") != list(SCOPE):
            raise ValueError("Baseline schema, Ruff version or scope differs; review and explicitly regenerate it")
        accepted: Counter[str] = Counter()
        for entry in baseline["entries"]:
            key, count = entry["fingerprint"], entry["count"]
            if key in accepted or not re.fullmatch(r"[0-9a-f]{64}", key) or type(count) is not int or count <= 0:
                raise ValueError("Invalid or duplicate baseline entry")
            accepted[key] = count
        added, removed = compare_counts(counts, accepted)
        if added:
            for key, count in added.items():
                item = details[key]
                print(f"{item.path}:{item.line}: {item.code} {item.message} ({count} new)")
            print(f"Failed: {sum(added.values())} new Ruff diagnostics. Fix them before updating the baseline.")
            return 1
        if removed:
            print(f"Resolved {sum(removed.values())} diagnostics. Run --write-baseline and review the reduced debt.")
            return 1
        print(
            f"Ruff passed: no new diagnostics; {sum(counts.values())} existing diagnostics match the reviewed baseline."
        )
        return 0
    except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.CalledProcessError) as error:
        print(f"Quality check failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
