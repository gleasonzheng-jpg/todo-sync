<div align="center">

# todo-sync

**面向 AI Agent 的待办自动同步 Skill（`SKILL.md`）：衔接 `chat-digest` 日报，规则抽取与 45 天指纹去重产出标准 `outbox/*.json` 契约，并附带四道安全闸门的 QQ 官方机器人**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3](https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white)](./scripts/extract_todos.py)
[![Agent Skill](https://img.shields.io/badge/Agent%20Skill-SKILL.md-10B981)](./SKILL.md)
[![Upstream](https://img.shields.io/badge/上游依赖-chat--digest-6366F1)](https://github.com/gleasonzheng-jpg/chat-digest)

<p>
  <a href="./README.md">English</a> · <strong>简体中文</strong>
</p>

</div>

---

## 为什么需要它

很多“聊天转待办”脚本要么每天把昨天的旧通知重复推一遍，要么把早已过期的截止提醒塞满待办列表，还容易把个人站点凭证写死在代码里。**todo-sync** 定位为克制、可复用的中间层：从 [chat-digest](https://github.com/gleasonzheng-jpg/chat-digest) 的日报 JSON 抽取真正需要行动的事项，输出标准化的 `outbox/<日期>-todos.json` 供任何外部写入端（Notion、Todoist、Apple Reminders 或自建应用）消费，并自带严格限流的 QQ 官方机器人服务（[qq_bot.py](./scripts/qq_bot.py)）。

![todo-sync 架构预览](./assets/preview.svg)

---

## 核心特性与架构

- **克制、可复现的待办抽取（[extract_todos.py](./scripts/extract_todos.py)）**：
  - 匹配硬信号词（截止、报名、提交、缴费、选课、考试、作业、答辩等），并自动解析多种中文日期（`11月15日`、`11.15`、`明天`、`本周日`、`HH:MM`）。
  - **45 天 SHA-1 指纹去重**：按 `sha1(平台|会话|正文前20字)` 存入 `~/.chat-access/todo_state.json`，跨天绝不重复推送。
  - **过期自动过滤**：默认丢弃已过截止日的事项（可用 `--include-expired` 放宽），支持 `--dry-run` 预演。
- **标准 `outbox` 解耦契约**：本地采集抽取与下游写入彻底分离，同时规范退出码约定（`0` 成功 / `2` 参数缺失 / `3` 登录态失效告警）。
- **四道安全闸门的 QQ 官方机器人（[qq_bot.py](./scripts/qq_bot.py)）**：
  - 走 QQ 开放平台官方机器人接口，不接触个人号 SQLite 数据库。
  - 强制四道闸门：群白名单、触发关键词、静默时段（`23:00–08:00`）与每群/每日限流（`1 条/分`、`50 条/天`）。
  - 默认 `dry_run: true`，支持多公钥 `X-Signature-Ed25519` 平滑轮换验签、敏感词拦截（转账/密码/身份证等）及全局急停文件（`~/.chat-access/qq_bot.disabled`）。

```mermaid
flowchart LR
    D["chat-digest 日报 (YYYY-MM-DD.json)"] --> E["extract_todos.py (规则 + SHA-1 45天去重 + 过期过滤)"]
    Q["QQ 官方机器人 Webhook (四道闸门 + Ed25519)"] -->|"可选汇总事件"| E
    E --> O["~/.chat-access/outbox/YYYY-MM-DD-todos.json"]
    O --> W["自定义写入端 (Notion / Todoist / Reminders / Web 应用)"]
```

---

## 效果样例与 Outbox 数据契约

**1. 终端预演输出（`python3 -S scripts/extract_todos.py --date 2026-11-13 --dry-run`）**

```text
[extract] 2026-11-13：待办 2 条，过滤 3 条
  + [wechat·群]提交实验教学中心劳动人员名单（截止 11-16）
  + [wechat·群]填写年度设备安全自查在线问卷（截止 11-15 18:00）
  - (duplicate) 课程期末大作业分组登记...
  - (expired) 校内讲座签到...
  - (promo) 校园咖啡小程序满减活动...
```

**2. 标准 `outbox/<日期>-todos.json` 结构定义**

<details>
<summary>查看 extract_todos.py 生成的完整 JSON 字段契约（用于对接自定义写入端）</summary>

```json
{
  "date": "2026-11-13",
  "todos": [
    {
      "platform": "wechat",
      "chat": "实验教学通知群",
      "core": "提交实验教学中心劳动人员名单",
      "due": "11-16",
      "signals": ["提交", "截止"],
      "link": "https://docs.example.com/sheet/123",
      "src_time": "14:20",
      "digest_date": "2026-11-13",
      "fp": "9a3f7b12c4d8e01f23456789abcdef0123456789",
      "title": "[wechat·群]提交实验教学中心劳动人员名单（截止 11-16）",
      "day_key": "2026-11-14"
    }
  ]
}
```

> **仓库边界说明**：特定目标应用的写入脚本（如绑定个人站点的 Playwright 脚本与密钥）刻意保存在本仓库之外。你只需读取 `outbox/*.json` 里的 `todos[].title`、`due`、`link`、`day_key`，即可在外部对接 Notion、Todoist、Apple Reminders 或任意自建待办应用。

</details>

---

## 前置依赖与运行约定

| 项目 | 说明与约定 |
|---|---|
| **上游数据** | 由 [chat-digest](https://github.com/gleasonzheng-jpg/chat-digest) 生成在 `~/Documents/每日消息汇总/` 的 `<日期>.json` |
| **Python 3** | 必需（仅当启用 `qq_bot.py` Ed25519 回调验签时需安装 `cryptography`） |
| **退出码约定** | `0` 成功 · `2` 参数缺失 · `3` 目标端登录态失效（调度侧应告警，不要死循环重试） |
| **全局急停开关** | 创建 `~/.chat-access/qq_bot.disabled` 文件即可立即停用机器人回复，无需重启 |

---

## 快速开始

### 1. 安装 Skill

```bash
git clone https://github.com/gleasonzheng-jpg/todo-sync.git

# 软链到 Antigravity / Gemini 配置目录
ln -s "$(pwd)/todo-sync" ~/.gemini/config/skills/todo-sync

# 或复制到 Claude Code / WorkBuddy
cp -R todo-sync ~/.workbuddy/skills/todo-sync
```

### 2. 抽取每日待办 Payload

```bash
# 仅预演抽取结果，不写入 outbox 也不更新去重状态
python3 -S scripts/extract_todos.py --date 2026-11-13 --dry-run

# 正式生成 ~/.chat-access/outbox/2026-11-13-todos.json 并记录去重状态
python3 -S scripts/extract_todos.py --date 2026-11-13

# 若需放行已过截止日的事项
python3 -S scripts/extract_todos.py --date 2026-11-13 --include-expired
```

### 3. 可选：初始化并自检 QQ 官方机器人

```bash
python3 -S scripts/qq_bot.py init                  # 生成 ~/.chat-access/qq_bot.json 模板
python3 -S scripts/qq_bot.py selftest              # 校验配置、Ed25519 验签与 access_token
python3 -S scripts/qq_bot.py serve                 # 启动 webhook 服务（默认 dry_run=true）
python3 -S scripts/qq_bot.py check --date 2026-11-13
```

---

## 目录结构

```text
todo-sync/
├── SKILL.md                      # Skill 主指令、命令入口与退出码约定
├── assets/
│   └── preview.svg               # 架构预览图
├── references/
│   └── architecture.md           # 整体架构、本地/云端会话差异、机器人安全边界与已知限制
├── scripts/
│   ├── extract_todos.py          # 日报待办抽取、45 天指纹去重与 outbox JSON 生成器
│   └── qq_bot.py                 # QQ 官方机器人 webhook 验签、四道闸门与事件汇总
├── LICENSE
├── README.md
└── README.zh-CN.md
```

---

## 隐私与安全边界

- 所有运行期凭据（`client_secret`、登录态 `state.json`、审计日志与 `todo_state.json`）均仅存于 `~/.chat-access/`，不随仓库分发。
- 公开文档已清理所有个人应用域名与 `sharecode`，部署时请对接你自己的待办写入端。

---

## 系列 Skill 导航

完整合集见 [gleasonzheng-jpg](https://github.com/gleasonzheng-jpg)：

| Skill | 核心功能 | 传送门 |
|---|---|---|
| **prompt-enhancer** | 结构化提示词增强器与确定性自检 | [仓库](https://github.com/gleasonzheng-jpg/prompt-enhancer/blob/main/README.zh-CN.md) · [English](https://github.com/gleasonzheng-jpg/prompt-enhancer) |
| **wechat-video-digest** | 微信公众号视频与长文深度总结沉淀（Obsidian） | [仓库](https://github.com/gleasonzheng-jpg/wechat-video-digest/blob/main/README.zh-CN.md) · [English](https://github.com/gleasonzheng-jpg/wechat-video-digest) |
| **xhs-science-digest** | 小红书科普视频与图文深度核查沉淀（Obsidian） | [仓库](https://github.com/gleasonzheng-jpg/xhs-science-digest/blob/main/README.zh-CN.md) · [English](https://github.com/gleasonzheng-jpg/xhs-science-digest) |
| **chat-digest** | 微信 / QQ 跨平台本地聊天日报与信号提取 | [仓库](https://github.com/gleasonzheng-jpg/chat-digest/blob/main/README.zh-CN.md) · [English](https://github.com/gleasonzheng-jpg/chat-digest) |
| **todo-sync** | 聊天待办自动抽取去重、标准 outbox 与 QQ 官方机器人 | [仓库](./README.zh-CN.md) · [English](./README.md) |

## License

[MIT](./LICENSE)
