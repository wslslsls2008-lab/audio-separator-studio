# -*- coding: utf-8 -*-
"""B 站投稿脚本（分轨工具过审测试用，不硬编码任何账号信息）。

用法：
  python bilibili_upload.py <视频路径> --cookies <netscape cookie 文件> \
      --title "..." --desc "..." --tid 194 [--private] [--dry-run] [--watch]

流程：cookie 登录校验 -> 封面上传 -> preupload -> upos(bup) 分片上传并合并
      -> add/v3 提交投稿 -> 查询审核状态（--watch 每 30s 轮询）。
所有失败请求打印完整响应 JSON 便于排查。--dry-run 只输出请求计划、不发任何网络请求。
"""
import argparse
import json
import sys
import time
from pathlib import Path

import requests

NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
COVER_UP_URL = "https://member.bilibili.com/x/vu/web/cover/up"
PREUPLOAD_URL = "https://member.bilibili.com/x/vu/web/add/v3/preupload"
ADD_V3_URL = "https://member.bilibili.com/x/vu/web/add/v3"
ARC_SETTING_URL = "https://member.bilibili.com/x/member/web/arc/setting"
ARCHIVES_URL = "https://member.bilibili.com/x/member/web/archives"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
CHUNK_SIZE = 4 * 1024 * 1024  # bup 协议默认 4MB 分片

# 稿件 state 码（web archives 接口返回值）
STATE_DESC = {
    -30: "转入审核（等待审核）",
    -40: "审核通过（定时发布/已通过）",
    0: "正常（已发布）",
    -1: "审核不通过",
    -2: "审核不通过",
    -4: "审核锁定",
    1: "待审核",
    -100: "用户删除",
}


class UploadError(Exception):
    pass


def parse_netscape_cookies(path: Path) -> dict:
    """读取 netscape 格式 cookie 文件，仅保留 .bilibili.com 主域 cookie。"""
    cookies = {}
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain = parts[0]
        name, value = parts[5], parts[6]
        # 只取主域，避免 .bilibili.cn / .biligame.com 等同名 cookie 覆盖主域值
        if not domain.lower().lstrip(".").endswith("bilibili.com"):
            continue
        cookies.setdefault(name, value)   # 首次出现（主域）优先
    return cookies


def dump_response(label: str, resp: requests.Response):
    """请求失败时打印完整响应（JSON 或原文），便于排查。"""
    print(f"[失败] {label}: HTTP {resp.status_code}", file=sys.stderr)
    try:
        print(json.dumps(resp.json(), ensure_ascii=False, indent=2), file=sys.stderr)
    except Exception:
        print(resp.text, file=sys.stderr)


def check_json(label: str, resp: requests.Response) -> dict:
    """要求 HTTP 200 且 JSON code==0，否则打印完整响应并抛错。"""
    if resp.status_code != 200:
        dump_response(label, resp)
        raise UploadError(f"{label} HTTP {resp.status_code}")
    try:
        j = resp.json()
    except Exception:
        dump_response(label, resp)
        raise UploadError(f"{label} 响应非 JSON")
    if isinstance(j, dict) and "code" in j and j["code"] != 0:
        dump_response(label, resp)
        raise UploadError(f"{label} 业务错误 code={j.get('code')}")
    return j


def op(session, method, url, label, **kwargs) -> requests.Response:
    """统一请求入口：网络异常也打印上下文。"""
    try:
        return session.request(method, url, timeout=120, **kwargs)
    except requests.RequestException as e:
        print(f"[失败] {label}: 网络异常 {e}", file=sys.stderr)
        raise UploadError(str(e))


def verify_login(session) -> dict:
    """a) 登录态校验：code!=0 或 isLogin=false -> 提示 cookie 失效退出。"""
    resp = op(session, "GET", NAV_URL, "登录态校验 nav")
    try:
        j = resp.json()
    except Exception:
        dump_response("登录态校验 nav", resp)
        raise UploadError("nav 响应非 JSON")
    data = j.get("data") or {}
    is_login = bool(data.get("isLogin"))
    print(f"nav: code={j.get('code')} isLogin={is_login}")
    if resp.status_code != 200 or j.get("code") != 0 or not is_login:
        dump_response("登录态校验 nav", resp)
        raise UploadError("cookie 失效，请重新导出")
    return j


def upload_cover(session, cover_path: Path, csrf: str) -> str:
    """b) 封面上传，返回 cover_url。"""
    with open(cover_path, "rb") as f:
        resp = op(session, "POST", COVER_UP_URL, "封面上传",
                  data={"csrf": csrf},
                  files={"file": (cover_path.name, f, "image/png")})
    j = check_json("封面上传", resp)
    url = (j.get("data") or {}).get("url")
    if not url:
        dump_response("封面上传(缺 url)", resp)
        raise UploadError("封面上传响应缺少 data.url")
    print(f"cover_url: {url}")
    return url


def preupload(session, video: Path, csrf: str) -> dict:
    """c-1) 预上传，返回 upos 链接与 upos_uri、auth、biz_id 等。"""
    params = {"filename": video.name, "filesize": video.stat().st_size,
              "profile": "ugcfx/bup", "csrf": csrf}
    j = check_json("预上传 preupload",
                   op(session, "GET", PREUPLOAD_URL, "预上传 preupload", params=params))
    data = j.get("data") or {}
    print("preupload data: " + json.dumps(data, ensure_ascii=False))
    return data


def upos_upload(session, pre: dict, video: Path) -> str:
    """c-2) 标准 bup 协议：?uploads 拿 upload_id -> 4MB PUT 分片 -> POST 合并。

    返回 add/v3 所需的 filename（upos_uri 末段）。
    """
    uri = pre.get("upos_uri") or ""
    if not uri:
        raise UploadError("preupload 未返回 upos_uri")
    endpoint = pre.get("endpoint") or (pre.get("endpoints") or [None])[0]
    if not endpoint:
        raise UploadError("preupload 未返回 upos endpoint")
    upos_url = f"https://{endpoint}/{uri.replace('upos://', '').lstrip('/')}"
    auth = pre.get("auth") or ""
    biz_id = pre.get("biz_id")
    chunk_size = int(pre.get("chunk_size") or CHUNK_SIZE)
    filename = uri.replace("upos://", "").split("/")[-1].split("?")[0]
    auth_headers = {"X-Upos-Auth": auth}
    print(f"upos_url: {upos_url}")

    # 1. 初始化：GET ?uploads&output=json -> upload_id
    resp = op(session, "GET", upos_url, "upos 初始化 uploads",
              params={"uploads": "", "output": "json"}, headers=auth_headers)
    j = check_json("upos 初始化 uploads", resp)
    upload_id = j.get("upload_id")
    if not upload_id:
        dump_response("upos 初始化(缺 upload_id)", resp)
        raise UploadError("upos 初始化未返回 upload_id")
    print(f"upload_id: {upload_id}")

    # 2. 分片上传：4MB PUT ?partNumber=x&upload_id=xx
    size = video.stat().st_size
    total = max(1, (size + chunk_size - 1) // chunk_size)
    parts = []
    with open(video, "rb") as f:
        for i in range(total):
            chunk = f.read(chunk_size)
            start = i * chunk_size
            end = start + len(chunk) - 1
            params = {"partNumber": i + 1, "uploadId": upload_id,
                      "chunk": i, "chunks": total, "size": len(chunk),
                      "start": start, "end": end, "total": size,
                      "output": "json"}
            resp = op(session, "PUT", upos_url, f"upos 分片 {i+1}/{total}",
                      params=params, data=chunk,
                      headers={**auth_headers, "Content-Type": "application/octet-stream"})
            if resp.status_code != 200:
                dump_response(f"upos 分片 {i+1}/{total}", resp)
                raise UploadError(f"分片 {i+1} 上传失败")
            parts.append({"partNumber": i + 1, "eTag": resp.headers.get("ETag", "etag")})
            print(f"  分片 {i+1}/{total} 上传完成 ({len(chunk)} bytes)")

    # 3. 合并：POST ?output=json&name=..&profile=ugcfx/bup&upload_id=..&biz_id=..
    params = {"output": "json", "name": filename, "profile": "ugcfx/bup",
              "uploadId": upload_id, "biz_id": biz_id}
    resp = op(session, "POST", upos_url, "upos 合并", params=params,
              json={"parts": parts}, headers=auth_headers)
    if resp.status_code != 200:
        dump_response("upos 合并", resp)
        raise UploadError("upos 合并失败")
    print("upos 合并响应: " + json.dumps(resp.json(), ensure_ascii=False))
    return filename


def submit(session, args, cover_url: str, filename: str):
    """d) 提交投稿 add/v3，返回 data（含 aid/bvid）。"""
    body = {
        "copyright": 1,                 # 自制
        "source": "",
        "title": args.title,
        "tid": args.tid,
        "cover": cover_url,
        "desc": args.desc,
        "tag": "分轨,测试,原创",
        "no_reprint": 1,
        "csrf": args.csrf,
        "filename": filename,
        "videos": [{"filename": filename, "title": args.title, "desc": ""}],
    }
    if args.private:
        # 尽力附上“仅自己可见”参数（v3 是否有该字段以实际接口为准，成功后另行尝试 arc/setting）
        body["is_only_self"] = 1
    print("add/v3 body: " + json.dumps({k: v for k, v in body.items() if k != "csrf"},
                                       ensure_ascii=False))
    j = check_json("提交投稿 add/v3",
                   op(session, "POST", ADD_V3_URL, "提交投稿 add/v3", json=body))
    data = j.get("data") or {}
    print(f"投稿提交成功: aid={data.get('aid')} bvid={data.get('bvid')}")
    return data


def try_private_setting(session, args, aid):
    """e-附) --private：v3 无公开保证的字段，成功后尽力调 arc/setting；失败如实回报局限。"""
    if not args.private:
        return
    if not aid:
        print("[警告] --private: 未拿到 aid，无法调用 arc/setting；请投稿后在创作中心手动设为仅自己可见")
        return
    resp = op(session, "POST", ARC_SETTING_URL, "仅自己可见 arc/setting",
              data={"aid": aid, "csrf": args.csrf, "is_only_self": 1})
    if resp.status_code != 200:
        dump_response("仅自己可见 arc/setting", resp)
    else:
        print("arc/setting 响应: " + json.dumps(resp.json(), ensure_ascii=False))
    print("[提示] add/v3 的“仅自己可见”字段与 arc/setting 均未获 B 站公开文档确认，"
          "若在响应中看到 code!=0，请在创作中心手动把稿件设为仅自己可见。")


def query_state(session, args, bvid: str, title: str):
    """e) 查询审核状态：按 bvid/标题匹配，打印 state 码与含义。"""
    params = {"status": "all", "pn": 1, "ps": 20}
    resp = op(session, "GET", ARCHIVES_URL, "审核状态查询 archives", params=params)
    j = check_json("审核状态查询 archives", resp)
    data = j.get("data") or {}
    audits = data.get("arc_audits") or data.get("list") or []
    matched = None
    for item in audits:
        arc = item.get("Archive") or item
        if (bvid and arc.get("bvid") == bvid) or arc.get("title") == title:
            matched = arc
            break
    if matched is None:
        print("[提示] 未在 archives 中按 bvid/标题匹配到新稿件（可能有延迟），完整响应：")
        print(json.dumps(j, ensure_ascii=False, indent=2))
        return None
    state = matched.get("state")
    desc = matched.get("state_desc") or STATE_DESC.get(state, "未知状态")
    print(f"稿件状态: bvid={matched.get('bvid')} state={state} ({desc})")
    return state


def print_plan(args, cookies: dict, cover: Path, video: Path):
    """--dry-run：输出将要执行的请求计划，不发任何网络请求。"""
    size = video.stat().st_size
    chunks = max(1, (size + CHUNK_SIZE - 1) // CHUNK_SIZE)
    plan = [
        ("a 登录校验", "GET", NAV_URL, "cookie header 携带 "
         f"{len(cookies)} 个 .bilibili.com cookie；code!=0 或 isLogin=false -> 提示 cookie 失效退出"),
        ("b 封面上传", "POST", COVER_UP_URL,
         f"multipart file=@{cover.name} + csrf=<cookie bili_jct> -> data.url"),
        ("c-1 预上传", "GET", PREUPLOAD_URL,
         f"filename={video.name}&filesize={size}&profile=ugcfx/bup -> upos_uri/auth/endpoint/biz_id"),
        ("c-2 upos 初始化", "GET", "https://<endpoint>/<upos_uri>",
         "?uploads&output=json + X-Upos-Auth -> upload_id"),
        ("c-3 分片上传", "PUT", "https://<endpoint>/<upos_uri>",
         f"共 {chunks} 片，每片 {CHUNK_SIZE} bytes；?partNumber=x&upload_id=xx&chunk=..&chunks=..&start=..&end=.."),
        ("c-4 合并", "POST", "https://<endpoint>/<upos_uri>",
         "?output=json&name=<filename>&profile=ugcfx/bup&upload_id=..&biz_id=.. + parts JSON"),
        ("d 提交投稿", "POST", ADD_V3_URL,
         f"JSON: cover/title/filename/desc/tags=分轨,测试,原创/tid={args.tid}/copyright=1/"
         f"source=''/no_reprint=1/csrf" + (" + is_only_self=1(--private)" if args.private else "")),
        ("e 状态查询", "GET", ARCHIVES_URL,
         "status=all，按 bvid/标题匹配打印 state" +
         ("，--watch 每 30s 轮询" if args.watch else "")),
    ]
    print("=== dry-run 请求计划（不会发送任何请求）===")
    for step, method, url, note in plan:
        print(f"[{step}] {method} {url}\n    {note}")
    if args.private:
        print("[d-附] POST " + ARC_SETTING_URL + "  尽力设置仅自己可见；失败如实回报局限")
    print(f"cookie 文件: {args.cookies}（bili_jct 存在: {'bili_jct' in cookies}）")
    print(f"视频: {video} ({size} bytes)  封面: {cover}")


def main():
    p = argparse.ArgumentParser(description="B 站投稿（分轨过审测试）")
    p.add_argument("video", help="视频文件路径")
    p.add_argument("--cookies", required=True, help="netscape 格式 cookie 文件")
    p.add_argument("--title", default="AI 分轨测试 · 原创合成音频")
    p.add_argument("--desc", default="本音频由程序合成，无版权来源，用于分轨工具过审测试。")
    p.add_argument("--tid", type=int, default=194, help="分区 id（默认 194）")
    p.add_argument("--private", action="store_true", help="尽力设置仅自己可见")
    p.add_argument("--dry-run", action="store_true", help="只输出请求计划，不发请求")
    p.add_argument("--watch", action="store_true", help="每 30s 轮询审核状态直到变化")
    p.add_argument("--watch-timeout", type=int, default=600, help="轮询超时秒数，默认 600")
    p.add_argument("--cover", default=None, help="封面 png，默认与视频同目录 cover.png")
    args = p.parse_args()

    video = Path(args.video).resolve()
    cookies_path = Path(args.cookies).resolve()
    cover = Path(args.cover).resolve() if args.cover else video.with_name("cover.png")
    if not video.is_file():
        print(f"视频不存在: {video}", file=sys.stderr)
        sys.exit(2)
    if not cookies_path.is_file():
        print(f"cookie 文件不存在: {cookies_path}", file=sys.stderr)
        sys.exit(2)
    if not cover.is_file():
        print(f"封面不存在: {cover}", file=sys.stderr)
        sys.exit(2)
    cookies = parse_netscape_cookies(cookies_path)
    if not cookies:
        print("cookie 文件中没有 .bilibili.com 域的 cookie，请重新导出", file=sys.stderr)
        sys.exit(2)
    csrf = cookies.get("bili_jct", "")
    args.csrf = csrf
    if not csrf:
        print("[警告] cookie 中缺少 bili_jct，csrf 相关请求可能失败", file=sys.stderr)

    if args.dry_run:
        print_plan(args, cookies, cover, video)
        return

    cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
    session = requests.Session()
    session.headers.update({
        "Cookie": cookie_header,
        "User-Agent": UA,
        "Referer": "https://member.bilibili.com/platform/upload/video/frame",
        "Origin": "https://member.bilibili.com",
    })

    try:
        # a) 登录校验（失效即退出）
        verify_login(session)
        # b) 封面上传（失败不阻断：B 站支持无封面投稿，会自动截帧）
        try:
            cover_url = upload_cover(session, cover, csrf)
        except UploadError as e:
            print(f"[警告] 封面上传失败（{e}），改为无封面投稿（B 站将自动截帧）")
            cover_url = ""
        # c) 预上传 + upos 分片上传
        pre = preupload(session, video, csrf)
        filename = upos_upload(session, pre, video)
        # d) 提交投稿
        data = submit(session, args, cover_url, filename)
        try_private_setting(session, args, data.get("aid"))
        # e) 审核状态查询 / 轮询
        bvid = data.get("bvid") or ""
        first = query_state(session, args, bvid, args.title)
        if args.watch:
            deadline = time.time() + args.watch_timeout
            while time.time() < deadline:
                time.sleep(30)
                cur = query_state(session, args, bvid, args.title)
                if cur is not None and first is not None and cur != first:
                    print("状态发生变化，停止轮询")
                    break
            else:
                print("轮询超时，状态未变化")
    except UploadError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
