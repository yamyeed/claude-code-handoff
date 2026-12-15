#!/usr/bin/env python3
"""一次性只读审计：扫描 ~/.claude/projects 的 transcript，量 handoff 机制的真实效果。

用法: python3 scripts/audit.py

指标：
- 会话数、峰值上下文分布
- transcript 里含 context_window_size 的会话数（说明窗口探测是否走得通）
- 由 ccnext 启动的会话数（第一条用户消息是 ccnext 的衔接 prompt）
- 装后（以 --cut 给出的安装时间为界）会话主动读写 handoff 的比例
"""
import argparse
import glob
import json
import os
import re
from datetime import datetime, timezone


def tail_lines(path, nbytes=3_000_000):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        f.seek(max(0, size - nbytes))
        blob = f.read().decode("utf-8", "replace")
    lines = blob.split("\n")
    if size > nbytes:
        lines = lines[1:]
    return lines


def first_user_text(path):
    try:
        with open(path, errors="ignore") as f:
            for line in f:
                if '"type":"user"' not in line.replace(" ", ""):
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                c = (o.get("message") or {}).get("content")
                if isinstance(c, str):
                    t = c
                elif isinstance(c, list):
                    t = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
                else:
                    t = ""
                if t and not t.startswith("<"):
                    return t[:120]
    except Exception:
        pass
    return ""


def peak_tokens(path):
    for line in reversed(tail_lines(path)):
        if '"usage"' not in line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") != "assistant":
            continue
        u = (rec.get("message") or {}).get("usage") or {}
        tot = (
            u.get("input_tokens", 0)
            + u.get("cache_creation_input_tokens", 0)
            + u.get("cache_read_input_tokens", 0)
        )
        if tot:
            return int(tot)
    return 0


def quantile(xs, q):
    if not xs:
        return 0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--cut", default="", help="安装日 ISO 时间，例如 YYYY-MM-DDTHH:MM:SS+00:00")
    args = ap.parse_args()
    cut = datetime.fromisoformat(args.cut) if args.cut else None
    files = sorted(glob.glob(os.path.join(args.projects, "*", "*.jsonl")))

    rows = []
    win_hits = 0
    ccnext_launched = 0
    for path in files:
        if "/subagents/" in path or os.path.getsize(path) < 2000:
            continue
        first = first_user_text(path)
        start = None
        cwd = None
        read_handoff = False
        try:
            with open(path, errors="ignore") as f:
                for line in f:
                    if start is None and '"timestamp"' in line:
                        m = re.search(r'"timestamp"\s*:\s*"([^"]+)"', line)
                        if m:
                            start = m.group(1)
                    if cwd is None and '"cwd"' in line:
                        m = re.search(r'"cwd"\s*:\s*"([^"]+)"', line)
                        if m:
                            cwd = m.group(1)
                    if ".claude/handoffs/" in line:
                        read_handoff = True
        except Exception:
            continue
        peak = peak_tokens(path)
        blob = "\n".join(tail_lines(path, 400_000))
        if '"context_window_size"' in blob:
            win_hits += 1
        launched = bool(first and "准备退休" in first)
        if launched:
            ccnext_launched += 1
        try:
            dt = datetime.fromisoformat(start.replace("Z", "+00:00")) if start else None
        except Exception:
            dt = None
        rows.append({"peak": peak, "start": dt, "cwd": cwd or "", "read": read_handoff,
                     "launched": launched, "size_mb": os.path.getsize(path) / 1024 / 1024})

    peaks = [r["peak"] for r in rows if r["peak"] > 0]
    print(f"会话数: {len(rows)}")
    print(f"context_window_size 出现在 transcript: {win_hits} / {len(rows)}")
    print(f"由 ccnext 接续开的会话: {ccnext_launched} / {len(rows)}")
    if peaks:
        print(
            f"峰值上下文: n={len(peaks)} median {quantile(peaks, .5)//1000}k "
            f"p90 {quantile(peaks, .9)//1000}k max {max(peaks)//1000}k"
        )
    if cut:
        late = [r for r in rows if r["start"] and r["start"] >= cut]
        active = sum(1 for r in late if r["read"])
        print(f"装后 {len(late)} 个会话: 读写 handoff {active} 个 ({active / len(late) * 100:.0f}%)"
              if late else "装后无会话")
    print(f"transcript 总大小: {sum(r['size_mb'] for r in rows):.0f} MB")


if __name__ == "__main__":
    main()
