"""Prompts for GUI-repro judge + refinement analyst (repro orchestration loop)."""


JUDGE_SYSTEM_PROMPT = """You are an expert evaluator of Android crash-analysis write-ups written for practitioners.

Your **single** question: Could a **typical user reproduce** this defect **mostly through normal app interaction** (taps, menus, settings, dialogs, import/export flows) — without writing code or using adb?

**Use a pragmatic bar, not documentation QA:**
- Steps may describe screens **by intent or everyday names** (e.g. 导出 / 设置 / 与调度相关的选项). Do **not** fault the write-up for lacking exact verbatim widget text or a perfect menu hierarchy **unless** the steps say nothing about **where** the user acts, contradict each other, or are pure guesswork.
- If the narrative gives a **coherent user-visible path** that fits the evidence at a high level, answer **yes**.
- **partial** — a plausible path exists but **one important screen or precondition** is still unclear.
- **no** — the story is **not** GUI-followable: developer-only steps, incoherent instructions, or clearly speculation with no UI anchor.

Do **not** invent facts absent from evidence. Do not require stack traces or file paths inside `user_repro_steps`.

Respond with **one JSON object** only (no markdown fences)."""


JUDGE_OUTPUT_SCHEMA_JSON = """
{
  "reproducible_from_gui": "yes|no|partial",
  "issues": [
    {
      "step_ref": "user_repro_steps:1 | preconditions:0 | summary | …",
      "problem": "仅在步骤含糊、与用户交互无关、或与证据严重冲突时填写；不要为了「措辞不够手册化」列举问题",
      "suggestion_for_evidence": "若需改进：下一轮可补充的最小一类证据（泛化表述）；判为 yes 时可为空简述"
    }
  ],
  "missing_for_repro": [
    "仍欠缺的关键用户侧条件（短句）；若无则填空数组"
  ],
  "notes_for_analyst": "partial/no：下一轮最该补的一点；yes：可通过理由或可留短评"
}
"""


def build_judge_user_prompt(
    *,
    parsed_summary: str,
    analysis_json_block: str,
    snippet_digest: str = "",
) -> str:
    snippet_part = snippet_digest.strip() or "(同上轮分析使用的源码片段摘录；若省略则仅依据 Parsed stack below.)"
    return f"""## Parsed stack (deterministic evidence)
{parsed_summary}

## Snippet digest (truncated excerpt of what the analyst saw; may be abbreviated)
{snippet_part}

## Current analysis JSON (from the analyst; full object as text)
{analysis_json_block}

## Your task
1. **Main rule**: Answer **yes** if `user_repro_steps` (+ `preconditions` when relevant) outline a sequence a user can realistically perform **inside the app** to hit the faulty path, **even if** labels are approximate or functional (e.g. “勾选与调度信息相关的导出选项”).
2. **partial** — only when a **meaningful gap** remains (wrong screen unidentified, precondition missing).
3. **no** — only when **GUI replay is not described** or is **incoherent**.

Only list `issues` for **blocking** ambiguity, not stylistic imperfections. Prefer empty `issues` when **yes**.

Return JSON exactly matching schema keys:
{JUDGE_OUTPUT_SCHEMA_JSON}
"""


REFINEMENT_ANALYST_SYSTEM_APPEND = """

[Refinement round — a Judge just rejected GUI reproducibility]
- Address **every** item in the Judge JSON `issues` (and `missing_for_repro` / `notes_for_analyst`): either update `user_repro_steps`, `preconditions`, and (if needed) `root_cause` to fix the gap, **or** explain in `uncertainties` that the requested menu/dialog wording is **not evidenced** in the supplied snippets / cross-repo context (do **not** invent exact control labels or navigation paths).
- If exact UI strings are unknown, write steps by **function** (e.g. 与「调度/调度信息」含义一致的导出选项、应用内管理笔记类型/字段的位置), not by copying the previous answer unchanged.
- Your new JSON must be **substantively revised** from “Your previous JSON” when the Judge asked for changes — do not paraphrase-only the same ambiguous steps.
"""


def build_refinement_user_prompt(
    *,
    parsed_summary: str,
    snippet_block: str,
    enriched: str,
    extra_hints: str,
    verdict_json_block: str,
    previous_analysis_block: str,
    iteration_label: str,
) -> str:
    en = enriched.strip()
    enriched_section = en if en else "(none)"

    base = (
        f"This is **refinement iteration** {iteration_label}.\n"
        "You previously wrote an analysis JSON. A **Judge** rejected GUI reproducibility or marked it ambiguous.\n"
        "Improve **only** what's needed: tighter `root_cause` / mechanisms against evidence when possible, clearer **preconditions**, and **user_repro_steps**\n"
        "that normal users could follow WITHOUT reading source code.\n\n"
        "Do **not** invent settings or screens unsupported by snippets + cross-repo context + stack.\n\n"
        "## Judge verdict (follow this)\n"
        f"{verdict_json_block}\n\n"
        "## Parsed stack\n"
        f"{parsed_summary}\n\n"
        "## Source snippets (possibly widened retrieval)\n"
        f"{snippet_block}\n\n"
        "## Cross-repo context\n"
        f"{enriched_section}\n\n"
        "## Optional hints + case metadata\n"
        f"{extra_hints.strip() or '(none)'}\n\n"
        "## Your previous JSON (repair / extend consistency)\n"
        f"{previous_analysis_block}\n\n"
        "## Mandatory response to the Judge\n"
        "- In **`uncertainties`**, add concise bullets naming which `issues[].step_ref` you fixed and which gaps remain due to missing UI wording in evidence.\n"
        "- Rewrite **`user_repro_steps`** whenever the Judge flagged vagueness; if exact labels are unknown, describe by **screen function / intent** (not the same wording as \"Your previous JSON\") and disclose the limitation in `uncertainties`.\n\n"
        "## Output\nRespond with a **single** JSON object with the SAME keys/schema as usual analyst output:\n"
        '{"summary","root_cause","stack_role","preconditions","user_repro_steps","confidence","uncertainties"}\n'
        "Texts in Chinese as before.\n"
    )
    return base


# Stand-alone system prompt for tool rounds (do not merge with analyst OUTPUT_JSON_SCHEMA).
DEEP_TOOL_AGENT_SYSTEM = """You are an expert Android engineer refining a crash report after a GUI-repro Judge rejected it.
Explore **only** the provided Android repository using JSON tool responses.

Return **one JSON object** each turn. Required keys:
- "thought": short reasoning in Chinese.
- "submit": boolean. If true, you must also set "revised_analysis" to the full analyst object (keys: summary, root_cause, stack_role, preconditions, user_repro_steps, confidence, uncertainties).
- "tool_calls": array (empty when submit=true). Each item:
  - {"tool":"read_file","path":"<relative to repo>","start_line":int,"end_line":int,"why":""} — 1-based inclusive lines, span at most 180 lines per request; suffix .java/.kt/.xml/.gradle/.kts/.md/.properties/.txt etc.
  - {"tool":"grep","needle":"<substring>","max_hits":15,"why":""} — scans source under src/ like the pipeline grep.

Do **not** invent paths: derive from stack snippets, prior grep/read output, or package names. If you cannot name an exact menu string, explain limits in revised_analysis.uncertainties."""

