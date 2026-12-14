#!/usr/bin/env python3
"""PreCompact hook —— 压缩前把状态落盘。

为什么需要它：上下文压缩之后，窗口里只剩一份摘要，早期约定和已验证的结论
会被丢掉。压缩前把「最后一轮结论 + git 状态 + 压缩点标记」写进 handoff，
压缩完 SessionStart(source=compact) 再把状态段注入回来，状态不靠摘要。

stdout 必须是空或合法 JSON；任何异常都静默退出，绝不阻止压缩。
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import handoff_lib as H  # noqa: E402


def last_assistant_text(transcript_path):
    """从 transcript 尾部读最后一条 assistant 文本（只读尾部 1MB）。"""
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return ""
    with open(transcript_path, "rb") as f:
        f.seek(max(0, size - 1_048_576))
        blob = f.read().decode("utf-8", "replace")
    lines = blob.split("\n")
    if size > 1_048_576:
        lines = lines[1:]
    for line in reversed(lines):
        if '"assistant"' not in line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") != "assistant":
            continue
        msg = rec.get("message") or {}
        content = msg.get("content")
        parts = []
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text") or "")
        text = " ".join(p for p in parts if p.strip())
        text = " ".join(text.split())
        if text:
            return text[:160]
    return ""


def git_snapshot(cwd):
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain", "--branch"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if out.returncode != 0:
            return ""
        lines = [l for l in out.stdout.splitlines() if l.strip()]
        if not lines:
            return ""
        branch = lines[0].replace("## ", "").split("...")[0].strip()
        dirty = sum(1 for l in lines[1:] if not l.startswith("??"))
        return f"git {branch} dirty={dirty}"
    except Exception:
        return ""


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return
    if not isinstance(data, dict):
        return

    proj = H.project_dir(data)
    path, _ = H.ensure_handoff(proj)
    if not path:
        return

    cfg = H.load_config()
    transcript = data.get("transcript_path")
    trigger = str(data.get("trigger") or "auto")
    summary = last_assistant_text(transcript) if transcript else ""
    git = git_snapshot(proj)

    bits = [f"压缩点（{trigger}）"]
    if git:
        bits.append(git)
    if summary:
        bits.append(summary)
    line = " · ".join(bits)
    if len(line) > 160:
        line = line[:160]
    H.append_timeline(path, line, cfg)
    H.archive_overflow_state(path, cfg)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
