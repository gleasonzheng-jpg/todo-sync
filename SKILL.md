---
name: todo-sync
description: 把微信/QQ 里的待办自动同步到云端待办应用（today-todo）。串起 chat-digest 的日报数据，抽取可执行事项、去重、按截止过滤，再用浏览器写入目标站点；支持本地持久化登录态与云端 storageState 两种部署。当用户说「待办同步」「把待办写进 today-todo」「每天自动更新待办」时使用。
---

# todo-sync · 待办自动同步

## 链路

```
chat-digest 日报 json
   → extract_todos.py   抽待办（规则+去重+过期过滤）→ outbox/<日期>-todos.json
   → write_todos.mjs    浏览器写入（SDK 优先，UI 兜底）
```

## 命令

```bash
PY=python3
SC=~/.workbuddy/skills/todo-sync/scripts

$PY -S $SC/extract_todos.py --date 2026-11-13            # 生成 payload 并记去重状态
$PY -S $SC/extract_todos.py --date 2026-11-13 --dry-run  # 只看不写
$PY -S $SC/qq_bot.py selftest                            # QQ 机器人配置自检
```

```bash
cd ~/.chat-access/writer
node write_todos.mjs --payload ~/.chat-access/outbox/2026-11-13-todos.json --login   # 首次登录
node write_todos.mjs --payload ... --dry-run                                          # 只打印
node write_todos.mjs --payload ...                                                    # 本地写入
node write_todos.mjs --payload ... --state ~/.chat-access/state.json --headless        # 云端写入
```

## 关键约定

- 退出码：`0` 成功；`2` 参数缺失；`3` **未登录**（调度侧应告警，不要重试到天亮）
- 去重状态：`~/.chat-access/todo_state.json`，保留 45 天，跨天不重复推
- 过期不推：截止日已过的默认丢弃（`--include-expired` 放开）
- 目标表：`todos(id, title, completed, day_key, created_at)`，只有 `title` 可写正文，所以来源与截止都压进标题

## 与 QQ 的关系

QQ 走**官方机器人**（`qq_bot.py`），不读个人号数据库。机器人只收 @ 它的消息，回复有白名单/时段/频率/敏感词四道闸，默认 `dry_run`，`~/.chat-access/qq_bot.disabled` 是全局急停开关。

## 详见

`references/architecture.md`：整体架构、两站点写入机制、本地与云端差异、登录态处理、QQ 自动回复的触发规则与安全边界。
