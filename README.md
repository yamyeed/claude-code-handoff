# Handoff — 给 Coding Agent 的跨会话项目状态

一套给 Claude Code 用的**项目交接机制**：每个项目一份长期存活的 `handoff.md`，4 个 hook 自动维护，一条 `ccnext` 命令接着上次的进度开新会话。

> 配套文章：《我给我的 Coding Agent 做了跨会话记忆，然后量化了它》

## 机制

| 组件 | 触发时机 | 做什么 |
|---|---|---|
| `hooks/on-session-start.py` | 新窗口 / clear / compact | 把项目的【当前状态】+ 最近 5 条时间线注入上下文 |
| `hooks/on-stop.py` | 每轮交付后 | 往时间线追加一行；交付收尾时建议换窗口；临界值询问 |
| `hooks/on-prompt.py` | 每次提问 | 按上下文百分比四档提醒收口 |
| `hooks/on-precompact.py` | 压缩前 | 落一份快照（本轮结论 + git 状态） |
| `statusline.py` | 每次渲染 | 把真实窗口大小落盘给 hook 读 |
| `bin/ccnext` | 手动 | 按目录匹配 handoff，`cd` 过去带 prompt 开新 session |

核心判断：**handoff 不是临终遗言，是项目的活状态。** 时间线由停止钩子追加，【当前状态】由模型在收尾时更新。

## 文件结构

```
~/.claude/
├── handoffs/<项目名>-<md5前6位>.md     # 每项目一份，长期存活
├── hooks/
│   ├── handoff_lib.py                  # 共享逻辑
│   ├── on-session-start.py
│   ├── on-stop.py
│   ├── on-prompt.py
│   └── on-precompact.py
├── bin/ccnext                          # 一键接续命令
├── statusline.py                       # 状态栏 + 窗口传感器
├── context-guard.json                  # 阈值配置
└── settings.json                       # hook 注册
```

handoff 文件两段：

```markdown
# 项目名

<!-- project: /abs/path/to/project -->

## 当前状态
- 下一步：…
- 卡在：…
- 关键文件：…

## 时间线
- 12-14 18:55 …
```

状态段超过 30 行时，尾部自动归档到 `## 状态归档`（不删内容，只是不再注入）。

## 安装

```bash
cp -r hooks/*.py  ~/.claude/hooks/
cp statusline.py  ~/.claude/statusline.py
cp bin/ccnext     ~/.claude/bin/ccnext && chmod +x ~/.claude/bin/ccnext
cp context-guard.json ~/.claude/context-guard.json
```

把 `settings.example.json` 里的 `hooks` 与 `statusLine` 两段合并进 `~/.claude/settings.json`。

依赖：`python3`（标准库），bash 3.2+（macOS 自带即可）。

## 用法

```bash
cd ~/your-project && ccnext        # 按当前目录匹配 handoff 开新 session
ccnext --list                      # 列出所有 handoff
ccnext 2                           # 用第 2 新的 handoff
```

`ccnext` 必须在终端里跑——在对话框里敲只是发了一句话，session 的 cwd 不变。

## 设计要点（踩过的坑）

- **按目录哈希隔离项目**；home 和 `~/.claude` 显式判为非项目，避免所有 `~` 下启动的会话写到同一份文件。
- **时间线只追加**，且只写进 `## 时间线` 小节内部；整篇 Write 覆盖曾丢过 24 条记录。
- **窗口大小从 statusline 拿**，不从 transcript 猜（实测 0/151 命中 `context_window_size`）。
- **临界提示加迟滞**（降档 30 分钟、临界冷却 30 分钟），否则在阈值附近来回刷屏。

## 审计脚本

```bash
python3 scripts/audit.py --cut YYYY-MM-DDTHH:MM:SS+00:00
```

只读扫描 `~/.claude/projects/*/*.jsonl`，输出峰值上下文分布、窗口字段命中数、ccnext 启动数、接续使用率。

## 配置

`context-guard.json` 所有阈值可改：

| 键 | 默认 | 含义 |
|---|---|---|
| `notice_pct` / `warn_pct` / `urge_pct` / `critical_pct` | 0.3 / 0.5 / 0.7 / 0.85 | 四档提醒阈值 |
| `window_fallback` | 200000 | 拿不到真实窗口时的回退值 |
| `state_max_lines` | 30 | 状态段最多保留的正文行数 |
| `level_hysteresis_sec` | 1800 | 降档迟滞 |
| `critical_cooldown_sec` | 1800 | 临界档提醒冷却 |
| `timeline_min_gap_sec` | 180 | 时间线最小写入间隔 |
| `repeat_every_prompts` | 8 | 高位档每 N 轮复述一次 |

## License

MIT
