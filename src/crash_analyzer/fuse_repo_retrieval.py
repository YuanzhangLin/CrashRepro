"""
Repository retrieval driven by FUSE-style diagnosis (no stack).

Typical pipeline for *fix planning*:

1. Root-cause text (only narrative input) → quoted phrases + optional category hooks → grep seeds.
2. Deterministic grep under app ``src/`` + small read windows (`grep_symbol` / `read_windows_for_hits`).
3. Optional LLM step: ``synthesize_fuse_fix_plan(root_cause, retrieval_excerpt, llm_call)`` produces
   a solution **not** read from ``suggested_mitigation`` in JSON.

Legacy JSON path ``retrieve_from_fuse_diagnosis`` still uses evidence / primary_cause / trail fields to
build seeds (not mitigation). For "根因-only" retrieval use ``retrieve_from_root_cause``.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, TextIO, Tuple

from . import enrich as enrich_mod

# Categories where code search is usually low-signal unless we have UI anchors.
_LOW_SIGNAL_CATEGORIES = frozenset(
    {
        "model_repetition_or_wrong_coordinates",
        "unclear_or_other",
    }
)

# Optional extra needles by category (conservative; avoid huge scans).
_CATEGORY_EXTRA_NEEDLES: Dict[str, Tuple[str, ...]] = {
    "target_not_clickable_or_disabled": (
        "android:dependency",
        "app:dependency",
        "setDependency",
        "setEnabled",
        ".isEnabled",
        "findPreference",
    ),
    "need_prerequisite_setting": (
        "android:dependency",
        "app:dependency",
        "setDependency",
        "setEnabled",
        ".isEnabled",
        "findPreference",
    ),
    "blocked_by_dialog_or_permission": (
        "DialogFragment",
        "onRequestPermissionsResult",
    ),
}

_RE_QUOTED = re.compile(
    r"""(?:'([^']{2,120})'|"([^"]{2,120})"|「([^」]{2,120})」)"""
)

# Needles derived from grep hit lines for follow-up rounds.
_RE_STRING_NAME = re.compile(r'<string\s+name="([^"]+)"', re.I)
_RE_PREF_KEY = re.compile(r'(?:android|app):key="([^"]+)"')
_RE_PREF_DEP = re.compile(r'(?:android|app):dependency="([^"]+)"')
_RE_R_STRING = re.compile(r"\bR\.string\.(\w+)\b")
_RE_AT_STRING = re.compile(r"@string/(\w+)")


def _strip_noise(s: str) -> str:
    s = (s or "").strip()
    return s


def extract_quoted_phrases(text: str) -> List[str]:
    if not text:
        return []
    found: List[str] = []
    for m in _RE_QUOTED.finditer(text):
        for g in m.groups():
            if g:
                t = _strip_noise(g)
                if len(t) >= 2:
                    found.append(t)
    return found


def _activity_simple_name(activity: str) -> Optional[str]:
    if not activity or activity in ("UnknownActivity", "未知"):
        return None
    a = activity.strip()
    if "/" in a:
        a = a.split("/")[-1]
    if "." in a:
        a = a.split(".")[-1]
    return a if len(a) >= 4 else None


def _repo_rel(path: Path, repo_root: Path) -> str:
    try:
        return str(path.resolve().relative_to(repo_root.resolve()))
    except ValueError:
        return str(path)


def _followup_needles_from_hits(
    hits: Sequence[Tuple[Path, int, str]],
    *,
    skip: Set[str],
    max_new: int,
) -> List[str]:
    """Extract resource keys / IDs from hit lines for another grep round."""
    found: List[str] = []
    local_skip: Set[str] = set(skip)

    def _add(needle: str) -> bool:
        n = (needle or "").strip()
        if len(n) < 3 or len(n) > 96:
            return False
        if n in local_skip:
            return False
        local_skip.add(n)
        found.append(n)
        return len(found) >= max_new

    for _path, _ln, line in hits:
        if len(found) >= max_new:
            break
        text = line or ""
        # A visible label hit in values*/strings.xml should first chase actual
        # references, not the bare resource name, otherwise locale files swamp
        # the hit budget.
        for m in _RE_STRING_NAME.finditer(text):
            name = m.group(1).strip()
            if _add(f"@string/{name}"):
                return found
            if _add(f"R.string.{name}"):
                return found

        for rx in (_RE_PREF_KEY, _RE_PREF_DEP, _RE_R_STRING, _RE_AT_STRING):
            for m in rx.finditer(text):
                n = m.group(1).strip()
                if _add(n):
                    return found
    return found


def build_search_seeds(
    diagnosis: Dict[str, Any],
    *,
    activity: Optional[str] = None,
    extra_anchors: Optional[Sequence[str]] = None,
) -> Tuple[List[Tuple[str, str]], str]:
    """
    Returns (seeds as (needle, provenance)), and a short note.
    Order: activity → evidence → primary_cause → trail → extras → category hooks.

    `suggested_mitigation` is intentionally ignored: it is model-generated advice and
    often contains ungrounded proper nouns; grep seeds must come from evidence/cause/trail
    or explicit `activity` / extra_anchors only.
    """
    category = (diagnosis.get("category") or "").strip()
    confidence = (diagnosis.get("confidence") or "").strip().lower()

    ordered: List[Tuple[str, str]] = []

    act = _activity_simple_name(activity or (diagnosis.get("activity") or ""))
    if act:
        ordered.append((act, "activity"))

    def _add_from_field(field_name: str, label: str) -> None:
        raw = diagnosis.get(field_name)
        if not raw:
            return
        text = str(raw)
        for ph in extract_quoted_phrases(text):
            if len(ph) < 2:
                continue
            ordered.append((ph, f"{label}:{field_name}"))

    # Evidence / cause / trail only — do not parse suggested_mitigation for seeds.
    _add_from_field("evidence_from_screenshot", "evidence")
    _add_from_field("primary_cause", "cause")
    _add_from_field("error_inference_consolidation", "trail")

    if extra_anchors:
        for a in extra_anchors:
            a = str(a).strip()
            if len(a) >= 2:
                ordered.append((a, "extra_anchor"))

    for n in _CATEGORY_EXTRA_NEEDLES.get(category, ()):
        ordered.append((n, f"category:{category}"))

    # Dedupe by needle preserving first occurrence (priority order).
    seen_n: Set[str] = set()
    seeds: List[Tuple[str, str]] = []
    for needle, prov in ordered:
        if needle in seen_n:
            continue
        seen_n.add(needle)
        seeds.append((needle, prov))

    note = (
        f"category={category!r} confidence={confidence!r} "
        f"seed_count={len(seeds)}"
    )
    return seeds, note


def build_search_seeds_from_root_cause(
    root_cause: str,
    *,
    activity: Optional[str] = None,
    category: Optional[str] = None,
    extra_anchors: Optional[Sequence[str]] = None,
) -> Tuple[List[Tuple[str, str]], str]:
    """
    Grep seeds derived only from root-cause text (quoted phrases) + activity + category hooks.
    Used when root cause is the sole semantic input — not evidence / mitigation JSON fields.
    """
    cat = (category or "").strip()
    ordered: List[Tuple[str, str]] = []

    act = _activity_simple_name(activity or "")
    if act:
        ordered.append((act, "activity"))

    for ph in extract_quoted_phrases(root_cause or ""):
        if len(ph) >= 2:
            ordered.append((ph, "root_cause:quoted"))

    if extra_anchors:
        for a in extra_anchors:
            a = str(a).strip()
            if len(a) >= 2:
                ordered.append((a, "extra_anchor"))

    for n in _CATEGORY_EXTRA_NEEDLES.get(cat, ()):
        ordered.append((n, f"category:{cat}"))

    seen_n: Set[str] = set()
    seeds: List[Tuple[str, str]] = []
    for needle, prov in ordered:
        if needle in seen_n:
            continue
        seen_n.add(needle)
        seeds.append((needle, prov))

    note = f"root_cause_inputs category={cat!r} seed_count={len(seeds)}"
    return seeds, note


def should_retrieve_code(
    diagnosis: Dict[str, Any],
    *,
    seeds_after_extract: Sequence[Tuple[str, str]],
    min_confidence: Optional[str] = None,
) -> Tuple[bool, str]:
    """
    Gate: skip expensive / noisy retrieval when we'd only grep blindly.
    min_confidence: if set to 'medium'|'high', gate out 'low'.
    """
    category = (diagnosis.get("category") or "").strip()
    conf = (diagnosis.get("confidence") or "low").strip().lower()

    if min_confidence == "medium" and conf == "low":
        return False, "confidence_below_medium"
    if min_confidence == "high" and conf not in ("high",):
        return False, "confidence_below_high"

    if category in _LOW_SIGNAL_CATEGORIES and len(seeds_after_extract) <= 1:
        return (
            False,
            f"low_signal_category_requires_more_anchors got_seeds={len(seeds_after_extract)}",
        )

    if not seeds_after_extract:
        return False, "no_search_seeds"

    return True, "ok"


_CATEGORY_LABEL_ZH: Dict[str, str] = {
    "target_not_clickable_or_disabled": "目标不可点或已禁用",
    "wrong_screen_or_need_navigation": "当前页面不符或需先导航",
    "blocked_by_dialog_or_permission": "弹窗、权限或遮挡阻塞",
    "need_prerequisite_setting": "需先打开前置开关/权限或上级选项",
    "list_need_scroll": "列表需滚动，目标可能在屏外",
    "model_repetition_or_wrong_coordinates": "重复点击或坐标/层级不准",
    "unclear_or_other": "信息不足或其它",
}

_CONF_LABEL_ZH = {"high": "高", "medium": "中", "low": "低"}


def mitigation_as_numbered_lines(mitigation: str) -> List[str]:
    """Turn 1～2 句中文建议 into short numbered lines (prefer ；, then 。)."""
    m = (mitigation or "").strip()
    if not m:
        return []
    for sep in ("；", ";"):
        if sep in m:
            parts = [p.strip() for p in m.split(sep) if p.strip()]
            if len(parts) > 1:
                return parts
    if "。" in m:
        parts = [p.strip() for p in m.split("。") if p.strip()]
        if len(parts) > 1:
            return parts
    return [m]


def format_resolution_plan(diagnosis: Dict[str, Any]) -> str:
    """
    Action-oriented Chinese summary from fuse diagnosis (VLM).

    This is operational / test-strategy guidance plus root-cause text — not an
    auto-generated source patch. Code search below is only for optional dev locate.
    """

    def _g(key: str) -> str:
        v = diagnosis.get(key)
        if v is None:
            return ""
        return str(v).strip()

    lines: List[str] = [
        "════════ 建议的处理方案（来自熔断诊断 JSON）════════",
        "",
        "说明：这是面向「为何卡住、接下来怎么试」的结论与操作建议；",
        "不是自动生成的「改哪几行 Java/Kotlin」补丁。若要改应用源码，需结合下方代码检索自行判断。",
        "",
    ]

    fuse_rule = _g("fuse_rule")
    category = _g("category")
    conf_raw = _g("confidence").lower()
    cat_zh = _CATEGORY_LABEL_ZH.get(category, category or "（未分类）")
    conf_zh = _CONF_LABEL_ZH.get(conf_raw, _g("confidence") or "—")

    meta_bits: List[str] = []
    if fuse_rule:
        meta_bits.append(f"触发规则：{fuse_rule}")
    if category:
        meta_bits.append(f"类别：{cat_zh}（{category}）")
    else:
        meta_bits.append(f"类别：{cat_zh}")
    meta_bits.append(f"置信度：{conf_zh}")
    lines.append("【摘要】" + "；".join(meta_bits))
    lines.append("")

    primary = _g("primary_cause")
    if primary:
        lines.append("【根因说明】")
        lines.append(primary)
        lines.append("")

    mitigation = _g("suggested_mitigation")
    if mitigation:
        lines.append("【建议你这样做】")
        steps = mitigation_as_numbered_lines(mitigation)
        for i, step in enumerate(steps, 1):
            lines.append(f"  {i}. {step}")
        lines.append("")

    evidence = _g("evidence_from_screenshot")
    if evidence:
        cap = 1200
        lines.append("【截图侧证据】")
        lines.append(evidence if len(evidence) <= cap else evidence[:cap] + "…")
        lines.append("")

    trail = _g("error_inference_consolidation")
    if trail:
        cap = 1200
        lines.append("【执行轨迹中的风险汇总】")
        lines.append(trail if len(trail) <= cap else trail[:cap] + "…")
        lines.append("")

    if not primary and not mitigation and not evidence and not trail:
        lines.append("（诊断里缺少可展示的根因/建议字段，请检查原始 JSON。）")
        lines.append("")

    lines.append("──────── 以下为可选：仓库内字符串检索（辅助定位源码）────────")
    return "\n".join(lines)


@dataclass
class FuseRepoRetrievalResult:
    repo_root: Path
    gated: bool
    gate_reason: str
    seeds_used: List[Tuple[str, str]]
    grep_hits: List[Tuple[Path, int, str]] = field(default_factory=list)
    read_blocks: List[str] = field(default_factory=list)
    sections: List[str] = field(default_factory=list)
    diagnosis: Optional[Dict[str, Any]] = None

    def as_report(self) -> str:
        parts: List[str] = []
        if self.diagnosis:
            parts.append(format_resolution_plan(self.diagnosis))
            parts.append("")
        parts.extend(
            [
                "════════ 仓库内检索（字符串匹配，供开发定位）════════",
                f"- 模块根目录：`{self.repo_root}`",
                f"- 是否跳过检索：{self.gated}（原因：{self.gate_reason}）",
                f"- 搜索关键词数：{len(self.seeds_used)}",
            ]
        )
        for n, prov in self.seeds_used[:24]:
            parts.append(f"  - `{n[:90]}` ← {prov}")
        if len(self.seeds_used) > 24:
            parts.append(f"  - … (+{len(self.seeds_used) - 24} more)")
        parts.append("")
        parts.extend(self.sections)
        parts.append("")
        parts.extend(self.read_blocks)
        return "\n".join(parts)


def _run_greps_read_pipeline(
    repo_root: Path,
    seeds: List[Tuple[str, str]],
    *,
    gate_reason: str,
    diagnosis: Dict[str, Any],
    max_hits_per_seed: int,
    max_total_hits: int,
    max_read_windows: int,
    read_context: int,
) -> FuseRepoRetrievalResult:
    repo_root = repo_root.expanduser().resolve()
    all_hits: List[Tuple[Path, int, str]] = []
    sections: List[str] = []

    for needle, prov in seeds:
        if len(all_hits) >= max_total_hits:
            break
        mh = min(max_hits_per_seed, max_total_hits - len(all_hits))
        hits = enrich_mod.grep_symbol(repo_root, needle, max_hits=mh)
        if not hits:
            sections.append(
                f"### 检索 `{needle[:80]!r}` ← {prov}\n（src/ 下无命中）"
            )
            continue
        sections.append(
            f"### 检索 `{needle[:80]!r}` ← {prov}\n（{len(hits)} 处命中）\n"
            + "".join(
                f"- `{_repo_rel(h[0], repo_root)}:{h[1]}` {h[2][:240]}\n" for h in hits
            )
        )
        all_hits.extend(hits)

    seen: Set[Tuple[str, int]] = set()
    deduped: List[Tuple[Path, int, str]] = []
    for h in all_hits:
        key = (str(h[0]), h[1])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(h)

    deduped.sort(
        key=lambda h: (0 if h[0].suffix in (".java", ".kt") else 1, str(h[0]))
    )

    blocks = enrich_mod.read_windows_for_hits(
        deduped,
        context=read_context,
        max_windows=max_read_windows,
        block_title_prefix="### 命中片段 —",
    )

    return FuseRepoRetrievalResult(
        repo_root=repo_root,
        gated=False,
        gate_reason=gate_reason,
        seeds_used=seeds,
        grep_hits=deduped[:max_total_hits],
        read_blocks=blocks,
        sections=sections,
        diagnosis=diagnosis,
    )


def _run_multi_round_grep_pipeline(
    repo_root: Path,
    initial_seeds: List[Tuple[str, str]],
    *,
    gate_reason: str,
    diagnosis: Dict[str, Any],
    max_rounds: int,
    max_expand_needles_per_round: int,
    max_hits_per_seed: int,
    max_total_hits: int,
    max_read_windows: int,
    read_context: int,
) -> FuseRepoRetrievalResult:
    """
    Round 1: needles from root cause. Later rounds: symbols extracted from hit lines
    (string resource names, preference keys, R.string.*, @string/*).
    """
    repo_root = repo_root.expanduser().resolve()
    mr = max(1, min(max_rounds, 8))
    all_hits: List[Tuple[Path, int, str]] = []
    sections: List[str] = []
    greped: Set[str] = set()
    seeds_chronicle: List[Tuple[str, str]] = []

    batch: List[Tuple[str, str]] = list(initial_seeds)

    for rnd in range(mr):
        if len(all_hits) >= max_total_hits:
            break
        sections.append(f"### —— 检索轮次 {rnd + 1}/{mr} ——\n")

        for needle, prov in batch:
            if needle in greped:
                continue
            if len(all_hits) >= max_total_hits:
                break
            greped.add(needle)
            seeds_chronicle.append((needle, prov))
            mh = min(max_hits_per_seed, max_total_hits - len(all_hits))
            hits = enrich_mod.grep_symbol(repo_root, needle, max_hits=mh)
            if not hits:
                sections.append(
                    f"### 检索 `{needle[:80]!r}` ← {prov}\n（src/ 下无命中）\n"
                )
            else:
                sections.append(
                    f"### 检索 `{needle[:80]!r}` ← {prov}\n（{len(hits)} 处命中）\n"
                    + "".join(
                        f"- `{_repo_rel(h[0], repo_root)}:{h[1]}` {h[2][:240]}\n"
                        for h in hits
                    )
                )
                all_hits.extend(hits)

        if rnd >= mr - 1:
            break
        derived = _followup_needles_from_hits(
            all_hits,
            skip=greped,
            max_new=max_expand_needles_per_round,
        )
        if not derived:
            break
        batch = [(n, f"followup:round{rnd + 2}") for n in derived]

    seen: Set[Tuple[str, int]] = set()
    deduped: List[Tuple[Path, int, str]] = []
    for h in all_hits:
        key = (str(h[0]), h[1])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(h)

    deduped.sort(
        key=lambda h: (0 if h[0].suffix in (".java", ".kt") else 1, str(h[0]))
    )

    blocks = enrich_mod.read_windows_for_hits(
        deduped,
        context=read_context,
        max_windows=max_read_windows,
        block_title_prefix="### 命中片段 —",
    )

    return FuseRepoRetrievalResult(
        repo_root=repo_root,
        gated=False,
        gate_reason=gate_reason,
        seeds_used=seeds_chronicle,
        grep_hits=deduped[:max_total_hits],
        read_blocks=blocks,
        sections=sections,
        diagnosis=diagnosis,
    )


def format_retrieval_for_solution_llm(
    res: FuseRepoRetrievalResult,
    *,
    max_chars: int = 20000,
) -> str:
    """Compact markdown-ish block for LLM consumption."""
    if res.gated:
        return f"（检索未执行或已跳过：{res.gate_reason}）"
    parts: List[str] = list(res.sections)
    parts.append("")
    parts.extend(res.read_blocks)
    text = "\n".join(parts).strip()
    if len(text) > max_chars:
        return text[:max_chars] + "\n…（摘录已截断）"
    return text


FUSE_SOLUTION_SYSTEM_ZH = (
    "你写「手机用户操作指南」，读者是完全不懂代码的人。"
    "输出里只能是用户本人在设备上要依次执行的动作：点哪里、滑哪里、进哪个菜单、打开或允许哪个开关/权限、是否要重启应用或先返回再试。"
    "用词与根因里出现的界面文案保持一致（如某设置项名称）。\n"
    "严禁：搜索代码、grep、改 XML/Java、查看 preferences、给开发者排查步骤、写「若无效则…」超过两条分支。"
    "若摘录能看出必须先开启某总开关/权限才能让灰选项变亮，步骤里要写出用户怎样去打开它。"
    "简体中文，3～8 条编号短句，每句一件事；不要 JSON，不要 Markdown 大标题。"
)


def synthesize_fuse_fix_plan(
    root_cause: str,
    retrieval_excerpt: str,
    *,
    llm_call: Callable[[str, str], str],
) -> str:
    """
    `llm_call(user_prompt, system_prompt) -> str` — produced text is the solution, not from JSON.
    """
    user = (
        "【根因】\n"
        f"{root_cause.strip() or '（空）'}\n\n"
        "【工程检索摘录】（仅供推断设置项真实含义，不要向用户提这些文件名）\n"
        f"{retrieval_excerpt.strip() or '（无）'}\n\n"
        "请只写「用户操作步骤」：从打开应用/系统设置开始，到问题应能消除为止。"
        "每一步用「打开…」「点击…」「开启…」「返回…」这种句式；不要写开发者要做的事。"
    )
    return llm_call(user, FUSE_SOLUTION_SYSTEM_ZH).strip()


def print_fuse_result(
    root_cause: str,
    res: Optional[FuseRepoRetrievalResult] = None,
    *,
    solution: Optional[str] = None,
    max_hit_lines: int = 30,
    file: TextIO = sys.stdout,
) -> None:
    """CLI output: root cause (input) + grep summary + LLM-produced solution (not from JSON)."""

    print("根因:", file=file)
    print((root_cause or "").strip() or "（未给出）", file=file)

    if res is not None:
        print(file=file)
        print("代码检索:", file=file)
        if res.gated:
            print(f"  未执行检索：{res.gate_reason}", file=file)
        else:
            print(f"  模块：{res.repo_root}", file=file)
            if not res.grep_hits:
                print("  （无命中）", file=file)
            else:
                shown = min(max_hit_lines, len(res.grep_hits))
                print(f"  共 {len(res.grep_hits)} 处命中，列出前 {shown} 行：", file=file)
                for path, line_no, text in res.grep_hits[:max_hit_lines]:
                    rel = _repo_rel(path, res.repo_root)
                    snippet = (text or "").replace("\t", " ")[:100]
                    print(f"    {rel}:{line_no}  {snippet}", file=file)

    if solution is not None:
        print(file=file)
        print("解决方案:", file=file)
        print(solution, file=file)


def retrieve_from_fuse_diagnosis(
    repo_root: Path,
    diagnosis: Dict[str, Any],
    *,
    activity: Optional[str] = None,
    extra_anchors: Optional[Sequence[str]] = None,
    max_hits_per_seed: int = 12,
    max_total_hits: int = 64,
    max_read_windows: int = 8,
    read_context: int = 22,
    max_grep_rounds: int = 3,
    max_expand_needles_per_round: int = 12,
    min_confidence: Optional[str] = None,
    force: bool = False,
) -> FuseRepoRetrievalResult:
    """
    Run gated grep + read windows for a fuse-style diagnosis dict.

    `force=True` skips should_retrieve_code gate (still requires at least one seed).
    """
    repo_root = repo_root.expanduser().resolve()
    seeds, seed_note = build_search_seeds(
        diagnosis, activity=activity, extra_anchors=extra_anchors
    )

    ok, reason = (True, "forced") if force else should_retrieve_code(
        diagnosis, seeds_after_extract=seeds, min_confidence=min_confidence
    )
    if not seeds:
        return FuseRepoRetrievalResult(
            repo_root=repo_root,
            gated=True,
            gate_reason="no_search_seeds",
            seeds_used=seeds,
            sections=[
                f"### 已跳过检索\n原因：无可用搜索词或 activity 锚点\n（{seed_note}）",
            ],
            diagnosis=diagnosis,
        )

    if not ok:
        return FuseRepoRetrievalResult(
            repo_root=repo_root,
            gated=True,
            gate_reason=reason,
            seeds_used=seeds,
            sections=[
                f"### 已跳过检索\n原因：`{reason}`\n（{seed_note}）",
            ],
            diagnosis=diagnosis,
        )

    return _run_multi_round_grep_pipeline(
        repo_root,
        seeds,
        gate_reason=reason,
        diagnosis=diagnosis,
        max_rounds=max_grep_rounds,
        max_expand_needles_per_round=max_expand_needles_per_round,
        max_hits_per_seed=max_hits_per_seed,
        max_total_hits=max_total_hits,
        max_read_windows=max_read_windows,
        read_context=read_context,
    )


def retrieve_from_root_cause(
    repo_root: Path,
    root_cause: str,
    *,
    activity: Optional[str] = None,
    category: Optional[str] = None,
    extra_anchors: Optional[Sequence[str]] = None,
    max_hits_per_seed: int = 12,
    max_total_hits: int = 64,
    max_read_windows: int = 8,
    read_context: int = 22,
    max_grep_rounds: int = 3,
    max_expand_needles_per_round: int = 12,
    min_confidence: Optional[str] = None,
    force: bool = False,
) -> FuseRepoRetrievalResult:
    """
    Root-cause-first retrieval: seeds only from ``root_cause`` quoted phrases (+ hooks).
    Gate uses a synthetic diagnosis (medium confidence) plus optional ``category``.
    """
    repo_root = repo_root.expanduser().resolve()
    seeds, seed_note = build_search_seeds_from_root_cause(
        root_cause,
        activity=activity,
        category=category,
        extra_anchors=extra_anchors,
    )
    diagnosis_attach = {
        "category": (category or "").strip(),
        "confidence": "medium",
        "primary_cause": root_cause,
    }
    ok, reason = (True, "forced") if force else should_retrieve_code(
        diagnosis_attach,
        seeds_after_extract=seeds,
        min_confidence=min_confidence,
    )
    if not seeds:
        return FuseRepoRetrievalResult(
            repo_root=repo_root,
            gated=True,
            gate_reason="no_search_seeds",
            seeds_used=seeds,
            sections=[
                f"### 已跳过检索\n原因：根因文本中无引号短语等可用检索词\n（{seed_note}）",
            ],
            diagnosis=diagnosis_attach,
        )

    if not ok:
        return FuseRepoRetrievalResult(
            repo_root=repo_root,
            gated=True,
            gate_reason=reason,
            seeds_used=seeds,
            sections=[
                f"### 已跳过检索\n原因：`{reason}`\n（{seed_note}）",
            ],
            diagnosis=diagnosis_attach,
        )

    return _run_multi_round_grep_pipeline(
        repo_root,
        seeds,
        gate_reason=reason,
        diagnosis=diagnosis_attach,
        max_rounds=max_grep_rounds,
        max_expand_needles_per_round=max_expand_needles_per_round,
        max_hits_per_seed=max_hits_per_seed,
        max_total_hits=max_total_hits,
        max_read_windows=max_read_windows,
        read_context=read_context,
    )


def load_diagnosis_json(path: Path) -> Dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    # Allow a JSON object optionally wrapped or with trailing log noise — take outermost `{...}`
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        return json.loads(raw[start : end + 1])
    raise ValueError(f"cannot parse diagnosis JSON from {path}")
