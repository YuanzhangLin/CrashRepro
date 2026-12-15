"""
Second-hop context: mirror manual analysis (read strings.xml, grep related symbols).

This is not semantic/vector search: deterministic grep + res/values* + small file windows.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .parse_stack import StackFrame


def _skip_path(p: Path) -> bool:
    parts = set(p.parts)
    if "build" in parts or ".gradle" in parts or "node_modules" in parts:
        return True
    return False


def _under_src(path: Path) -> bool:
    return "src" in path.parts and not _skip_path(path)


def extract_r_string_refs(text: str) -> Set[str]:
    return set(re.findall(r"\bR\.string\.(\w+)\b", text))


def extract_set_get_item_literals(text: str) -> Set[str]:
    """String keys passed to setItem/getItem (ASCII)."""
    out: Set[str] = set()
    for pat in (
        r"\.setItem\s*\(\s*\"([^\"\\]+)\"\s*,",
        r"\.getItem\s*\(\s*\"([^\"\\]+)\"\s*\)",
    ):
        out.update(re.findall(pat, text))
    return out


def _parse_string_xml_for_name(content: str, name: str) -> Optional[str]:
    m = re.search(rf'<string\s+name="{re.escape(name)}"[^>]*>([^<]*)</string>', content)
    if m:
        return m.group(1).strip()
    return None


def collect_string_resource_values(repo: Path, string_name: str) -> Dict[str, str]:
    """Collect <string name> from res/values*/**/*.xml (values = folder name)."""
    out: Dict[str, str] = {}
    for xml in repo.rglob("*.xml"):
        if not _under_src(xml):
            continue
        try:
            rel = xml.relative_to(repo.resolve())
        except ValueError:
            continue
        parts = rel.parts
        if "res" not in parts:
            continue
        i = parts.index("res")
        if i + 1 >= len(parts) or not parts[i + 1].startswith("values"):
            continue
        folder = parts[i + 1]
        locale = folder.replace("values-", "") if folder != "values" else "values"
        try:
            content = xml.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        val = _parse_string_xml_for_name(content, string_name)
        if val is not None:
            key = f"{locale} ({xml.name})"
            out[key] = val
    return out


def _read_lines(path: Path, lo: int, hi: int) -> str:
    """1-based inclusive line range."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    lo = max(1, lo)
    hi = min(len(lines), hi)
    buf = []
    for i in range(lo - 1, hi):
        buf.append(f"{i + 1:5d} | {lines[i]}")
    return "\n".join(buf)


def grep_symbol(
    repo: Path,
    needle: str,
    *,
    suffixes: Tuple[str, ...] = (".java", ".kt", ".xml"),
    max_hits: int = 20,
) -> List[Tuple[Path, int, str]]:
    """Linear scan under src/ (Android repos are usually small enough)."""
    paths: List[Path] = []
    for path in repo.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if not _under_src(path):
            continue
        paths.append(path)
    # Prefer source files over res/values spam when the same needle hits both.
    paths.sort(
        key=lambda p: (0 if p.suffix in (".java", ".kt") else 1, str(p.resolve()))
    )
    hits: List[Tuple[Path, int, str]] = []
    for idx, path in enumerate(paths):
        if idx >= 8000:
            break
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if needle in line:
                hits.append((path, i, line.strip()[:400]))
                if len(hits) >= max_hits:
                    return hits
    return hits


def read_windows_for_hits(
    hits: List[Tuple[Path, int, str]],
    *,
    context: int = 18,
    max_windows: int = 4,
    block_title_prefix: str = "### grep hit —",
) -> List[str]:
    """Deduplicate by file, take first hit per file, read window."""
    seen: Set[Path] = set()
    blocks: List[str] = []
    for path, line_no, _ in hits:
        if path in seen:
            continue
        seen.add(path)
        if len(blocks) >= max_windows:
            break
        try:
            lo = line_no - context
            hi = line_no + context
            snippet = _read_lines(path, lo, hi)
        except OSError:
            continue
        blocks.append(f"{block_title_prefix} {path}:{line_no}\n```\n{snippet}\n```\n")
    return blocks


def _norm_res_value(s: str) -> str:
    """Unescape common Android XML / JSON escapes for comparison."""
    return s.replace("\\'", "'").replace('\\"', '"').strip()


def build_i18n_key_mismatch_hints(meta: Dict[str, Any]) -> str:
    """
    Emit a deterministic hint when snippets both (a) use a literal key with setItem/getItem
    and (b) reference an R.string resource whose translated values vary by locale so that the
    same literal matches some locales but not others. No app-specific resource ids — only keys
    that already appear as R.string in the stack snippets.
    """
    literals: List[str] = sorted(set(meta.get("setitem_literals") or []))
    str_res: Dict[str, Dict[str, str]] = meta.get("string_resources") or {}
    # Only resources actually referenced via R.string in snippet text (already collected above).
    refs_from_snippets: Set[str] = set(meta.get("r_string_refs") or [])

    if not literals or not str_res:
        return ""

    lines: List[str] = []
    seen_pairs: Set[Tuple[str, str]] = set()

    for ref in sorted(str_res.keys()):
        if ref not in refs_from_snippets:
            continue
        locale_map = str_res.get(ref) or {}
        if not locale_map:
            continue

        distinct_vals = {_norm_res_value(v) for v in locale_map.values()}
        if len(distinct_vals) < 2:
            continue

        for lit in literals:
            mismatches = [
                (k, _norm_res_value(v))
                for k, v in locale_map.items()
                if _norm_res_value(v) != lit
            ]
            matches = [
                (k, _norm_res_value(v))
                for k, v in locale_map.items()
                if _norm_res_value(v) == lit
            ]
            if not mismatches or not matches:
                continue
            pair = (lit, ref)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)

            meta["deterministic_hints"].append(
                {
                    "kind": "field_key_i18n_mismatch",
                    "string_resource": ref,
                    "code_literal": lit,
                    "matching_locales_preview": matches[:8],
                    "mismatch_locales_preview": mismatches[:8],
                }
            )
            mx = "\n".join(f"  - {loc}: {val!r}" for loc, val in mismatches[:12])
            lines.append(
                f"""### IMPORTANT — Deterministic i18n / field-key mismatch (must use in root_cause)
- Stack snippets use the **hard-coded** string `{lit!r}` when resolving a name keyed lookup (e.g. `setItem` / `getItem` / similar maps shown in the stack).
- The same snippets reference **`R.string.{ref}`**, whose **`res/values*`** entries **vary by locale**.
- Values **equal** to `{lit!r}` occur in **some** locales but **not** in others — locales where the translated value differs (examples):
{mx}
- If application code indexes structure by **`{lit!r}`** while another path builds keys from **localized `getString(R.string.{ref})` values**, lookups can fail under non-matching locales — treat this as **hard-coded key vs localized resource value**, not vague "map not initialized" / "model incomplete".
- Tie **preconditions / reproduction**, when plausible, to app or **system locale**."""
            )

    return "\n".join(lines).strip()


def build_grep_needles(r_refs: Set[str], literals: Set[str]) -> List[str]:
    """Derive grep needles only from identifiers present in snippets (no baked-in cases)."""
    needles: List[str] = []

    for ref in sorted(r_refs):
        needles.append(f"R.string.{ref}")

    literal_list = sorted(
        literals,
        key=lambda s: (-len(s), s),
    )
    max_lit = 5
    min_len = 3
    for lit in literal_list[:max_lit]:
        if len(lit) < min_len:
            continue
        needles.append(f'.setItem("{lit}"')
        needles.append(f'.getItem("{lit}"')

    out: List[str] = []
    seen: Set[str] = set()
    for n in needles:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def enrich_context(
    repo_root: Path,
    snippets: List[Tuple[StackFrame, Path, str]],
) -> Tuple[str, Dict[str, Any]]:
    """
    Build extra markdown for LLM from:
    - R.string.* refs in stack snippets → multi-locale values
    - setItem/getItem string literals → optional grep for related defs
    - grep for needles derived only from R.string refs and setItem/getItem literals in snippets
    """
    repo_root = repo_root.resolve()
    combined = "\n".join(s for _, _, s in snippets)

    meta: Dict[str, Any] = {
        "r_string_refs": [],
        "setitem_literals": [],
        "string_resources": {},
        "grep_runs": [],
        "deterministic_hints": [],
    }

    parts: List[str] = []

    # 1) R.string.* → values
    r_refs = extract_r_string_refs(combined)
    meta["r_string_refs"] = sorted(r_refs)
    for ref in sorted(r_refs):
        vals = collect_string_resource_values(repo_root, ref)
        if vals:
            meta["string_resources"][ref] = vals
            lines = [f"- {k}: {v!r}" for k, v in sorted(vals.items())]
            parts.append(
                f"### String resource `{ref}` (from R.string in snippets)\n"
                + "\n".join(lines)
                + "\n"
            )

    # 2) setItem("...") / getItem("...") literals
    literals = extract_set_get_item_literals(combined)
    meta["setitem_literals"] = sorted(literals)
    if literals:
        parts.append(
            "### String literals used as map keys / field names in snippets\n"
            + "\n".join(f"- `{x}`" for x in sorted(literals))
            + "\n"
        )

    # 3) Grep needles from snippet-derived symbols only (no hard-coded app identifiers)
    second_needles = build_grep_needles(r_refs, literals)
    for n in second_needles:
        hits = grep_symbol(repo_root, n, max_hits=15)
        if not hits:
            continue
        meta["grep_runs"].append({"needle": n, "hits": len(hits)})
        parts.append(f"### Grep `{n}` (first occurrences in Java/XML)\n")
        for path, line_no, line in hits[:8]:
            rel = path
            try:
                rel = path.relative_to(repo_root)
            except ValueError:
                pass
            parts.append(f"- `{rel}:{line_no}` {line[:240]}\n")
        parts.extend(read_windows_for_hits(hits[:4], max_windows=2))

    if not parts:
        return (
            "(No automatic cross-repo enrichment; stack snippets had no R.string refs "
            "and no derivable grep needles from setItem/getItem literals.)",
            meta,
        )
    body = "\n".join(parts).strip()
    key_hint = build_i18n_key_mismatch_hints(meta)
    if key_hint:
        body = body + "\n\n" + key_hint
    return body, meta

