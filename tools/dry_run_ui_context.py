#!/usr/bin/env python3
"""
对本地 uiautomator XML 解析，与 AndroidDevice.get_ui_context 等价（不连接 ADB）。

用法：
  cd /path/to/directed_plan2
  python3 tools/dry_run_ui_context.py ui_dump.xml
  python3 tools/dry_run_ui_context.py ui_dump.xml --mission   # 拼进主任务 system prompt 看全长
"""
from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]

def map_to_1000(px: int, py: int) -> tuple[int, int]:
    """与 executor/device/android.py::_map_to_1000 当前实现一致（恒等）。"""
    return px, py


def parse_ui_context(xml_text: str) -> str:
    xml_data = re.sub(r"[^\x09\x0A\x0D\x20-\x7E]+", "", xml_text)
    root = ET.fromstring(xml_data)

    root_node = root if root.tag == "node" else root.find(".//node")
    if root_node is None:
        return "[!] 無 node"
    root_bounds = root_node.get("bounds", "[0,0][1000,1000]")
    real_res = list(map(int, re.findall(r"\d+", root_bounds)))
    real_w, real_h = real_res[2], real_res[3]

    parent_map = {c: p for p in root.iter() for c in p}

    drawer_panels: list = []
    is_drawer_open = False

    for node in root.iter("node"):
        rid = node.get("resource-id", "").lower()
        cls = node.get("class", "").lower()
        b_str = node.get("bounds", "")
        b = list(map(int, re.findall(r"\d+", b_str)))
        if len(b) < 4:
            continue

        width_ratio = (b[2] - b[0]) / real_w if real_w else 1.0
        height_ratio = (b[3] - b[1]) / real_h if real_h else 1.0

        if b[0] == 0 and height_ratio > 0.8 and 0.6 < width_ratio < 0.95:
            if len(list(node)) > 0:
                drawer_panels.append(node)
                is_drawer_open = True
                print(
                    f"[*] 命中 Drawer 面板: {rid or cls} | 宽度占比: {width_ratio:.2%}",
                    file=sys.stderr,
                )

    elements: list[str] = []
    skipped_visible = skipped_bounds = skipped_size = skipped_drawer = 0

    for node in root.iter("node"):
        if node.get("visible-to-user") == "false":
            skipped_visible += 1
            continue
        bounds_str = node.get("bounds")
        if not bounds_str:
            skipped_bounds += 1
            continue

        b = list(map(int, re.findall(r"\d+", bounds_str)))
        if len(b) != 4 or (b[2] - b[0]) < 10 or (b[3] - b[1]) < 10:
            skipped_size += 1
            continue

        if is_drawer_open:
            in_drawer = False
            curr = node
            while curr in parent_map:
                if curr in drawer_panels:
                    in_drawer = True
                    break
                curr = parent_map[curr]
            if not in_drawer:
                skipped_drawer += 1
                continue

        text = node.get("text", "").strip()
        desc = node.get("content-desc", "").strip()
        resource_id = node.get("resource-id", "").strip()
        is_clickable = node.get("clickable") == "true"

        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        mx, my = map_to_1000(cx, cy)

        label = text if text else desc
        if not label and resource_id:
            label = f"[ID] {resource_id.split('/')[-1]}"
        if not label:
            label = "[Clickable]" if is_clickable else "[View]"

        info = "clickable" if is_clickable else "static"
        elements.append(f"- {label}: [{info}] pos=[{mx},{my}] size=[{b[2]-b[0]}x{b[3]-b[1]}]")

    if is_drawer_open:
        header = "⚠️ [Drawer Mode] 已屏蔽被遮挡的元素，当前仅显示 Drawer 内容"
    else:
        header = "🌐 [Normal Mode] 未检测到 Drawer，显示全屏元素"

    stats = (
        f"\n--- stats (stderr) ---\n"
        f"nodes skipped: invisible={skipped_visible}, no_bounds={skipped_bounds}, "
        f"tiny={skipped_size}, drawer_occlusion={skipped_drawer}\n"
        f"nodes kept: {len(elements)}\n"
        f"drawer_open={is_drawer_open}, real_w/h from first node bounds indices [2],[3]: {real_w}x{real_h}\n"
    )
    print(stats, file=sys.stderr)
    return f"{header}\n" + "\n".join(elements)


def main() -> None:
    parser = argparse.ArgumentParser(description="Dry-run UI 语义地图（本地 XML）")
    parser.add_argument(
        "xml_path",
        nargs="?",
        default="ui_dump.xml",
        help="uiautomator dump 的 XML 路径（默认 ui_dump.xml）",
    )
    parser.add_argument(
        "--mission",
        action="store_true",
        help="再输出嵌入 MISSION_SYSTEM_PROMPT 的全文（与主任务阶段结构一致），便于核对总长度",
    )
    parser.add_argument(
        "--stub-task-lines",
        type=int,
        default=12,
        metavar="N",
        help="--mission 时占位【核心任务】重复行数，用来模拟长 task",
    )
    args = parser.parse_args()

    path = Path(args.xml_path)
    if not path.is_file():
        print(f"[!] 文件不存在: {path}", file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding="utf-8", errors="replace")
    ui_block = parse_ui_context(text)
    print(ui_block)

    if args.mission:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from executor.prompts.mission import MISSION_SYSTEM_PROMPT

        stub_task = "(占位長主線)\n" * max(1, args.stub_task_lines)
        full_prompt = MISSION_SYSTEM_PROMPT.format(
            task=stub_task.rstrip("\n"),
            history_context="（占位：無歷史）",
            ui_context=ui_block,
            global_plan="（占位：未跑 Planning）",
        )
        print("\n" + "=" * 60)
        print("--- MISSION_SYSTEM_PROMPT 全文预览（占位 task/history）---")
        print("=" * 60 + "\n")
        print(full_prompt)
        print("\n--- 统计 ---")
        print(f"ui_context 块: {len(ui_block)} 字符", file=sys.stderr)
        print(f"mission system_prompt 合计: {len(full_prompt)} 字符", file=sys.stderr)


if __name__ == "__main__":
    main()
