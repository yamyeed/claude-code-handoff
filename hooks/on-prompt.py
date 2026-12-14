#!/usr/bin/env python3
"""UserPromptSubmit hook —— 按真实窗口的百分比提醒收口。

与 Stop hook 的分工：Stop 管「交付完成」的切点，这里管「已经太深」的兜底。
提示按档位只在升档时出现，高位每 N 轮复述一次，避免刷屏。
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import handoff_lib as H  # noqa: E402

USER_LINE = {
    "notice": "上下文 {ctx}（{pct}）。这个任务做完就换 session，别接着开新话题。",
    "warn": "上下文 {ctx}（{pct}）。收口：不要再展开新问题，把结论写进 handoff。",
    "urge": "上下文 {ctx}（{pct}）。现在写 handoff，然后 `ccnext` 开新 session。",
    "critical": "上下文 {ctx}（{pct}）。已过临界值，立即 handoff，别再做事。",
}

MODEL_RULE = {
    "notice": (
        "【上下文守卫·提示】{ctx}（{pct}）。做完当前任务即可，"
        "不要再读大文件或开新话题；结论写进文件。"
    ),
    "warn": (
        "【上下文守卫·收口】{ctx}（{pct}）。停止展开新问题，只收尾当前这件。"
        "已确定的结论/路径/待办写进 {handoff} 的【当前状态】，不要只留在对话里。"
        "主动告诉用户：这件事做完就该换 session。"
    ),
    "urge": (
        "【上下文守卫·必须交接】{ctx}（{pct}）。本轮结尾必须：\n"
        "1. 更新 {handoff} 的【当前状态】（下一步／卡在／关键文件），"
        "时间线由 hook 自动记，你不要重复写。\n"
        "2. 告诉用户执行 `ccnext` 开新 session。"
    ),
    "critical": (
        "【上下文守卫·临界】{ctx}（{pct}）。停止一切新工作。"
        "本轮只更新 {handoff} 的【当前状态】并让用户执行 `ccnext`。"
        "不要再读文件、不要再跑命令验证。"
    ),
}


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return
    if not isinstance(data, dict):
        return

    transcript = data.get("transcript_path")
    session_id = data.get("session_id") or "unknown"
    if not transcript:
        return

    tokens = H.context_tokens(transcript)
    if not tokens:
        return

    cfg = H.load_config()
    window, known = H.effective_window(transcript, cfg, session_id)
    level, ratio = H.level_for(tokens, window, cfg)
    if level is None:
        return

    state = H.read_state(session_id)
    level = H.effective_level(level, state, cfg)
    if level is None:
        return
    prompts = int(state.get("prompts", 0)) + 1
    last_level = state.get("level") or ""
    last_at = int(state.get("notified_at_prompt", 0))
    now = int(time.time())

    rank = H.LEVELS.index(level)
    last_rank = H.LEVELS.index(last_level) if last_level in H.LEVELS else -1
    crossed = rank > last_rank
    repeat = rank >= H.LEVELS.index("urge") and prompts - last_at >= cfg["repeat_every_prompts"]
    # 临界档加冷却，避免同一档反复刷屏
    if level == "critical" and now - int(state.get("critical_notified_at", 0)) < cfg.get("critical_cooldown_sec", 1800):
        repeat = False
        crossed = False

    if last_level in H.LEVELS and last_level != level:
        state["level_changed_at"] = now

    if not (crossed or repeat):
        state.update(prompts=prompts, level=level, tokens=tokens,
                     updated=now)
        H.write_state(session_id, state)
        return

    proj = H.project_dir(data)
    path, _ = H.ensure_handoff(proj)

    fmt = {
        "ctx": H.human(tokens),
        "pct": f"{ratio * 100:.0f}%",
        "handoff": path or "（当前目录不是项目，没有 handoff）",
    }
    state.update(prompts=prompts, level=level, tokens=tokens,
                 notified_at_prompt=prompts, updated=now)
    if level == "critical":
        state["critical_notified_at"] = now
    H.write_state(session_id, state)

    sys.stdout.write(
        json.dumps(
            {
                "systemMessage": "⚠ " + USER_LINE[level].format(**fmt),
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": MODEL_RULE[level].format(**fmt),
                },
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
