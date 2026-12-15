"""LLM prompts for crash analysis (generic, not app-specific)."""

SYSTEM_PROMPT = """You are an expert Android engineer. You analyze Java/Kotlin stack traces together with
source code snippets. You must ground conclusions in the provided code and stack frames.
Do not invent file paths or line numbers that were not given.
If the crash involves string resources, localization, or build variants, say so explicitly.
If a section "Cross-repo context" lists multiple locales for the same string resource, relate that to any hard-coded names or keys in the stack snippets.
If a section titled "IMPORTANT — Deterministic i18n / field-key mismatch" appears, treat it as **authoritative** for explaining NullPointerException on map lookups: prefer "hard-coded key vs localized string resource value" over vague phrases like "map not initialized" or "model missing fields".
When emitting JSON string values (especially Chinese text), never wrap terms in ASCII double-quote characters `"` inside a value — that breaks strict JSON parsers. Use corner brackets 「」around labels, or use single quotes `'Front'`, or backtick-style wording without raw `"` inside strings.
Return valid JSON only (no markdown fences)."""

OUTPUT_JSON_SCHEMA = """
{
  "summary": "One short sentence in Chinese describing what went wrong.",
  "root_cause": "Technical explanation in Chinese: why the exception occurs, with reference to code behavior.",
  "stack_role": "Briefly explain which frames matter (app vs framework) and what the failing frame was doing.",
  "preconditions": ["List of conditions that must hold for this crash (e.g. scheduler version, export options, locale)."],
  "user_repro_steps": [
    "Numbered, user-visible GUI steps in Chinese to reproduce the issue, when inferable from code."
  ],
  "confidence": "low|medium|high",
  "uncertainties": ["What you could not verify without running the app or missing code."]
}
"""


def build_user_prompt(
    *,
    parsed_summary: str,
    snippets: str,
    enriched: str = "",
    extra_hints: str = "",
) -> str:
    enrich_section = ""
    if enriched and enriched.strip():
        enrich_section = f"""
## Cross-repo context (automatic retrieval: grep + res/values)
The following was gathered by searching the repo for symbols appearing in the snippets (e.g. R.string.* definitions, related identifiers). Use it for i18n / resource mismatches when relevant.
**Read any block marked IMPORTANT — Deterministic** last and align `root_cause` / `preconditions` with it when it applies.

{enriched}
"""
    return f"""Analyze the following Android crash.

## Parsed stack (deterministic)
{parsed_summary}

## Source snippets (stack-line windows from repo)
{snippets}
{enrich_section}
## Optional hints
{extra_hints or "(none)"}

## Output
Respond with a single JSON object matching this schema (exact keys):
{OUTPUT_JSON_SCHEMA}
"""
