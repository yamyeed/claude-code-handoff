#!/usr/bin/env python3
"""Claude Code statusLine.

  Opus │ ctx 87k/200k 43% │ ~/proj (main*) │ $1.23 │ 62m

Field names verified against Claude Code 2.1.331:
  model.display_name
  context_window.{total_input_tokens,total_output_tokens,context_window_size,
                  used_percentage,current_usage}
  workspace.current_dir / cwd
  cost.{total_cost_usd,total_duration_ms}
  exceeds_200k_tokens  (root level)

Must exit 0 and write stdout only, or the bar goes blank.
"""
import json
import os
import subprocess
import sys

WARN_PCT = 60   # start wrapping the session up
CRIT_PCT = 75   # open a new session

GREEN, YELLOW, RED = "\033[32m", "\033[33m", "\033[31m"
CYAN, MAGENTA, DIM, RESET = "\033[36m", "\033[35m", "\033[90m", "\033[0m"


def human(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.0f}k"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def git(args, cwd):
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=0.4
        )
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def context_segment(cw, exceeds):
    """-> (text, colored) or None."""
    if not isinstance(cw, dict):
        cw = {}

    size = cw.get("context_window_size") or 200_000
    used = cw.get("total_input_tokens")
    if used is None:
        usage = cw.get("current_usage") or {}
        if isinstance(usage, dict) and usage:
            used = (
                usage.get("input_tokens", 0)
                + usage.get("cache_creation_input_tokens", 0)
                + usage.get("cache_read_input_tokens", 0)
            )
    if used is None:
        pct = cw.get("used_percentage")
        if pct is None:
            if exceeds:
                return f"{RED}ctx >200k{RESET}", True
            return None
        used = int(size * pct / 100)

    used = int(used)
    pct = used * 100.0 / size if size else 0.0
    if pct >= CRIT_PCT:
        color = RED
    elif pct >= WARN_PCT:
        color = YELLOW
    else:
        color = GREEN
    return f"{color}ctx {human(used)}/{human(size)} {pct:.0f}%{RESET}", True


def sensor_snapshot(data):
    """把真实窗口落盘给 hooks 读（hooks 读不到 transcript 里的窗口字段）。"""
    try:
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/hooks")
        import handoff_lib as H
        sid = data.get("session_id")
        cw = data.get("context_window")
        if not isinstance(cw, dict) or not sid:
            return
        size = cw.get("context_window_size")
        used = cw.get("total_input_tokens")
        if used is None:
            usage = cw.get("current_usage") or {}
            if isinstance(usage, dict) and usage:
                used = (
                    usage.get("input_tokens", 0)
                    + usage.get("cache_creation_input_tokens", 0)
                    + usage.get("cache_read_input_tokens", 0)
                )
        if not size and cw.get("used_percentage") and used:
            size = int(used * 100 / cw["used_percentage"])
        H.record_window(sid, size, used, cw.get("used_percentage"))
    except Exception:
        pass


def main():
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}

    sensor_snapshot(data)

    parts = []

    model = (data.get("model") or {}).get("display_name") if isinstance(
        data.get("model"), dict
    ) else None
    if model:
        parts.append(f"{MAGENTA}{model}{RESET}")

    seg = context_segment(data.get("context_window"), data.get("exceeds_200k_tokens"))
    if seg:
        parts.append(seg[0])

    ws = data.get("workspace") if isinstance(data.get("workspace"), dict) else {}
    cwd = ws.get("current_dir") or data.get("cwd") or os.getcwd()
    short = cwd.replace(os.path.expanduser("~"), "~", 1)
    if len(short) > 30:
        short = "…" + short[-29:]
    loc = short
    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], cwd)
    if branch and branch != "HEAD":
        dirty = "*" if git(["status", "--porcelain", "--untracked-files=no"], cwd) else ""
        loc += f" {CYAN}({branch}{dirty}){RESET}"
    parts.append(loc)

    cost = data.get("cost") if isinstance(data.get("cost"), dict) else {}
    usd = cost.get("total_cost_usd")
    if isinstance(usd, (int, float)) and usd > 0:
        parts.append(f"{DIM}${usd:.2f}{RESET}")
    ms = cost.get("total_duration_ms")
    if isinstance(ms, (int, float)) and ms >= 60_000:
        parts.append(f"{DIM}{int(ms) // 60_000}m{RESET}")

    sys.stdout.write(f" {DIM}│{RESET} ".join(parts))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.stdout.write("claude")
    sys.stdout.write("\n")
