from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

from .parse_stack import StackFrame


def _outer_class(class_name: str) -> str:
    """com.foo.Bar$1 -> com.foo.Bar"""
    if "$" in class_name:
        return class_name.split("$", 1)[0]
    return class_name


def find_source_file(repo_root: Path, class_name: str, file_hint: str) -> Optional[Path]:
    """Locate source file under an Android Gradle tree."""
    repo_root = repo_root.resolve()
    outer = _outer_class(class_name)
    pkg_slash = outer.replace(".", "/")
    name_only = Path(file_hint).name

    candidates: List[Path] = []

    for ext in (".java", ".kt"):
        rel = f"{pkg_slash}{ext}"
        for p in repo_root.rglob(rel):
            if "src" in p.parts and p.is_file():
                candidates.append(p)

    if not candidates:
        for p in repo_root.rglob(name_only):
            if "src" in p.parts and p.suffix in (".java", ".kt") and p.is_file():
                candidates.append(p)

    if not candidates:
        return None

    # Prefer main over androidTest, shorter path
    def score(p: Path) -> Tuple[int, int]:
        s = str(p)
        pen = 0 if "androidTest" not in s else 2
        if "main" in p.parts:
            pen -= 1
        return (pen, len(s))

    return sorted(candidates, key=score)[0]


def read_snippet(path: Path, line: int, *, context: int = 45) -> str:
    """Read line range with 1-based line numbers (as in stack traces)."""
    if not path.is_file():
        return f"[missing file: {path}]"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    lo = max(0, line - 1 - context)
    hi = min(len(lines), line + context)
    out = []
    for i in range(lo, hi):
        out.append(f"{i + 1:5d} | {lines[i]}")
    return "\n".join(out)


def collect_snippets(
    repo_root: Path,
    frames: List[StackFrame],
    *,
    context: int = 40,
    max_files: int = 6,
) -> List[Tuple[StackFrame, Path, str]]:
    """Resolve files for stack frames and read snippets."""
    repo_root = repo_root.resolve()
    results: List[Tuple[StackFrame, Path, str]] = []
    seen_paths: set = set()

    for fr in frames:
        if len(results) >= max_files:
            break
        if fr.line is None:
            continue
        path = find_source_file(repo_root, fr.class_name, fr.file)
        if path is None:
            continue
        key = (path.resolve(), fr.line)
        if key in seen_paths:
            continue
        seen_paths.add(key)
        snippet = read_snippet(path, fr.line, context=context)
        results.append((fr, path, snippet))

    return results
