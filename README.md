# todo-sync

一个面向 AI Agent 的**待办自动同步 Skill**：衔接 [chat-digest](https://github.com/gleasonzheng-jpg/chat-digest) 的每日聊天日报，自动抽取可执行待办事项、按内容指纹跨天去重并过滤已过期条目，生成标准化 `outbox` payload 供浏览器写入云端待办应用；同时内置基于 **QQ 开放平台官方机器人**的安全事件接收与自动回复服务。

## 整体链路

```text
chat-digest 日报 JSON
   → scripts/extract_todos.py   规则抽取 + 截止解析 + 45天指纹去重 + 过期过滤
   → ~/.chat-access/outbox/<日期>-todos.json
   → 浏览器写入器（本地持久化 profile / 云端 storageState 无头模式）
```

## 核心特性

- **克制、可复现的待办抽取（`scripts/extract_todos.py`）**：
  - 基于硬信号词（截止、报名、提交、缴费、考试、作业、答辩等）与多种中文日期格式解析截止时间。
  - 按 `sha1(平台|会话|正文前20字)` 记录 45 天去重状态（`~/.chat-access/todo_state.json`），跨天不重复写入。
  - 默认丢弃已过截止日的事项（可通过 `--include-expired` 放开），支持 `--dry-run` 预演。
- **本地与云端双形态写入架构（`references/architecture.md`）**：
  - 采集与抽取层留在本地，写入层通过 `outbox/*.json` 解耦；明确约定退出码（`0` 成功 / `2` 参数缺失 / `3` 会话未登录触发告警）。
- **QQ 官方机器人安全链路（`scripts/qq_bot.py`）**：
  - 走官方机器人接口，不接触个人号数据库。
  - 内置四道硬闸门（群白名单、触发关键词、23:00–08:00 静默时段、频率/总量限流）+ 默认 `dry_run` + `~/.chat-access/qq_bot.disabled` 全局急停开关。
  - 支持多把 `X-Signature-Ed25519` 公钥平滑轮换验签、access_token 自动缓存刷新与全量审计日志。

## 目录结构

```text
todo-sync/
├── SKILL.md                      # Skill 主指令、命令入口与关键约定
├── references/
│   └── architecture.md           # 整体架构、本地/云端登录态差异、QQ 机器人安全边界与已知限制
├── scripts/
│   ├── extract_todos.py          # 从 chat-digest 日报抽取、去重、过滤并产出 outbox payload
│   └── qq_bot.py                 # QQ 官方机器人 webhook 验签、四道闸门控制与自动回复服务
├── LICENSE
└── README.md
```

## 安装方式

```bash
git clone https://github.com/gleasonzheng-jpg/todo-sync.git

# 安装到你的 Agent skills 目录（按实际工具选择其一）
ln -s "$(pwd)/todo-sync" ~/.gemini/config/skills/todo-sync
# 或
cp -R todo-sync ~/.workbuddy/skills/todo-sync
```

> 建议与上游采集 Skill [chat-digest](https://github.com/gleasonzheng-jpg/chat-digest) 搭配使用。

## 常用命令

```bash
# 从 chat-digest 日报抽取指定日期的待办 payload（只看不写）
python3 -S scripts/extract_todos.py --date 2026-11-13 --dry-run

# 正式生成 outbox/<日期>-todos.json 并记录去重状态
python3 -S scripts/extract_todos.py --date 2026-11-13

# QQ 官方机器人配置自检
python3 -S scripts/qq_bot.py selftest
```

详细架构、云端/本地写入器对接与安全配置请参考 [references/architecture.md](./references/architecture.md)。

## 隐私与安全说明

- 所有运行期凭据（`client_secret`、浏览器登录态 `state.json`、日志与本地状态文件）均保存在 `~/.chat-access/` 下且不随本仓库分发。
- 发布版本已移除任何个人站点地址与 `sharecode`，部署时请替换为你自己的目标应用地址。

## License

[MIT](./LICENSE)
