# -*- coding: utf-8 -*-
"""用真实浏览器走 B 站网页投稿全流程（分轨过审测试）最终版。

注入 cookie -> 上传 h264 mp4 -> 选系统推荐封面 -> 填表/创作声明 ->
点击立即投稿 -> 监听投稿响应拿 bvid。截图存 output/_bilibili_test/shots/。
"""
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]   # 项目根目录（脚本已移到 tools/bilibili_test/）
BASE = ROOT / "output" / "_bilibili_test"
VIDEO = BASE / "submission_h264.mp4"
SHOT = BASE / "shots"
SHOT.mkdir(parents=True, exist_ok=True)
# cookie 文件不在仓库内，默认放在与项目同级的 bilibili_audio/，可用环境变量 BILI_COOKIE_FILE 覆盖
COOKIE_FILE = Path(os.environ.get(
    "BILI_COOKIE_FILE",
    str(ROOT.parent / "bilibili_audio" / "cookies_netscape.txt"),
))

TITLE = "AI分轨测试-原创合成音频"
DESC = "本视频音频为本地程序合成的原创内容，经AI分轨处理后投稿，不含任何第三方版权素材，仅用于测试投稿流程。"

JS_LEAF_CLICK = """(txt) => {
  const e = [...document.querySelectorAll('*')].find(x =>
    x.children.length === 0 && (x.textContent || '').trim() === txt &&
    x.getBoundingClientRect().width > 0);
  if (!e) return 'NO_VISIBLE:' + txt;
  e.click();
  if (e.parentElement) e.parentElement.click();
  return 'CLICKED:' + e.tagName + ':' + e.className + '|parent=' + e.parentElement.className;
}"""

JS_DUMP_TEXTS = """(kw) => [...document.querySelectorAll('*')]
  .filter(e => e.children.length === 0 && (e.textContent || '').trim().includes(kw))
  .map(e => e.tagName + '|' + (e.className || '') + '|' + (e.textContent || '').trim().slice(0, 40))
  .slice(0, 15)"""


def parse_cookies(path: Path) -> list:
    seen = {}
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < 7 or "bilibili" not in f[0]:
            continue
        domain, flag, pth, secure, exp, name, value = f[:7]
        try:
            e = int(float(exp))
        except Exception:
            e = -1
        # 统一到 .bilibili.com；Netscape 第2列是 includeSubdomains，不是 httpOnly
        # bili_jct 必须非 httpOnly，否则网页 JS 读不到 csrf -> CSRF 校验失败
        seen[name] = {"name": name, "value": value, "domain": ".bilibili.com",
                      "path": "/", "expires": e if e > 0 else -1,
                      "httpOnly": line.startswith("#HttpOnly_"),
                      "secure": secure.upper() == "TRUE"}
    return list(seen.values())


def shot(page, name):
    p = SHOT / f"{name}.png"
    page.screenshot(path=str(p))
    print(f"[截图] {p}")


def main():
    print(f"[1] 载入 {len(parse_cookies(COOKIE_FILE))} 个 cookie")
    add_resp = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(
            viewport={"width": 1440, "height": 900},
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"), locale="zh-CN")
        ctx.add_cookies(parse_cookies(COOKIE_FILE))
        page = ctx.new_page()

        def on_response(resp):
            if resp.request.method == "POST" and any(
                    k in resp.url for k in ("web/add", "archive/add", "/add/v")):
                try:
                    add_resp["body"] = resp.json()
                    add_resp["url"] = resp.url
                except Exception:
                    pass
        page.on("response", on_response)

        print("[2] 打开投稿页")
        page.goto("https://member.bilibili.com/platform/upload/video/frame",
                  wait_until="domcontentloaded", timeout=60000)
        time.sleep(5)
        shot(page, "01_open")
        if "passport" in page.url or "login" in page.url:
            print("[失败] cookie 未被接受"); browser.close(); sys.exit(3)

        print("[3] 上传视频（仅 input[0]）")
        page.locator("input[type='file']").first.set_input_files(str(VIDEO))
        deadline = time.time() + 300
        while time.time() < deadline:
            time.sleep(3)
            if "上传完成" in page.inner_text("body")[:6000]:
                print("[3] 上传完成"); break
        time.sleep(8)  # 等系统推荐封面生成
        shot(page, "02_uploaded")

        print("[3b] 点选系统推荐封面")
        thumbs = page.locator(".img-item-box.img-item-cover")
        print("  推荐封面数:", thumbs.count())
        if thumbs.count() > 0:
            thumbs.nth(min(2, thumbs.count() - 1)).click(timeout=15000)
            time.sleep(2)
            # 可能的裁剪确认弹窗
            for kw in ("确定", "确认", "使用", "完成", "保存"):
                r = page.evaluate(JS_LEAF_CLICK, kw)
                if not str(r).startswith("NO_VISIBLE"):
                    print("  封面弹窗点:", kw, r)
                    break
            time.sleep(2)
        print("  封面状态:", page.evaluate(JS_DUMP_TEXTS, "截帧")[:5])
        shot(page, "03_cover")

        print("[4] 填表")
        page.locator("input[placeholder*='标题']").first.fill(TITLE)
        try:
            page.locator("[contenteditable='true']").first.fill(DESC, timeout=10000)
        except Exception as e:
            print("  简介警告:", e)
        try:
            tb = page.locator("input[placeholder*='回车键']").first
            tb.click(timeout=5000); tb.type("原创", delay=60, timeout=5000)
            page.keyboard.press("Enter")
        except Exception as e:
            print("  标签警告(可忽略):", e)

        print("[4b] 创作声明")
        try:
            dinput = page.locator("input[placeholder*='创作声明']").first
            dinput.click(timeout=10000)  # 真实点击展开
            ph = "OPENED"
        except Exception as e:
            ph = "ERR:" + str(e)[:120]
        print("  展开:", ph)
        time.sleep(1)
        decl = "ERR"
        for kw in ("内容无需标注", "含AI生成内容", "内容为自制"):
            try:
                page.get_by_text(kw, exact=False).first.click(timeout=8000)
                decl = "CLICKED:" + kw
                break
            except Exception:
                continue
        print("  选择:", decl)
        page.keyboard.press("Escape")
        time.sleep(1)
        time.sleep(1)
        val = page.evaluate("""() => [...document.querySelectorAll('[placeholder]')]
          .filter(x => (x.getAttribute('placeholder') || '').includes('创作声明'))
          .map(x => x.value || x.textContent || '').slice(0, 3)""")
        print("  声明值:", val)
        shot(page, "04_filled")

        print("[5] 保持默认可见范围（公开），不触碰")
        print("[6] 提交")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(1)
        btn_state = page.evaluate("""() => {
          const e = [...document.querySelectorAll('*')].find(x =>
            x.children.length === 0 && (x.textContent || '').trim() === '立即投稿');
          if (!e) return 'NO_BTN';
          let p = e; let out = [];
          for (let i = 0; i < 3 && p; i++, p = p.parentElement)
            out.push(p.tagName + '|' + (p.className || '') + '|disabled=' + !!p.disabled);
          return out;
        }""")
        print("  按钮状态:", btn_state)
        try:
            page.get_by_text("立即投稿", exact=True).first.click(timeout=15000)
            res = "REAL_CLICKED"
        except Exception as e:
            res = "REAL_CLICK_ERR:" + str(e)[:150]
        print("  点击:", res)
        time.sleep(4)
        if "body" not in add_resp:
            try:
                page.get_by_text("立即投稿", exact=True).first.click(timeout=10000)
                print("  二次点击立即投稿")
            except Exception:
                pass
        time.sleep(3)
        shot(page, "05_submitted")
        print("  页面校验提示:", page.evaluate(JS_DUMP_TEXTS, "请")[:8])

        # 若出现可见的二次确认弹窗
        for kw in ("确认投稿", "确认发布", "确认", "确定"):
            r = page.evaluate(JS_LEAF_CLICK, kw)
            if not str(r).startswith("NO_VISIBLE"):
                print("  二次确认:", kw, r)
                time.sleep(3)
                break

        deadline = time.time() + 120
        while time.time() < deadline and "body" not in add_resp:
            time.sleep(2)
        shot(page, "06_result")
        print("  当前 URL:", page.url)
        browser.close()

    if "body" in add_resp:
        body = add_resp["body"]; data = body.get("data") or {}
        (BASE / "submit_result.json").write_text(json.dumps(
            {"url": add_resp.get("url"), "body": body}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print("add 响应:", json.dumps(body, ensure_ascii=False)[:600])
        print(f"投稿结果: code={body.get('code')} bvid={data.get('bvid')} aid={data.get('aid')}")
        return 0 if body.get("code") == 0 else 5
    print("[失败] 未捕获投稿响应，看截图 06_result / 05_submitted")
    return 6


if __name__ == "__main__":
    sys.exit(main())
