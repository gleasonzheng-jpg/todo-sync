"""从 chat-digest 的日报里抽取「可执行待办」，产出待写入的 payload。

设计原则
--------
1. 只做「筛选 + 收敛成一句标题」，不做主观发挥——宁可少推一条，也不推噪音。
2. 去重靠稳定指纹（平台+会话+正文前 20 字），跨天不重复写入。
3. 过期的不推（待办应用里堆历史只会让人放弃使用），除非显式 --include-expired。

用法：
    python3 extract_todos.py --date 2026-11-13
    python3 extract_todos.py --date 2026-11-13 --dry-run
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta

HOME = os.path.expanduser("~")
DIGEST_DIR = os.path.join(HOME, "Documents", "每日消息汇总")
STATE_PATH = os.path.join(HOME, ".chat-access", "todo_state.json")
OUTBOX = os.path.join(HOME, ".chat-access", "outbox")

HARD_WORDS = ["截止", "报名", "提交", "招募", "缴费", "选课", "考试", "作业",
              "收集", "填写", "评审", "答辩", "公示", "领取", "面试", "统计"]
PROMO = re.compile(r"小程序|接龙|会员|赠券|优惠|满\s*\d+|集单|秒杀|直播间|礼遇|双十?一|折扣|抽奖|拼团")

EMOJI = re.compile("[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f\u200d]+")
MD_NOISE = re.compile(r"\[(链接|链接/文件|图片|文件|微信红包|小程序|表情|语音)[^\]]*\]")
URL = re.compile(r"https?://\S+")
SPACES = re.compile(r"\s+")
# 单聊里出现这些词多半是转发/营销，不是本人待办
BROADCAST = ["招募", "报名中", "火热报名", "联赛", "赛事报名", "招生", "加盟"]

# 微信系统提示：里面常含昵称（如「26统计」），会误命中 HARD_WORDS，必须整条丢掉
SYSTEM_NOISE = re.compile(r"拍了拍|撤回了一条消息|加入了群聊|修改群名为|领取了.{0,6}红包|"
                          r"邀请.{0,10}加入了群聊|以上是打招呼的内容|开启了朋友验证")

CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}


def clean(text: str) -> str:
    t = MD_NOISE.sub(" ", text or "")
    t = URL.sub(" ", t)
    t = EMOJI.sub(" ", t)
    t = re.sub(r"^\[?\d{4}-\d{2}-\d{2}[^\]]*\]?\s*", "", t)
    t = re.sub(r"↳\s*回复[^:：]*[:：]", " ", t)
    return SPACES.sub(" ", t).strip()


def parse_due(text: str, base: date) -> str:
    """从中文文本里抠出截止日期，返回 'MM-DD HH:MM' / 'MM-DD' / ''。"""
    t = text or ""
    hm = ""
    mh = re.search(r"(\d{1,2})[:：](\d{2})", t)
    if mh:
        hm = f" {int(mh.group(1)):02d}:{mh.group(2)}"
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?", t)
    if m:
        return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}{hm}"
    m = re.search(r"(?<!\d)(\d{1,2})\s*[./-]\s*(\d{1,2})(?!\d)", t)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{mo:02d}-{d:02d}{hm}"
    for kw, delta in (("今天", 0), ("今晚", 0), ("明天", 1), ("明日", 1), ("后天", 2)):
        if kw in t:
            d = base + timedelta(days=delta)
            return f"{d.month:02d}-{d.day:02d}{hm}"
    m = re.search(r"(?:本周|这周|周)([一二三四五六日天])", t)
    if m:
        target = CN_NUM[m.group(1)]
        d = base + timedelta(days=(target - base.isoweekday()) % 7)
        return f"{d.month:02d}-{d.day:02d}{hm}"
    if hm:
        return ""
    return ""


def due_passed(due: str, today: date) -> bool:
    if not due:
        return False
    m = re.match(r"(\d{2})-(\d{2})", due)
    if not m:
        return False
    mo, d = int(m.group(1)), int(m.group(2))
    year = today.year + (1 if mo < today.month - 6 else 0)
    try:
        return date(year, mo, d) < today
    except ValueError:
        return False


def short_title(text: str, limit: int = 42) -> str:
    t = clean(text)
    t = re.sub(r"^(@所有人|@全体成员|【?群公告】?)\s*", "", t)
    t = re.sub(r"^【([^】]{1,20})】", r"\1：", t)
    parts = [p.strip(" -—·:：") for p in re.split(r"[。；;\n]", t) if p.strip()]
    if not parts:
        return ""
    # 优先取含硬信号词的那一句，避免抓到「同学们好」这类开场白
    pick = next((p for p in parts if any(w in p for w in HARD_WORDS)), parts[0])
    if len(pick) > limit:
        pick = pick[:limit].rstrip() + "…"
    return pick


def fingerprint(item: dict) -> str:
    base = f"{item['platform']}|{item['chat']}|{clean(item['text'])[:20]}"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"entries": {}}


def save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    cutoff = (datetime.now() - timedelta(days=45)).strftime("%Y-%m-%d")
    state["entries"] = {k: v for k, v in state["entries"].items()
                        if v.get("synced_at", "") >= cutoff}
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def extract(date_str: str, include_expired: bool = False) -> dict:
    src = os.path.join(DIGEST_DIR, f"{date_str}.json")
    if not os.path.exists(src):
        raise SystemExit(f"找不到日报数据：{src}（请先运行 chat-digest 的 run_daily.py）")
    with open(src, encoding="utf-8") as f:
        report = json.load(f)

    base = datetime.strptime(date_str, "%Y-%m-%d").date()
    today = date.today()
    state = load_state()
    seen = state["entries"]

    picked, skipped = [], []
    batch_fp = set()  # 同一次抽取内部的去重；seen 只记历史，同一批两条相同正文会重复入列
    for h in report.get("highlights", []):
        text = h.get("text", "")
        is_group = bool(h.get("is_group"))
        if SYSTEM_NOISE.search(text):
            skipped.append({"reason": "system", "text": short_title(text)})
            continue
        if PROMO.search(text):
            skipped.append({"reason": "promo", "text": short_title(text)})
            continue
        hit = [w for w in HARD_WORDS if w in text]
        due = parse_due(h.get("deadline") or text, base)
        # 单聊里的「招募/报名中/联赛」多是转发营销，不是本人待办
        if not is_group:
            if any(b in text for b in BROADCAST):
                skipped.append({"reason": "broadcast", "text": short_title(text)})
                continue
            if not due or not (set(hit) & {"截止", "提交", "缴费", "作业", "考试", "收集", "填写"}):
                skipped.append({"reason": "casual", "text": short_title(text)})
                continue
        if not hit and not due:
            skipped.append({"reason": "weak", "text": short_title(text)})
            continue
        if due_passed(due, today) and not include_expired:
            skipped.append({"reason": "expired", "text": short_title(text), "due": due})
            continue

        core = short_title(text)
        if len(core) < 8:
            skipped.append({"reason": "too_short", "text": core})
            continue

        item = {
            "platform": h.get("platform", ""),
            "chat": h.get("chat", ""),
            "core": core,
            "due": due,
            "signals": hit[:3],
            "link": h.get("link", ""),
            "src_time": h.get("time", ""),
            "digest_date": date_str,
        }
        fp = fingerprint({"platform": item["platform"], "chat": item["chat"], "text": text})
        if fp in seen or fp in batch_fp:
            skipped.append({"reason": "duplicate", "text": item["core"]})
            continue
        batch_fp.add(fp)
        item["fp"] = fp
        picked.append(item)

    # 标题里带上来源与截止，因为目标应用只有 title 一个字段
    for it in picked:
        tag = "群" if report and any(c["chat"] == it["chat"] and c["is_group"]
                                     for c in report.get("by_chat", [])) else "聊"
        head = f"[{it['platform']}·{tag}]"
        tail = f"（截止 {it['due']}）" if it["due"] else ""
        it["title"] = f"{head}{it['core']}{tail}"[:120]
        it["day_key"] = date.today().strftime("%Y-%m-%d")

    return {"date": date_str, "todos": picked, "skipped": skipped,
            "state": state}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=(date.today() - timedelta(days=1)).strftime("%Y-%m-%d"))
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写 outbox、不更新去重状态")
    ap.add_argument("--include-expired", action="store_true")
    args = ap.parse_args()

    res = extract(args.date, args.include_expired)
    print(f"[extract] {args.date}：待办 {len(res['todos'])} 条，过滤 {len(res['skipped'])} 条")
    for t in res["todos"]:
        print(f"  + {t['title']}")
    for s in res["skipped"][:10]:
        print(f"  - ({s['reason']}) {s['text'][:50]}")

    if args.dry_run:
        return 0

    os.makedirs(OUTBOX, exist_ok=True)
    out = os.path.join(OUTBOX, f"{args.date}-todos.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"date": args.date, "todos": res["todos"]}, f, ensure_ascii=False, indent=1)

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for t in res["todos"]:
        res["state"]["entries"][t["fp"]] = {"title": t["title"], "synced_at": now,
                                            "digest_date": args.date}
    save_state(res["state"])
    print(f"[extract] payload -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
