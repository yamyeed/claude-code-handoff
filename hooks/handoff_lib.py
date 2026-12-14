#!/usr/bin/env python3
"""共享逻辑：项目 key、状态文件、上下文 token、阈值。

hooks 目录里被多个 hook 共用，脚本各自 sys.path.insert 后 import。
"""
import hashlib
import json
import os
import re
import subprocess
import time

HOME = os.path.expanduser("~")
CONFIG_PATH = os.path.join(HOME, ".claude", "context-guard.json")
HANDOFF_DIR = os.path.join(HOME, ".claude", "handoffs")
STATE_DIR = os.path.join(HOME, ".claude", "hooks", ".state")

DEFAULTS = {
    "notice_pct": 0.30,
    "warn_pct": 0.50,
    "urge_pct": 0.70,
    "critical_pct": 0.85,
    "window_fallback": 200_000,
    "repeat_every_prompts": 8,
    "timeline_min_gap_sec": 180,
    # 状态段最多保留的正文行数（不含标题 / 空行），超出由 compress_state() 裁剪
    "state_max_lines": 30,
    # 降档迟滞：最近一次档位在此秒数内只升不降
    "level_hysteresis_sec": 1800,
    # 临界档在这么多秒内最多提醒一次
    "critical_cooldown_sec": 1800,
}

STATE_HEADING = "## 当前状态"
TIMELINE_HEADING = "## 时间线"
SECTION_RE = re.compile(r"(?m)^## ")
STATE_LIMIT_MARKER = "<!-- state-trimmed -->"

LEVELS = ["notice", "warn", "urge", "critical"]

SKELETON = """# {name}

<!-- project: {proj} -->

## 当前状态

- 下一步：
- 卡在：
- 关键文件：

## 时间线

"""

MARKER_RE = re.compile(r"^\s*<!--\s*project:\s*(.+?)\s*-->\s*$", re.M)


def extract_marker(text):
    """取文件里第一条 project 标记。找不到返回 None。"""
    m = MARKER_RE.search(text or "")
    return m.group(1).strip() if m else None


def strip_markers(text, keep_first=False):
    """去掉所有独立成行的 project 标记；keep_first 时保留第一条。"""
    kept = [False]

    def repl(m):
        if keep_first and not kept[0]:
            kept[0] = True
            return m.group(0)
        return ""

    return MARKER_RE.sub(repl, text)


def ensure_marker(path, proj):
    """保证文件顶部有且只有一条 project 标记。

    Why：标记原来写在文件末尾，但 append_timeline 是往末尾追加，
    标记会被逐步抬到正文中间；任何一次整篇重写（人或 agent 用 Write）
    都会把它抹掉。ccnext 靠它判断「这份 handoff 属于哪个项目」，
    抹掉后就只能退回「取最新一份」，于是把 session 接到别的项目上。
    现在固定放在标题下，并且每次追加时自愈。
    """
    if not proj:
        return False
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except Exception:
        return False

    existing = extract_marker(text)
    if existing == proj and text.count("<!-- project:") == 1:
        return False

    body = strip_markers(text).lstrip("\n")
    marker = f"<!-- project: {proj} -->\n"
    lines = body.split("\n", 1)
    if lines and lines[0].startswith("# "):
        title, rest = lines[0], (lines[1] if len(lines) > 1 else "")
        new = f"{title}\n\n{marker}\n{rest.lstrip()}"
    else:
        new = f"{marker}\n{body}"
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)
        return True
    except Exception:
        return False


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            for k, v in loaded.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    cfg[k] = v
    except Exception:
        pass
    return cfg


CLAUDE_TREE = os.path.join(HOME, ".claude")


def is_non_project(path):
    """home 本身和 Claude 配置树都不是「项目」，不该有 handoff。

    Why：home 目录通常不是 git 仓库，若不排除，所有从 `~` 启动的 session
    都会落到同一份 home-xxxx.md 上，几个项目的进度混在一起，
    一进新会话就看到别的项目的状态。~/.claude 同理：它是配置目录，
    hook 在里头跑就会给 handoffs/ 自己、bin/ 自己各建一份空骨架。
    """
    if not path:
        return True
    p = os.path.realpath(path)
    home = os.path.realpath(HOME)
    tree = os.path.realpath(CLAUDE_TREE)
    if p == home:
        return True
    return p == tree or p.startswith(tree + os.sep)


def project_dir(data=None):
    """项目根：优先 CLAUDE_PROJECT_DIR，其次 git 根，最后 cwd。

    落在 home 或 ~/.claude 里时返回空串，表示「这不是项目」。
    """
    cand = None
    if isinstance(data, dict):
        cand = data.get("cwd") or (data.get("workspace") or {}).get("current_dir")
    cand = cand or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cand,
            capture_output=True,
            text=True,
            timeout=1,
        )
        if out.returncode == 0 and out.stdout.strip():
            cand = out.stdout.strip()
    except Exception:
        pass
    if is_non_project(cand):
        return ""
    return cand


def project_key(path):
    """把路径变成稳定的、可读的文件名片段。

    必须用内容哈希而不是内置 hash()：后者每个进程都不同，
    会让每次 hook 调用都新建一份 handoff。
    """
    base = os.path.basename(path.rstrip("/")) or "root"
    digest = hashlib.md5(path.encode("utf-8")).hexdigest()[:6]
    slug = re.sub(r"[^0-9A-Za-z一-鿿_-]+", "-", base)[:40].strip("-") or "proj"
    return f"{slug}-{digest}"


def handoff_path(proj):
    os.makedirs(HANDOFF_DIR, exist_ok=True)
    return os.path.join(HANDOFF_DIR, project_key(proj) + ".md")


def ensure_handoff(proj):
    """返回 (路径, 是否新建)。新建时写入骨架，并记住项目真实路径。

    已有文件也会调用 ensure_marker 自愈：标记被抬到中间或被整篇重写抹掉时补回来。
    proj 为空（home / ~/.claude）时返回 ("", False)，调用方据此跳过所有写入。
    """
    if not proj:
        return "", False
    path = handoff_path(proj)
    if not os.path.exists(path):
        name = os.path.basename(proj.rstrip("/")) or proj
        with open(path, "w", encoding="utf-8") as f:
            f.write(SKELETON.format(name=name, proj=proj))
        return path, True
    ensure_marker(path, proj)
    return path, False


def read_project_of_handoff(path):
    """读 project 标记。不再只看开头 4000 字——老文件的标记可能在正文中间。

    先读头部（快路径），没有再全文扫描，最后回退到文件名里的 slug 反查。
    """
    try:
        with open(path, encoding="utf-8") as f:
            head = f.read(4000)
        m = extract_marker(head)
        if m:
            return m
        with open(path, encoding="utf-8") as f:
            return extract_marker(f.read())
    except Exception:
        return None


def context_tokens(transcript_path):
    """最近一条 assistant 消息的输入 token 数，只读文件尾部。"""
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return None
    window = 4 * 1024 * 1024
    with open(transcript_path, "rb") as f:
        f.seek(max(0, size - window))
        blob = f.read().decode("utf-8", "replace")
    lines = blob.split("\n")
    if size > window:
        lines = lines[1:]
    for line in reversed(lines):
        if '"usage"' not in line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") != "assistant":
            continue
        u = (rec.get("message") or {}).get("usage") or {}
        if not u:
            continue
        total = (
            u.get("input_tokens", 0)
            + u.get("cache_creation_input_tokens", 0)
            + u.get("cache_read_input_tokens", 0)
        )
        if total:
            return int(total)
    return None


def probe_window(transcript_path):
    """从 transcript 里读模型真实窗口大小；读不到返回 None。

    Claude Code 会在部分记录里带 context_window_size，命令行状态栏也用它。
    """
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return None
    window = 2 * 1024 * 1024
    with open(transcript_path, "rb") as f:
        f.seek(max(0, size - window))
        blob = f.read().decode("utf-8", "replace")
    for line in reversed(blob.split("\n")):
        for m in re.finditer(r'"context_window_size"\s*:\s*(\d+)', line):
            try:
                v = int(m.group(1))
                if v >= 100_000:
                    return v
            except Exception:
                pass
    return None


def window_sensor_path(session_id):
    return os.path.join(STATE_DIR, f"{session_id}.win.json")


def record_window(session_id, window, tokens=None, used_pct=None):
    """statusline 每次渲染时把真实窗口写下来，供 hook 读取。

    Why：transcript 里并没有 context_window_size 字段（实测 151 个会话 0 命中），
    但 statusline 的 stdin JSON 里确实有 context_window.context_window_size。
    这是唯一能拿到真实窗口的地方。
    """
    if not session_id:
        return False
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        rec = {
            "session_id": session_id,
            "window": int(window) if window else None,
            "tokens": int(tokens) if tokens is not None else None,
            "used_percentage": used_pct,
            "at": int(time.time()),
        }
        with open(window_sensor_path(session_id), "w", encoding="utf-8") as f:
            json.dump(rec, f)
        return True
    except Exception:
        return False


def read_window_sensor(session_id, max_age_sec=900):
    if not session_id:
        return None
    try:
        with open(window_sensor_path(session_id), encoding="utf-8") as f:
            rec = json.load(f)
        if not isinstance(rec, dict):
            return None
        w = rec.get("window")
        if not isinstance(w, int) or w < 100_000:
            return None
        if time.time() - int(rec.get("at", 0)) > max_age_sec:
            return None
        return rec
    except Exception:
        return None


def effective_window(transcript_path, cfg, session_id=None):
    """优先 statusline 传感器，其次 transcript 探针，最后回退配置值。"""
    sid = session_id
    if not sid and transcript_path:
        try:
            sid = os.path.basename(transcript_path)
            if sid.endswith(".jsonl"):
                sid = sid[:-6]
        except Exception:
            sid = None
    rec = read_window_sensor(sid)
    if rec:
        return int(rec["window"]), True
    w = probe_window(transcript_path)
    if w:
        return w, True
    return int(cfg["window_fallback"]), False


def _section_range(content, heading_regex):
    """返回 (标题行起点, 正文起点, 正文终点)；正文到下一个 `## ` 为止。"""
    m = re.search(heading_regex, content, re.M)
    if not m:
        return None
    body_start = m.end()
    nxt = SECTION_RE.search(content, body_start)
    body_end = nxt.start() if nxt else len(content)
    return m.start(), body_start, body_end


STATE_HEADING_RE = r"^## 当前状态[^\n]*\n"
TIMELINE_HEADING_RE = r"^## 时间线[^\n]*\n"


def state_section(content):
    """取【当前状态】正文；遇到下一个 `## ` 就停，不会把后面的小节卷进来。"""
    r = _section_range(content or "", STATE_HEADING_RE)
    if not r:
        return ""
    return (content or "")[r[1]:r[2]]


def timeline_section(content):
    r = _section_range(content or "", TIMELINE_HEADING_RE)
    if not r:
        return ""
    return (content or "")[r[1]:r[2]]


def _count_body_lines(text):
    return sum(1 for l in text.splitlines() if l.strip() and not l.startswith("<!--"))


def archive_overflow_state(path, cfg):
    """状态段超过 state_max_lines 时，把超出的尾部挪到「状态归档」小节。

    返回 (是否改动, 归档行数)。不删内容：被挪走的部分原样放进
    `## 状态归档`（放在 `## 时间线` 之前），只是不再被注入。

    约定状态段是「新的在前」，所以保留前 N 行、归档后面的旧内容。
    """
    if not path or not os.path.exists(path):
        return False, 0
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return False, 0
    r = _section_range(content, STATE_HEADING_RE)
    if not r:
        return False, 0
    _, bs, be = r
    body = content[bs:be]
    lines = body.splitlines()
    keep, overflow = [], []
    max_lines = int(cfg.get("state_max_lines", 30))
    count = 0
    seen_limit = False
    for line in lines:
        is_body = bool(line.strip()) and not line.strip().startswith("<!--")
        if is_body:
            if count < max_lines and not seen_limit:
                keep.append(line)
                count += 1
            else:
                seen_limit = True
                overflow.append(line)
        else:
            (overflow if seen_limit else keep).append(line)
    if not overflow or not any(l.strip() for l in overflow):
        return False, 0
    archived = "\n".join(overflow).strip("\n")
    header = f"## 状态归档\n\n<!-- archived at {time.strftime('%Y-%m-%d %H:%M')} -->\n\n"
    new_body = "\n".join(keep).rstrip() + f"\n\n{STATE_LIMIT_MARKER}\n\n"
    new_content = content[:bs] + new_body + content[be:]
    # 归档插在「时间线」之前，没有时间线就插在文件末尾
    tpos = re.search(TIMELINE_HEADING_RE, new_content, re.M)
    if tpos:
        insert_at = tpos.start()
        ensure_nl = "" if new_content[:insert_at].endswith("\n\n") else "\n"
        new_content = new_content[:insert_at] + ensure_nl + header + archived + "\n\n" + new_content[insert_at:]
    else:
        new_content = new_content.rstrip("\n") + "\n\n" + header + archived + "\n"
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)
        return True, len(overflow)
    except Exception:
        return False, 0


def effective_level(level, state, cfg):
    """带迟滞的档位：刚降下来就忽略，临界有冷却。

    为什么：会话在 200k 附近时 ratio 会在相邻档之间抖动，
    不加迟滞就会每轮都在「临界 / 收口」之间来回喊。
    """
    if level is None:
        return None
    rank = LEVELS.index(level)
    last_level = state.get("level") or ""
    last_rank = LEVELS.index(last_level) if last_level in LEVELS else -1
    last_change = int(state.get("level_changed_at", 0))
    now = int(time.time())
    if last_rank > rank and last_change and now - last_change < cfg.get("level_hysteresis_sec", 1800):
        return last_level
    return level


def level_for(tokens, window, cfg):
    ratio = tokens / float(window) if window else 0
    cur = None
    for name in LEVELS:
        if ratio >= cfg[f"{name}_pct"]:
            cur = name
    return cur, ratio


def read_state(session_id):
    path = os.path.join(STATE_DIR, f"{session_id}.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_state(session_id, state):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        path = os.path.join(STATE_DIR, f"{session_id}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception:
        pass


def human(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    return f"{n / 1_000:.0f}k"


def append_timeline(path, text, cfg):
    """往时间线追加一行，带节流和去重。返回是否写入。

    调用方已把内容摘要成一行，所以长度下限设得很低；
    真正挡住噪音的是「同一分钟」和「内容重复」两条。
    """
    if not text or len(text) < 10:
        return False
    # 换行符会把一行拆成多行，破坏下面的 timeline 行解析；顺手压掉
    text = " ".join(text.split())[:160]
    if not text:
        return False
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return False

    timeline = timeline_section(content)
    lines = [l for l in timeline.splitlines() if l.startswith("- ")]
    if lines:
        m = re.match(r"- (\d{2}-\d{2} \d{2}:\d{2}) (.*)", lines[-1])
        if m:
            # 同一条内容不重复记
            if m.group(2)[:60] == text[:60]:
                return False
            try:
                last_ts = time.mktime(
                    time.strptime(
                        f"{time.localtime().tm_year}-{m.group(1)}", "%Y-%m-%d %H:%M"
                    )
                )
                if time.time() - last_ts < cfg["timeline_min_gap_sec"]:
                    return False
            except Exception:
                pass

    stamp = time.strftime("%m-%d %H:%M")
    try:
        r = _section_range(content, TIMELINE_HEADING_RE)
        if r:
            # 追加点必须在「## 时间线」小节的内部（正文尾部），而不是文件末尾：
            # 文件在时间线小节之后可能还有别的 `## ` 小节（如「★ 本轮新增」），
            # 无条件写到末尾会把新条目塞进那个小节，时间线被劈成两段。
            _, bs, be = r
            body = content[bs:be]
            if body and not body.endswith("\n"):
                body += "\n"
            body += f"- {stamp} {text}\n"
            content = content[:bs] + body + content[be:]
        else:
            if not content.endswith("\n"):
                content += "\n"
            content += f"\n## 时间线\n\n- {stamp} {text}\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return True
    except Exception:
        return False
