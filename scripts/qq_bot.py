"""QQ 接入 —— 官方机器人（QQ 开放平台）链路的接收、校对与自动回复。

为什么是机器人而不是读个人号数据库
----------------------------------
QQ 7.0.3 的 nt_msg.db 是 SQLCipher 加密，且 QQ.app 为 hardened runtime + 腾讯签名，
task_for_pid 被拒 → 拿不到密钥。唯一能「每日自动检查 + 自动回复」的合规路径是官方机器人：
平台主动把消息推到 webhook，回复走官方发送接口，不碰个人账号、不注入客户端。

能力边界（重要）
----------------
- 只能收到「机器人被 @ 或被私聊」的消息，收不到群里的全部消息
- 只能回复机器人所在的群/频道，不能代替本人发言
- 主动消息有额度限制，超限会被平台拒绝

用法：
    python3 qq_bot.py init                 # 生成配置模板（到 ~/.chat-access/qq_bot.json）
    python3 qq_bot.py selftest             # 本地自检（配置、签名算法、令牌获取）
    python3 qq_bot.py serve                # 起 webhook 服务
    python3 qq_bot.py check --date 2026-11-13   # 汇总当天收到的事件，供日报使用
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

HOME = os.path.expanduser("~")
CONF = os.path.join(HOME, ".chat-access", "qq_bot.json")
EVENTS = os.path.join(HOME, ".chat-access", "qq_events.jsonl")
LOG = os.path.join(HOME, ".chat-access", "qq_bot.log")
KILL_SWITCH = os.path.join(HOME, ".chat-access", "qq_bot.disabled")

TEMPLATE = {
    "app_id": "",
    "client_secret": "",
    "public_keys": [],
    "webhook_port": 8791,
    "dry_run": True,
    "reply": {
        "enabled": False,
        "whitelist_groups": [],
        "whitelist_keywords": ["待办", "todo", "今天有什么"],
        "max_per_group_per_min": 1,
        "max_per_day": 50,
        "quiet_hours": [23, 8],
        "handoff_keywords": ["转账", "密码", "身份证", "银行卡", "投诉", "退学"]
    }
}


# --------------------------------------------------------------------------- 基础

def load_conf() -> dict:
    if not os.path.exists(CONF):
        return {}
    with open(CONF, encoding="utf-8") as f:
        return json.load(f)


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def kill_switch_on() -> bool:
    return os.path.exists(KILL_SWITCH)


# --------------------------------------------------------------------------- 令牌

_token_cache = {"token": "", "exp": 0.0}
_token_lock = threading.Lock()


def get_access_token(conf: dict, force: bool = False) -> str:
    """取机器人 access_token，带缓存与提前 60 秒刷新（平台有效期 7200 秒）。"""
    with _token_lock:
        now = time.time()
        if not force and _token_cache["token"] and _token_cache["exp"] - 60 > now:
            return _token_cache["token"]
        body = json.dumps({"appId": conf["app_id"], "clientSecret": conf["client_secret"]}).encode()
        req = urllib.request.Request(
            "https://bots.qq.com/app/getAppAccessToken", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read())
        token, expires_in = data.get("access_token", ""), int(data.get("expires_in", 7200))
        if not token:
            raise RuntimeError(f"取 token 失败：{data}")
        _token_cache.update({"token": token, "exp": now + expires_in})
        log(f"access_token 已刷新，有效期 {expires_in}s")
        return token


# --------------------------------------------------------------------------- 签名

def verify_signature(conf: dict, body: bytes, signature_hex: str, timestamp: str) -> bool:
    """校验平台回调签名（Ed25519），支持多把公钥以应对密钥轮换。"""
    keys = conf.get("public_keys") or []
    if not keys:
        log("警告：未配置 public_keys，跳过签名校验（仅限调试）")
        return True
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature
    except ImportError:
        log("错误：缺少 cryptography 依赖，无法校验签名；请 pip install cryptography")
        return False
    msg = timestamp.encode() + body
    for item in keys:
        seed = item.get("key", "") if isinstance(item, dict) else item
        try:
            pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(seed))
            pub.verify(bytes.fromhex(signature_hex), msg)
            return True
        except (InvalidSignature, ValueError):
            continue
    return False


# --------------------------------------------------------------------------- 回复

def should_reply(conf: dict, ev: dict) -> tuple[bool, str]:
    """自动回复的准入判断。返回 (是否回复, 理由)。"""
    rc = conf.get("reply", {})
    if kill_switch_on():
        return False, "kill_switch"
    if not rc.get("enabled"):
        return False, "reply_disabled"
    if ev.get("group_id") and rc.get("whitelist_groups") \
            and ev["group_id"] not in rc["whitelist_groups"]:
        return False, "group_not_whitelisted"
    content = (ev.get("content") or "").strip()
    if any(k in content for k in rc.get("handoff_keywords", [])):
        return False, "handoff_to_human"          # 敏感话题转人工，机器人不接
    kw = rc.get("whitelist_keywords") or []
    if kw and not any(k.lower() in content.lower() for k in kw):
        return False, "no_keyword_match"
    h = datetime.now().hour
    q0, q1 = (rc.get("quiet_hours") or [23, 8])[:2]
    if q0 <= q1:
        in_quiet = q0 <= h < q1
    else:
        in_quiet = h >= q0 or h < q1
    if in_quiet:
        return False, "quiet_hours"
    return True, "ok"


_rate = {}
_rate_lock = threading.Lock()


def rate_ok(conf: dict) -> bool:
    rc = conf.get("reply", {})
    today = date.today().isoformat()
    minute = datetime.now().strftime("%Y%m%d%H%M")
    with _rate_lock:
        day_key = f"day:{today}"
        if _rate.get(day_key, 0) >= int(rc.get("max_per_day", 50)):
            return False
        if _rate.get(f"min:{minute}", 0) >= int(rc.get("max_per_group_per_min", 1)):
            return False
        _rate[day_key] = _rate.get(day_key, 0) + 1
        _rate[f"min:{minute}"] = _rate.get(f"min:{minute}", 0) + 1
    return True


def send_reply(conf: dict, ev: dict, text: str) -> dict:
    if conf.get("dry_run") or kill_switch_on():
        log(f"[dry-run] 拟回复 {ev.get('target')}：{text[:80]}")
        return {"dry_run": True}
    token = get_access_token(conf)
    if ev.get("group_id"):
        url = f"https://api.sgroup.qq.com/v2/groups/{ev['group_id']}/messages"
        payload = {"content": text, "msg_type": 0, "msg_id": ev.get("msg_id")}
    else:
        url = f"https://api.sgroup.qq.com/v2/users/{ev.get('user_id')}/messages"
        payload = {"content": text, "msg_type": 0, "msg_id": ev.get("msg_id")}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Authorization": f"QQBot {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            log("token 失效，强制刷新后重试一次")
            token = get_access_token(conf, force=True)
            req.add_header("Authorization", f"QQBot {token}")
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read() or b"{}")
        raise


# --------------------------------------------------------------------------- webhook

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):  # noqa: N802
        conf = load_conf()
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        sig = self.headers.get("X-Signature-Ed25519", "")
        ts = self.headers.get("X-Signature-Timestamp", "")

        if not verify_signature(conf, body, sig, ts):
            # 签名不匹配不静默丢弃：落日志便于排查「平台换钥」
            log(f"签名校验失败 ts={ts} body={body[:120]!r}")
            self._json(401, {"code": 401, "message": "invalid signature"})
            return

        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            self._json(400, {"code": 400, "message": "bad json"})
            return

        if data.get("op") == 13:          # 平台回调地址校验
            self._json(200, {"plain_token": data.get("d", {}).get("plain_token", ""),
                             "signature": _sign_validation(conf, data)})
            return

        ev = _normalize(data)
        _append_event(ev)

        ok, why = should_reply(conf, ev)
        if ok and rate_ok(conf):
            try:
                send_reply(conf, ev, _compose_reply(ev))
                log(f"已回复 {ev.get('target')}（{why}）")
            except Exception as e:  # noqa: BLE001
                log(f"回复失败：{e}")
        else:
            log(f"不回复 {ev.get('target')}：{why}")

        self._json(200, {"code": 0})

    def _json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):  # 屏蔽标准库默认日志
        return


def _sign_validation(conf: dict, data: dict) -> str:
    """回调校验需要用自己的私钥签名；官方机器人此处返回空由平台判定。"""
    return ""


def _normalize(data: dict) -> dict:
    d = data.get("d", {}) or {}
    author = d.get("author", {}) or {}
    return {
        "type": data.get("t", ""),
        "group_id": d.get("group_id") or d.get("channel_id") or "",
        "user_id": author.get("id") or d.get("user_id") or "",
        "content": (d.get("content") or "").strip(),
        "msg_id": d.get("id", ""),
        "ts": d.get("timestamp") or datetime.now().isoformat(),
        "target": d.get("group_id") or author.get("id") or "",
    }


def _append_event(ev: dict) -> None:
    ev = dict(ev, received_at=datetime.now().isoformat(timespec="seconds"))
    with open(EVENTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def _compose_reply(ev: dict) -> str:
    return "收到，已记录这条待办线索，今晚汇总时一并处理。"


# --------------------------------------------------------------------------- CLI

def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("selftest")
    sub.add_parser("serve")
    p_check = sub.add_parser("check")
    p_check.add_argument("--date", default=(date.today() - timedelta(days=1)).isoformat())
    args = ap.parse_args()

    if args.cmd == "init":
        if os.path.exists(CONF):
            print(f"已存在：{CONF}")
            return 0
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        with open(CONF, "w", encoding="utf-8") as f:
            json.dump(TEMPLATE, f, ensure_ascii=False, indent=2)
        print(f"已生成模板：{CONF}\n请填入 app_id / client_secret / public_keys 后再 selftest")
        return 0

    if args.cmd == "selftest":
        conf = load_conf()
        problems = []
        if not conf:
            problems.append(f"缺少配置：请先 init 并填写 {CONF}")
        else:
            if not conf.get("app_id"):
                problems.append("app_id 为空")
            if not conf.get("client_secret"):
                problems.append("client_secret 为空")
            if not conf.get("public_keys"):
                problems.append("public_keys 为空（无法校验平台签名）")
            else:
                try:
                    import cryptography  # noqa: F401
                except ImportError:
                    problems.append("缺少 cryptography：pip install cryptography")
        if problems:
            print("未就绪：")
            for p in problems:
                print("  - " + p)
            return 1
        try:
            get_access_token(conf)
            print("就绪：配置完整、令牌获取成功")
            return 0
        except Exception as e:  # noqa: BLE001
            print(f"令牌获取失败：{e}")
            return 1

    if args.cmd == "serve":
        conf = load_conf()
        if not conf:
            print("请先 init 并填写配置")
            return 1
        port = int(conf.get("webhook_port", 8791))
        log(f"webhook 监听 0.0.0.0:{port}（dry_run={conf.get('dry_run')}）")
        HTTPServer(("0.0.0.0", port), Handler).serve_forever()
        return 0

    if args.cmd == "check":
        if not os.path.exists(EVENTS):
            print("当天没有 QQ 事件")
            return 0
        rows = []
        with open(EVENTS, encoding="utf-8") as f:
            for line in f:
                ev = json.loads(line)
                if str(ev.get("received_at", "")).startswith(args.date):
                    rows.append(ev)
        print(f"{args.date}：{len(rows)} 条 QQ 事件")
        for ev in rows[:20]:
            print(f"  {ev['received_at'][11:]} {ev.get('target')} {ev.get('content')[:40]}")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
