#!/usr/bin/env python3
"""SessionStart hook —— 开新 session 时自动把项目 handoff 带进来。

- 若当前项目有 handoff，把「当前状态」和最近几条时间线注入上下文。
- 若没有，创造一份骨架文件，并告诉用户文件在哪。
这样新 session 不需要你手动 @ 文件，也不依赖 ccnext 拼 prompt。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import handoff_lib as H  # noqa: E402


def current_state_block(path, max_timeline=5):
    """取出「当前状态」段和最近几条时间线（只取小节自身，不卷后面的 ##）。"""
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return ""

    state = H.state_section(content).strip()
    # 归档标记不注入
    state = "\n".join(l for l in state.splitlines() if l.strip() != H.STATE_LIMIT_MARKER).strip()

    seg = H.timeline_section(content)
    timeline = [l.strip() for l in seg.splitlines() if l.strip().startswith("- ")]
    recent = timeline[-max_timeline:]

    parts = []
    if state:
        parts.append(state)
    if recent:
        parts.append("最近进展：\n" + "\n".join(recent))
    return "\n\n".join(parts)


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return
    if not isinstance(data, dict):
        return

    # startup/clear 注入；compact 之后也注入一次状态（压缩后摘要会丢细节）
    source = data.get("source") or "startup"
    if source not in ("startup", "clear", "compact"):
        return

    proj = H.project_dir(data)
    path, created = H.ensure_handoff(proj)

    if not path:
        # home / ~/.claude 不是项目：不注入、不建文件。
        # 但要说清楚原因，否则模型会以为 handoff 机制坏了。
        sys.stdout.write(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": (
                            "【项目交接 · 未注入】当前目录不是项目（home 或 ~/.claude），"
                            "所以没有 handoff 可接。要接着做某个项目，"
                            "先 `cd` 到项目目录再 `ccnext`。"
                        ),
                    }
                },
                ensure_ascii=False,
            )
        )
        return

    if created:
        ctx = (
            f"【项目交接】已为这个项目建立 handoff 文件：{path}\n"
            "收尾时由 hook 自动往时间线追加记录；"
            "【当前状态】需要你在完成任务时更新（下一步／卡在／关键文件）。"
        )
        sys.stdout.write(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": ctx,
                    }
                },
                ensure_ascii=False,
            )
        )
        return

    block = current_state_block(path)
    if not block:
        return

    # 状态段过长时先归档再注入，避免旧内容撑大上下文
    changed, moved = H.archive_overflow_state(path, H.load_config())
    if changed:
        block = current_state_block(path)

    label = "压缩后快照" if source == "compact" else "来自"
    ctx = (
        f"【项目交接 · {label} {os.path.basename(path)}】\n\n{block}\n\n"
        "以上是这个项目上次的进展。直接从「下一步」继续，"
        "不要重新验证已完成的部分；需要细节时再读文件全文。"
    )
    sys.stdout.write(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": ctx,
                }
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
