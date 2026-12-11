#!/usr/bin/env python3
"""豆码雷达巡检：多源聚合小豆邀请码 -> codes.json

数据源（全部公开）：
  A. good1uck/xiaodou-codes 的 codes.json（上游巡检站，约 5 分钟更新）
  B. CCCcccxxxrrr/xiaodou-codes 的 codes.json（多平台补充，字段不同，做映射）
  C. 自有 X 搜索（twitterapi 连接器，可选；失败/限额时跳过，不阻断 A/B）
  E. paipiange/xiaodou-codes 的 codes.json（公开码池，仍在更新；顶层是 dict，码在 codes 键下）
  F. Jimeng 公开数据 feed（官方接口校验过 status 与 expire_at，用于给现有码池做质量校正；码在 codes 键下，snake_case 字段）
  G. 豆小助 douxiaozhu.app（内嵌结构化数据，X 平台邀请码；失败/无匹配时跳过，不阻断其余源）
  官方校验：豆包官方接口 POST 校验入池码（缓存 24h、每轮最多请求 40 次），剔除假码与已过期码；不确定的保留原码

规则（对齐社区站通行口径）：
  - 码必须是 6 位字母数字、字母与数字都要有；全字母英文词（OPENAI/PRINTF 等）剔除
  - 状态按原帖回复数推断：0 回复 = maybe_available，否则 maybe_used
  - 同码去重，保留信息更全/更新的一条；新码在前（按发帖时间倒序）
  - 已过期（expires 已过）的不收录；confirmed_used 不收录
  - 只留 7 天内新码：发帖时间距今超过 7 天的不收录（与首页定位句一致，2026-12-11 起由 24 小时放宽）
"""
import json, os, re, subprocess, sys, time, urllib.request
from datetime import datetime, timezone, timedelta

BJ = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = HERE + "/codes.json"
DENY = {"OPENAI", "CLOUDX", "GOOGLE", "GEMINI", "CURSOR", "CLAUDE", "GROKAI",
        "PRINTF", "OUTPUT", "STRING", "RETURN", "IMPORT", "SELECT", "INSERT"}

def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 xiaodou-radar"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def proxy_opener(timeout=25):
    """代理感知 opener：读 HTTPS_PROXY/https_proxy，有则走代理，无则直连。"""
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": proxy, "http": proxy})), proxy
    return urllib.request.build_opener(), None


def fetch_g_source():
    """G 源「豆小助」：抓 douxiaozhu.app 首页，解析内嵌结构化数据。"""
    out = []
    opener, _ = proxy_opener(25)
    req = urllib.request.Request("https://douxiaozhu.app/",
                                 headers={"User-Agent": "Mozilla/5.0"})
    with opener.open(req, timeout=25) as r:
        html = r.read().decode("utf-8", "replace")
    pat = re.compile(r'"code":"([A-Z0-9]{6})","source":"([^"]+)","postedAt":"([^"]+)","addedAt":"([^"]+)","status":"([^"]+)"')
    for m in pat.finditer(html):
        code = m.group(1)
        post_url = m.group(2)
        status = m.group(5)
        if status in ("used", "expired", "invalid"):
            continue
        if not valid_code(code):
            continue
        post_id = ""
        sm = re.search(r"/status/(\d+)", post_url)
        if sm:
            post_id = sm.group(1)
        author = "豆小助"
        am = re.search(r"x\.com/([^/]+)/status/", post_url)
        if am:
            author = am.group(1)
        posted_at = m.group(3)
        posted = posted_at
        posted_utc = ""
        try:
            dt = datetime.fromisoformat(posted_at)
            posted = dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S") + " 北京时间"
            posted_utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        except Exception:
            posted = posted_at
        out.append({
            "code": code,
            "postUrl": post_url,
            "postId": post_id,
            "author": author,
            "postedAt": posted,
            "postedAtUtc": posted_utc,
            "replyCount": 0,
            "status": "maybe_available",
            "expires": "",
            "platform": "X",
            "source": "douxiaozhu",
        })
    return out

def valid_code(c):
    if not re.fullmatch(r"[A-Z0-9]{6}", c or ""):
        return False
    if not (re.search(r"[A-Z]", c) and re.search(r"[0-9]", c)):
        return False
    if c in DENY:
        return False
    return True

def parse_posted(n):
    u = n.get("postedAtUtc") or ""
    if u:
        try:
            return datetime.fromisoformat(u.replace("Z", "+00:00"))
        except Exception:
            pass
    s = (n.get("postedAt") or "").replace(" 北京时间", "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=BJ)
        except Exception:
            continue
    return None

def parse_expires(s):
    if not s:
        return None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})", s)
    if not m:
        return None
    y, mo, d, h, mi = map(int, m.groups())
    return datetime(y, mo, d, h, mi, tzinfo=BJ)

def norm_good(x):
    return {
        "code": x.get("code", "").upper(),
        "postId": x.get("postId", ""),
        "author": x.get("author", ""),
        "postUrl": x.get("postUrl", ""),
        "postedAt": x.get("postedAt", ""),
        "postedAtUtc": x.get("postedAtUtc", ""),
        "replyCount": x.get("replyCount", 0),
        "status": x.get("status", "maybe_used"),
        "expires": x.get("expires", ""),
        "platform": x.get("platform", "X"),
        "source": "good1uck",
    }

def norm_paipian(x):
    return {
        "code": x.get("code", "").upper(),
        "postId": x.get("postId", ""),
        "author": x.get("author", ""),
        "postUrl": x.get("postUrl", ""),
        "postedAt": x.get("postedAt", ""),
        "postedAtUtc": x.get("postedAtUtc", ""),
        "replyCount": x.get("replyCount", 0),
        "status": x.get("status", "maybe_used"),
        "expires": x.get("expires", ""),
        "platform": x.get("platform") or "社区分享",
        "source": "paipiange",
    }

def norm_ccc(x):
    pub = x.get("publishedAt", "")
    posted = ""
    try:
        dt = datetime.fromisoformat(pub)
        posted = dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S") + " 北京时间"
    except Exception:
        posted = pub
    rep = x.get("replies", 0) or 0
    return {
        "code": (x.get("code") or "").upper(),
        "postId": "",
        "author": (x.get("author") or "").lstrip("@"),
        "postUrl": x.get("url", ""),
        "postedAt": posted,
        "postedAtUtc": "",
        "replyCount": rep,
        "status": "maybe_available" if rep == 0 else "maybe_used",
        "expires": "",
        "platform": x.get("platform", "X"),
        "source": "ccc",
    }

def norm_jimeng(x):
    rep = x.get("reply_count") or 0
    st = x.get("status")
    if st == "available":
        status = "maybe_available"
    elif st == "unknown":
        status = "maybe_available" if rep == 0 else "maybe_used"
    else:
        status = "maybe_used"
    exp = x.get("expire_at") or 0
    expires = ""
    if isinstance(exp, (int, float)) and exp > 0:
        try:
            expires = datetime.fromtimestamp(exp, BJ).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            expires = ""
    label = (x.get("source_label") or "")
    parts = label.split("·")
    platform = parts[-1].strip() if parts and parts[-1].strip() else "社区分享"
    return {
        "code": (x.get("code") or "").upper(),
        "postId": "",
        "author": x.get("author") or "社区分享",
        "postUrl": x.get("source_url") or "",
        "postedAt": x.get("posted_at") or "",
        "postedAtUtc": x.get("posted_at_utc") or "",
        "replyCount": rep,
        "status": status,
        "expires": expires,
        "platform": platform,
        "source": "jimeng",
    }

CODE_RE = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{6})(?![A-Z0-9])")

def own_search(existing):
    """自有 X 搜索增量。失败返回 []，不抛。"""
    out = []
    try:
        p = subprocess.run(
            ["python3", "/home/hatch/workspace/custom-connectors/custom.twitterapi/bin/twitterapi.py",
             "search", "小豆邀请码", "--type", "Latest"],
            capture_output=True, text=True, timeout=60)
        data = json.loads(p.stdout)
        tweets = data.get("tweets", data if isinstance(data, list) else [])
        for t in tweets:
            text = (t.get("text") or "")
            if "小豆" not in text:
                continue
            author = ((t.get("author") or {}).get("userName") or "")
            tid = str(t.get("id") or "")
            created = t.get("createdAt") or ""
            posted, posted_utc = "", ""
            try:
                dt = datetime.strptime(created, "%a %b %d %H:%M:%S %z %Y")
                posted = dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S") + " 北京时间"
                posted_utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            except Exception:
                pass
            exp = ""
            m = re.search(r"有效期至[：:\s]*(\d{4}-\d{2}-\d{2}[ ]?\d{0,2}:?\d{0,2})", text)
            if m:
                exp = m.group(1).strip()
            rep = t.get("replyCount", 0) or 0
            for cand in CODE_RE.findall(text.upper()):
                if not valid_code(cand) or cand in existing:
                    continue
                out.append({
                    "code": cand, "postId": tid, "author": author,
                    "postUrl": f"https://x.com/{author}/status/{tid}" if author and tid else "",
                    "postedAt": posted, "postedAtUtc": posted_utc,
                    "replyCount": rep,
                    "status": "maybe_available" if rep == 0 else "maybe_used",
                    "expires": exp, "platform": "X", "source": "own-search",
                })
    except Exception as e:
        print(f"[patrol] own-search skipped: {e}", file=sys.stderr)
    return out


def verify_pass(codes):
    """官方接口校验：对 codes 逐条 POST 校验，缓存 24h，每轮最多请求 40 次。
    只剔除确定结论（假码 710010202、已过期）；不确定的保留原码。
    返回新的 codes 列表；整体异常则返回原列表。"""
    cache_path = HERE + "/verify-cache.json"
    cache = {}
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
        if not isinstance(cache, dict):
            cache = {}
    except Exception:
        cache = {}
    now = int(datetime.now(timezone.utc).timestamp())
    opener, _ = proxy_opener(10)
    VERIFY_URL = "https://activity.doubao.com/alice/ug/campaign/onboarding/invite_code/info/"
    requested = 0
    out = []
    changed = False
    try:
        for n in codes:
            code = n["code"]
            hit = cache.get(code)
            if hit and isinstance(hit, dict):
                at = hit.get("at") or 0
                if now - at < 24 * 3600:
                    if hit.get("ok") is False:
                        continue  # 已缓存为假码，剔除
                    exp = hit.get("expire_at") or 0
                    if exp > 0 and exp < now:
                        continue  # 已过期，剔除
                    if exp > 0 and not n.get("expires"):
                        try:
                            n["expires"] = datetime.fromtimestamp(exp, BJ).strftime("%Y-%m-%d %H:%M:%S")
                        except Exception:
                            pass
                    out.append(n)
                    continue
            if requested >= 40:
                out.append(n)  # 超过请求上限，直接保留
                continue
            requested += 1
            req = urllib.request.Request(
                VERIFY_URL,
                data=json.dumps({"share_id": "M-" + code}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Referer": "https://activity.doubao.com/ug/invite-share/M-" + code,
                    "User-Agent": "Mozilla/5.0 (Windows NT 6.1; Win64; x64) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                                  "Chrome/131.0.0.0 Safari/537.36",
                },
            )
            try:
                with opener.open(req, timeout=10) as r:
                    resp = json.loads(r.read().decode("utf-8"))
                rc = resp.get("code")
                data = resp.get("data")
                if rc == 0 and isinstance(data, dict):
                    exp = int(data.get("expire_at") or 0)
                    cache[code] = {"at": now, "ok": True, "expire_at": exp}
                    changed = True
                    if exp > 0 and exp < now:
                        continue  # 已过期，剔除
                    if exp > 0 and not n.get("expires"):
                        try:
                            n["expires"] = datetime.fromtimestamp(exp, BJ).strftime("%Y-%m-%d %H:%M:%S")
                        except Exception:
                            pass
                    out.append(n)
                elif rc == 710010202:
                    cache[code] = {"at": now, "ok": False, "expire_at": 0}
                    changed = True
                    continue  # 官方判定假码，剔除
                else:
                    print(f"[patrol] verify {code} inconclusive: code={rc}", file=sys.stderr)
                    out.append(n)
            except Exception as e:
                print(f"[patrol] verify {code} inconclusive: {e}", file=sys.stderr)
                out.append(n)
            time.sleep(0.3)
    except Exception as e:
        print(f"[patrol] verify pass failed: {e}", file=sys.stderr)
        return codes
    if changed:
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
        except Exception:
            pass
    return out

def main():
    merged = {}
    # A
    try:
        a = fetch_json("https://raw.githubusercontent.com/good1uck/xiaodou-codes/main/codes.json")
        for x in a.get("codes", []):
            n = norm_good(x)
            if valid_code(n["code"]) and n["status"] != "confirmed_used":
                merged[n["code"]] = n
        since = a.get("lastSinceId", "")
    except Exception as e:
        print(f"[patrol] source A failed: {e}", file=sys.stderr)
        since = ""
    # B
    try:
        b = fetch_json("https://raw.githubusercontent.com/CCCcccxxxrrr/xiaodou-codes/main/codes.json")
        items = b if isinstance(b, list) else b.get("codes", [])
        for x in items:
            n = norm_ccc(x)
            if valid_code(n["code"]) and n["code"] not in merged:
                merged[n["code"]] = n
    except Exception as e:
        print(f"[patrol] source B failed: {e}", file=sys.stderr)
    # E
    try:
        e = fetch_json("https://raw.githubusercontent.com/paipiange/xiaodou-codes/main/codes.json")
        for x in e.get("codes", []):
            n = norm_paipian(x)
            if valid_code(n["code"]) and n["status"] != "confirmed_used" and n["code"] not in merged:
                merged[n["code"]] = n
    except Exception as ex:
        print(f"[patrol] source E failed: {ex}", file=sys.stderr)
    # F
    try:
        f = fetch_json("https://adzukibeancode.rule.bot.cd/data/codes.json")
        codes_list = f.get("codes", [])
        jmap = {}
        for x in codes_list:
            c = (x.get("code") or "").upper()
            if c:
                jmap[c] = x
        for c in list(merged.keys()):
            jm = jmap.get(c)
            if not jm:
                continue
            st = jm.get("status")
            if st in ("used", "expired"):
                del merged[c]
                continue
            if st == "available" and jm.get("verified") is True:
                cur = merged[c]
                cur["status"] = "maybe_available"
                if not cur.get("expires"):
                    exp = jm.get("expire_at") or 0
                    if isinstance(exp, (int, float)) and exp > 0:
                        try:
                            cur["expires"] = datetime.fromtimestamp(exp, BJ).strftime("%Y-%m-%d %H:%M:%S")
                        except Exception:
                            pass
        for x in codes_list:
            if x.get("status") in ("used", "expired"):
                continue
            n = norm_jimeng(x)
            if valid_code(n["code"]) and n["code"] not in merged:
                merged[n["code"]] = n
    except Exception as ex:
        print(f"[patrol] source F failed: {ex}", file=sys.stderr)
    # G
    try:
        for n in fetch_g_source():
            if n["code"] not in merged:
                merged[n["code"]] = n
    except Exception as e:
        print(f"[patrol] source G failed: {e}", file=sys.stderr)
    # C
    for n in own_search(set(merged)):
        merged[n["code"]] = n

    now = datetime.now(BJ)
    # D 站内 / 公众号直交报码（经统一码池 Worker 收集，48 小时内有效）
    try:
        key = open(HERE + "/.pool_key", encoding="utf-8").read().strip()
        rep = fetch_json(f"https://wx.nyboys.top/api/reported?key={key}")
        for x in rep.get("reported", []):
            code = (x.get("code") or "").upper()
            if not valid_code(code) or code in merged:
                continue
            try:
                dt = datetime.fromisoformat((x.get("at") or "").replace("Z", "+00:00"))
            except Exception:
                continue
            if dt.astimezone(BJ) < now - timedelta(hours=48):
                continue
            merged[code] = {
                "code": code, "postId": "", "author": "网友报码", "postUrl": "",
                "postedAt": dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S") + " 北京时间",
                "postedAtUtc": dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "replyCount": 0, "status": "maybe_available", "expires": "",
                "platform": "站内报码", "source": "reported",
            }
    except Exception as e:
        print(f"[patrol] reported skipped: {e}", file=sys.stderr)
    codes = []
    for n in merged.values():
        exp_dt = parse_expires(n.get("expires"))
        if exp_dt and exp_dt < now:
            continue
        pdt = parse_posted(n)
        if pdt and pdt < now - timedelta(days=7):
            continue
        codes.append(n)
    # 官方接口校验 pass（缓存 24h、每轮最多请求 40 次，不确定的保留）
    codes = verify_pass(codes)
    def sortkey(n):
        # 无发帖时间的码（Jimeng 新鲜滴灌）按最新排，避免沉底
        return n.get("postedAtUtc") or n.get("postedAt") or "9999-12-31"
    codes.sort(key=sortkey, reverse=True)
    codes = codes[:120]
    doc = {
        "lastUpdated": now.strftime("%Y-%m-%d %H:%M") + " 北京时间",
        "lastSinceId": since,
        "total": len(codes),
        "available": sum(1 for c in codes if c["status"] == "maybe_available"),
        "codes": codes,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    print(f"[patrol] wrote {len(codes)} codes, available={doc['available']}, at {doc['lastUpdated']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
