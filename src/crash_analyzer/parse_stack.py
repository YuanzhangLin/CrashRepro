from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# Stack frame after optional logcat prefix has been stripped:
# "at com.foo.Bar.baz(File.java:123)", "at com.foo.Bar.baz (Foo.kt:4)",
# "at com.foo.Bar.baz(Native Method)", or "at com.foo.Bar.baz(Unknown Source)".
_FRAME_RE = re.compile(
    r"^\s*at\s+(?P<qual>[^\s(]+)\s*\("
    r"(?:(?P<file>[^:()]+):(?P<line>\d+)|(?P<special>Native Method|Unknown Source))"
    r"\)\s*$"
)

_CAUSED_RE = re.compile(
    r"^\s*Caused by:\s*(?P<exc>[^:]+)(?::\s*(?P<msg>.*))?\s*$"
)

_EXCEPTION_RE = re.compile(
    r"^\s*(?P<exc>[\w$.]+(?:Exception|Error))\s*:\s*(?P<msg>.*)\s*$"
)

_EXCEPTION_PREFIX_RE = re.compile(
    r"^\s*Exception\s+(?P<exc>[\w$.]+(?:Exception|Error))\s*:?\s*(?P<msg>.*)\s*$"
)

_PROCESS_RE = re.compile(r"^\s*Process:\s*(?P<proc>[^\s,]+)")

# ACRA line 1: "ACRA caught a NoSuchMethodError for it.feio.android.omninotes"
_ACRA_PKG_RE = re.compile(
    r"^\s*ACRA caught .+?\s+for\s+(?P<proc>\S+)\s*$"
)

_LOGCAT_PREFIX_RE = re.compile(
    r"^\s*(?:\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+\d+\s+)?"
    r"[VDIWEAF]\s+(?P<tag>[^:]+?)\s*:\s*(?P<body>.*)$"
)
_BARE_TAG_PREFIX_RE = re.compile(r"^\s*(?P<tag>[A-Za-z][\w .-]{0,40})\s*:\s*(?P<body>.*)$")
_STACK_LIKE_RE = re.compile(
    r"\b(?:at\s+[\w$.]+|Caused by:|[\w$.]+(?:Exception|Error)\s*:|Exception\s+[\w$.]+)",
    re.IGNORECASE,
)


@dataclass
class StackFrame:
    qualifier: str  # e.g. com.ichi2.libanki.Note._fieldOrd
    file: str  # Note.java, Native Method, Unknown Source
    line: Optional[int]
    class_name: str = ""
    method_name: str = ""

    def __post_init__(self) -> None:
        self.class_name, self.method_name = split_qualifier(self.qualifier)


def split_qualifier(qualifier: str) -> Tuple[str, str]:
    """Split 'com.foo.Bar.baz' -> ('com.foo.Bar', 'baz'). Handles Bar$Inner.onRun."""
    idx = qualifier.rfind(".")
    if idx == -1:
        return qualifier, ""
    return qualifier[:idx], qualifier[idx + 1 :]


@dataclass
class ParsedCrash:
    process: Optional[str]
    exception_chain: List[Tuple[str, str]]  # (type, message)
    frames: List[StackFrame]
    raw_text: str
    first_block: str  # primary stack block for analysis
    diagnostics: Dict[str, Any] = field(default_factory=dict)


def _normalize_stack_line(line: str) -> str:
    """Strip common logcat severity/tag prefixes while preserving issue-style plain stacks."""
    m = _LOGCAT_PREFIX_RE.match(line)
    if m:
        return m.group("body").strip()
    bm = _BARE_TAG_PREFIX_RE.match(line)
    if bm:
        body = bm.group("body").strip()
        if (
            body.startswith("at ")
            or body.startswith("Caused by:")
            or body.startswith("Process:")
            or body.startswith("ACRA caught ")
            or _EXCEPTION_RE.match(body)
            or _EXCEPTION_PREFIX_RE.match(body)
        ):
            return body
    return line.strip()


def _append_exception(
    exc_chain: List[Tuple[str, str]],
    exc: str,
    msg: str,
) -> None:
    exc = exc.strip()
    msg = msg.strip()
    if exc and not any(e[0] == exc and e[1] == msg for e in exc_chain[-3:]):
        exc_chain.append((exc, msg))


def _extract_first_stack_block(text: str) -> str:
    """Prefer content before an Android-style version separator (e.g. '--- 4.4 ---'). Avoid treating
    study banners like '--- The medium-difficult one ---' as separators (would yield an empty head)."""
    parts = re.split(
        r"^---\s+[0-9]+\.[0-9]+\s+---\s*$",
        text,
        maxsplit=1,
        flags=re.MULTILINE,
    )
    if len(parts) > 1:
        return parts[0].strip()
    parts2 = re.split(r"^---.*---\s*$", text, maxsplit=1, flags=re.MULTILINE)
    head = parts2[0].strip()
    if head:
        return head
    return text.strip()


def _strip_acra_tail(block: str) -> str:
    """ACRA often appends 'Sending report' / upload failures after the real stack; drop that tail."""
    parts = re.split(
        r"^\s*I\s+ACRA\s+:\s*Sending\s+report\b",
        block,
        maxsplit=1,
        flags=re.MULTILINE | re.IGNORECASE,
    )
    return parts[0].strip()


def parse_android_crash(text: str) -> ParsedCrash:
    """Parse Android/Java crash text from logcat, ACRA, and issue-style stack traces."""
    block = _extract_first_stack_block(text)
    block = _strip_acra_tail(block)
    lines = block.splitlines()

    process: Optional[str] = None
    exc_chain: List[Tuple[str, str]] = []
    frames: List[StackFrame] = []
    recognized_exception_lines = 0
    recognized_frame_lines = 0
    unrecognized_stack_like_lines: List[str] = []

    for line in lines:
        normalized = _normalize_stack_line(line)

        pm = _PROCESS_RE.match(normalized)
        if pm and not process:
            process = pm.group("proc")
            continue

        am = _ACRA_PKG_RE.match(normalized)
        if am:
            process = am.group("proc")
            continue

        cm = _CAUSED_RE.match(normalized)
        if cm:
            _append_exception(
                exc_chain,
                cm.group("exc"),
                cm.group("msg") or "",
            )
            recognized_exception_lines += 1
            continue

        ep = _EXCEPTION_PREFIX_RE.match(normalized)
        if ep:
            _append_exception(
                exc_chain,
                ep.group("exc"),
                ep.group("msg") or "",
            )
            recognized_exception_lines += 1
            continue

        em = _EXCEPTION_RE.match(normalized)
        if em and "FATAL EXCEPTION" not in normalized and "Caused by" not in normalized:
            _append_exception(
                exc_chain,
                em.group("exc"),
                em.group("msg") or "",
            )
            recognized_exception_lines += 1
            continue

        fm = _FRAME_RE.match(normalized)
        if fm:
            qual = fm.group("qual")
            file = fm.group("file") or fm.group("special") or ""
            line_no = int(fm.group("line")) if fm.group("line") else None
            frames.append(StackFrame(qualifier=qual, file=file, line=line_no))
            recognized_frame_lines += 1
            continue

        if _STACK_LIKE_RE.search(normalized):
            unrecognized_stack_like_lines.append(line.strip())

    diagnostics: Dict[str, Any] = {
        "recognized_exception_lines": recognized_exception_lines,
        "recognized_frame_lines": recognized_frame_lines,
        "unrecognized_stack_like_lines": unrecognized_stack_like_lines[:20],
        "unrecognized_stack_like_count": len(unrecognized_stack_like_lines),
    }
    if not frames and unrecognized_stack_like_lines:
        diagnostics["warnings"] = [
            "No stack frames parsed, but stack-like lines were present.",
        ]

    return ParsedCrash(
        process=process,
        exception_chain=exc_chain,
        frames=frames,
        raw_text=text.strip(),
        first_block=block,
        diagnostics=diagnostics,
    )


def filter_frames(
    frames: List[StackFrame],
    *,
    skip_prefixes: Tuple[str, ...] = (
        "java.",
        "javax.",
        "kotlin.",
        "dalvik.",
        "android.",  # framework
        "androidx.",  # AndroidX libraries
        "com.android.internal",
        "sun.reflect",
        "jdk.internal",
    ),
    max_frames: int = 12,
) -> List[StackFrame]:
    """Keep top app frames, skipping common JDK/Android noise."""
    out: List[StackFrame] = []
    for fr in frames:
        if fr.line is None:
            continue
        if any(fr.class_name.startswith(p) for p in skip_prefixes):
            continue
        out.append(fr)
        if len(out) >= max_frames:
            break
    line_frames = [fr for fr in frames if fr.line is not None]
    return out if out else line_frames[:max_frames]
