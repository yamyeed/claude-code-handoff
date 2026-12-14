#!/usr/bin/env python3
"""Stop hook —— 每轮交付结束时跑。

做三件事：
1. 机械地把「这一轮交付了什么」追加进项目的 handoff 时间线（不经过模型，
   所以上下文退化也不会影响记录质量）。
2. 任务收尾时提醒用户换 session。
3. 上下文到临界值时，询问用户是否开一个新终端窗口跑 ccnext。

stdout 必须是空或合法 JSON；任何异常都静默退出，绝不打断会话。
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import handoff_lib as H  # noqa: E402

# 这些词出现，说明这一轮多半是收尾/交付，是换 session 的好切点
DELIVERY_HINTS = (
    "完成", "已生成", "已保存", "已写入", "已创建", "已更新", "搞定",
    "做好了", "改好了", "写好了", "跑通了", "测试通过",
    "已提交", "已修复",
)


def summarize(message):
    """把最后一条助手消息压成一行可读摘要。"""
    text = (message or "").strip()
    if not text:
        return ""
    # 去掉代码块，避免把整段代码塞进时间线
    out = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        out.append(line.strip())
    text = " ".join(out)
    text = " ".join(text.split())
    if len(text) <= 100:
        return text
    return text[:100] + "…"


def is_delivery(message):
    return any(h in (message or "") for h in DELIVERY_HINTS)


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return
    if not isinstance(data, dict):
        return

    # 后台任务/定时唤醒还挂着，说明会话没真正结束，不提醒
    if data.get("background_tasks"):
        return
    if data.get("session_crons"):
        return

    transcript = data.get("transcript_path")
    session_id = data.get("session_id") or "unknown"
    message = data.get("last_assistant_message") or ""
    cfg = H.load_config()

    proj = H.project_dir(data)
    path, created = H.ensure_handoff(proj)

    # 1. 机械记录时间线（path 为空说明在 home / ~/.claude，不记）
    line = summarize(message)
    if line and path:
        H.append_timeline(path, line, cfg)
    # 状态段超限时归档旧内容，避免注入块无限增长
    if path:
        H.archive_overflow_state(path, cfg)

    if not transcript:
        return

    tokens = H.context_tokens(transcript)
    if not tokens:
        return
    window, known = H.effective_window(transcript, cfg, session_id)
    level, ratio = H.level_for(tokens, window, cfg)

    state = H.read_state(session_id)
    prev_level = state.get("level") or ""
    now = int(time.time())
    level = H.effective_level(level, state, cfg)
    if level and level != prev_level:
        state["level_changed_at"] = now
    state["tokens"] = tokens
    state["level"] = level or ""
    state["delivered_at"] = now

    ctx = H.human(tokens)
    pct = f"{ratio * 100:.0f}%"

    out = {}

    # 2. 交付完成 → 建议换 session
    if is_delivery(message) and level in (None, "notice", "warn"):
        if not state.get("delivery_nudged"):
            state["delivery_nudged"] = True
            where = os.path.basename(path) if path else "（当前目录不是项目，未记录）"
            out["systemMessage"] = (
                f"✓ 这轮交付完成了。上下文 {ctx}（{pct}）。"
                f"这是个干净的切点——用 `ccnext` 开新 session，"
                f"handoff 已自动记到 {where}。"
            )
    else:
        state.pop("delivery_nudged", None)

    # 3. 临界值 → 问是否自动开新窗口（带冷却，避免每轮都问）
    if level == "critical" and now - int(state.get("critical_asked_at", 0)) >= cfg.get("critical_cooldown_sec", 1800):
        state["critical_asked_at"] = now
        out["systemMessage"] = (
            f"⚠ 上下文 {ctx}（{pct}），已到临界值。要现在开一个新窗口继续吗？"
            f"（我会先写好 handoff，再执行 ccnext）"
        )
        out["hookSpecificOutput"] = {
            "hookEventName": "Stop",
            "additionalContext": (
                f"【上下文守卫·临界】当前 {ctx}（{pct}）。"
                "下一轮回答开头先问用户：要现在开新窗口继续吗？"
                "若用户同意，就把本轮结论补进 handoff 的【当前状态】，"
                "然后提示用户在终端执行 ccnext。不要自行用 osascript 开窗。"
            ),
        }

    H.write_state(session_id, state)

    if out:
        sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
