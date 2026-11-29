"""Static grep/AST-adjacent regression tests ensuring coordinate & scale math live only in coords.py."""

from __future__ import annotations

import ast
import io
from pathlib import Path
import re
import tokenize


PACKAGE_DIR = Path(__file__).resolve().parent.parent / "agy_computer_use"

ALLOWED_CAPTURE_DPI_IDENTIFIERS = {
    "enable_dpi_awareness",
    "_detect_display_dpi_scale",
    "dpi_aware",
    "_dpi_awareness_enabled",
    "dpi_scale",
    "display_dpi_scale",
    "SetProcessDpiAwarenessContext",
    "SetProcessDpiAwareness",
    "SetProcessDPIAware",
    "IsProcessDPIAware",
    "GetDpiForMonitor",
    "get_dpi_for_monitor",
    "GetDpiForSystem",
    "get_dpi_for_system",
    "WINDOWS_DEFAULT_DPI",
    "_WINDOWS_DEFAULT_DPI",
    "_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2",
    "_PROCESS_PER_MONITOR_DPI_AWARE",
    "_MDT_EFFECTIVE_DPI",
    "dpi_x",
    "dpi_y",
    "dpi",
}


def _non_coords_python_files() -> list[Path]:
    return sorted(
        path
        for path in PACKAGE_DIR.glob("*.py")
        if path.name != "coords.py"
    )


def _docstring_lines(source: str) -> set[int]:
    """Return 1-based line numbers spanned by module/class/function docstrings."""
    lines: set[int] = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_node = node.body[0]
                start = doc_node.lineno
                end = doc_node.end_lineno or start
                lines.update(range(start, end + 1))
    return lines


def test_no_1000_scaling_math_outside_coords() -> None:
    pattern = re.compile(r"(\*|/)\s*1000\b|\b1000\s*(\*|/)")
    offenders: list[str] = []
    for path in _non_coords_python_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.name}:{lineno}: {line.strip()}")
    assert not offenders, f"Found forbidden 1000 scaling math outside coords.py: {offenders}"


def test_no_dpi_outside_capture_awareness() -> None:
    word_dpi = re.compile(r"\bdpi\b", re.IGNORECASE)
    offenders: list[str] = []

    for path in _non_coords_python_files():
        text = path.read_text(encoding="utf-8")
        if path.name != "capture.py":
            for lineno, line in enumerate(text.splitlines(), 1):
                if word_dpi.search(line):
                    offenders.append(f"{path.name}:{lineno}: {line.strip()}")
            continue

        # In capture.py, DPI tokens outside docstrings/comments may only be
        # Win32 DPI awareness/query identifiers — never coordinate/DPI math.
        doc_lines = _docstring_lines(text)
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                continue
            if tok.start[0] in doc_lines:
                continue
            if "dpi" in tok.string.lower() and tok.string not in ALLOWED_CAPTURE_DPI_IDENTIFIERS:
                offenders.append(f"{path.name}:{tok.start[0]}: unexpected DPI token {tok.string!r}")

        dpi_scale_math = re.compile(r"dpi_scale\s*[\*/+\-]|[\*/+\-]\s*dpi_scale", re.IGNORECASE)
        for lineno, line in enumerate(text.splitlines(), 1):
            if dpi_scale_math.search(line):
                offenders.append(f"{path.name}:{lineno}: DPI scale math: {line.strip()}")

    assert not offenders, f"Found unexpected DPI usage/math: {offenders}"


def test_no_scale_arithmetic_outside_coords() -> None:
    word_scale = re.compile(r"\bscale\b", re.IGNORECASE)
    scale_arith = re.compile(r"scale\s*[\*/+\-]|[\*/+\-]\s*scale", re.IGNORECASE)
    offenders: list[str] = []

    for path in _non_coords_python_files():
        lines = path.read_text(encoding="utf-8").splitlines()
        if path.name in ("capture.py", "server.py"):
            for lineno, line in enumerate(lines, 1):
                if scale_arith.search(line):
                    offenders.append(f"{path.name}:{lineno}: {line.strip()}")
        else:
            for lineno, line in enumerate(lines, 1):
                if word_scale.search(line):
                    offenders.append(f"{path.name}:{lineno}: {line.strip()}")

    assert not offenders, f"Found forbidden scale reference/arithmetic outside coords.py: {offenders}"
