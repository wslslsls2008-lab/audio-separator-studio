# -*- coding: utf-8 -*-
"""查询 B 站稿件审核状态，结果写入 review_status.json（UTF-8）。

用法: python check_review.py [bvid]
"""
import json
import os
import sys
from pathlib import Path
import requests

# 脚本已移到 tools/bilibili_test/，同目录的 bilibili_upload 仍在，直接按相对路径引入
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bilibili_upload import parse_netscape_cookies, UA

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "output" / "_bilibili_test"
BASE.mkdir(parents=True, exist_ok=True)
COOKIES = Path(os.environ.get(
    "BILI_COOKIE_FILE",
    str(ROOT.parent / "bilibili_audio" / "cookies_netscape.txt"),
))
TARGET = sys.argv[1] if len(sys.argv) > 1 else "BV1UqyUz7Eeo"

STATE = {0: "审核中/待审", -30: "审核中(转码排队)", -40: "审核通过待发布",
         1: "已通过/公开", -100: "未通过/被驳回", -2: "稿件被退回"}

c = parse_netscape_cookies(COOKIES)
h = {"Cookie": "; ".join(f"{k}={v}" for k, v in c.items()),
     "User-Agent": UA, "Referer": "https://member.bilibili.com/platform/home"}
r = requests.get("https://member.bilibili.com/x/web/archives?status=all&pn=1&ps=20",
                 headers=h, timeout=20)
j = r.json()
found = None
for a in ((j.get("data") or {}).get("arc_audits") or []):
    arc = a.get("Archive") or {}
    if arc.get("bvid") == TARGET:
        found = {
            "bvid": arc.get("bvid"), "aid": arc.get("aid"),
            "title": arc.get("title"),
            "state": arc.get("state"),
            "state_meaning": STATE.get(arc.get("state"), str(arc.get("state_desc"))),
            "state_desc": arc.get("state_desc"),
            "state_descv3": arc.get("state_descv3"),
            "reject_reason": arc.get("reject_reason"),
            "ctime": arc.get("ctime"), "ptime": arc.get("ptime"),
            "url": f"https://www.bilibili.com/video/{arc.get('bvid')}",
            "studio": "https://member.bilibili.com/platform/content-manage",
        }
        break
out = {"found": bool(found), "target": TARGET, "archives_count":
       len(((j.get("data") or {}).get("arc_audits") or [])), "item": found}
(BASE / "review_status.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print("written:", BASE / "review_status.json")
