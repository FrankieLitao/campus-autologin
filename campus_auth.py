#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
校园网自动认证工具（零第三方依赖，仅用 Python 标准库）

设计目标：校园网认证系统五花八门（深澜 Srun / 锐捷 ePortal / Dr.COM 城市热点 /
H3C / 深信服 / 各种自研 Portal），所以本工具不硬编码某一家，而是：

    1. recon  —— 探测：找出你学校的认证门户，指纹识别厂商，给出配置建议
    2. login  —— 登录：按识别结果选适配器，认证成功后**复验连通性**
    3. watch  —— 守护：周期性检测，掉线自动重认证（带退避，不刷爆服务器）
    4. status —— 只查状态，不认证

适配器：
    autoform  —— 【默认推荐】抓取门户登录页，解析真实 <form>，按启发式填字段
                  不依赖任何硬编码，能适配绝大多数自研/小众 Portal
    generic   —— 你用配置写死 POST 参数
    srun      —— 深澜 Srun v2（含 SRBX1 加密 + chksum）
    ruijie    —— 锐捷 ePortal (InterFace.do?method=login)

用法：
    python campus_auth.py recon
    python campus_auth.py login
    python campus_auth.py watch
    python campus_auth.py status

仅供本人账号/本人设备使用。请遵守所在学校的网络使用规定，
不要把轮询间隔调得过短（默认 30s 足够，且不会给认证服务器造成压力）。
"""

from __future__ import annotations

import argparse
import base64
import configparser
import hashlib
import json
import logging
import os
import random
import re
import signal
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

__version__ = "1.0.0"

# --------------------------------------------------------------- 水印与防伪
# 署名水印：印在界面、日志、--version、recon 抬头和源码里。
# 想换署名别手改这两行——手改会让自检不通过。
# 正确做法：python launcher/stamp.py "新的署名字样"
WATERMARK = "Sakura的大肥鱼制作Q2145967496"

# 构建时由 launcher/stamp.py 写入：本文件自身的 SHA256。
# 算法会先把下面这两行的值挖空再算，所以"把摘要写进文件"不会改变摘要
# （否则就成了鸡生蛋）。全 0 = 还没盖章，此时不参与校验。
SELF_HASH = "bbc8cfa9e06b1f88b0a311f53ec77aac317a00a275bfdcf81c7a145efc09c396"
BUILD_TIME = "2026-12-05 21:49:52"

# 盖章时要挖空的字段（值清掉、格式留着），见 self_digest()
_STAMP_FIELDS = ("SELF_HASH", "BUILD_TIME")


def self_digest(path=None):
    """算本文件自身内容的 SHA256（十六进制）。

    关键：先把 SELF_HASH / BUILD_TIME 的值挖空再算。
    否则"把摘要写进文件"这件事本身会改变摘要，永远对不上。

    换行统一按 \\n 处理——不然文件被编辑器转成 CRLF 后会误报被篡改。
    """
    path = path or os.path.abspath(__file__)
    try:
        with open(path, "r", encoding="utf-8", newline="") as fh:
            text = fh.read()
    except OSError:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for fn in _STAMP_FIELDS:
        # 整行替换，不用 `[^"]*` 那种局部匹配。
        # 踩过坑：占位符写成 "0" * 64 时，局部匹配只吃掉 `"0"`，
        # 尾巴 ` * 64` 留着，摘要就被乘了 64 遍，自检永远不过。
        text = re.sub(r'(?m)^(%s\s*=).*$' % fn,
                      lambda m: m.group(1) + ' ""', text)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify_integrity(path=None):
    """自检这份副本有没有被改过。

    返回 (状态, 人话说明)。状态取值：
        ok        摘要对得上，是原件
        unstamped 还没盖章（开发中的副本），无从判断
        tampered  对不上 —— 被改过

    ⚠️ 老实说：这是**检测**不是**阻止**。校验逻辑就在被校验的文件里，
    铁了心要改的人把这段删掉就绕过去了。它拦得住的是"随手改两笔
    再拿去当自己作品"这种情况。
    """
    expected = (SELF_HASH or "").strip()
    if not expected or set(expected) <= {"0"}:
        return "unstamped", "这份副本没有盖自检章，无法核对"
    actual = self_digest(path)
    if actual is None:
        return "unstamped", "读不到自身文件，无法核对"
    if actual == expected:
        return "ok", "自检通过，是原件（%s…）" % actual[:16]
    return "tampered", ("⚠ 自检不通过，文件被改动过！应为 %s…，实际 %s…"
                        % (expected[:16], actual[:16]))


def integrity_banner():
    """写日志前先自报家门 + 自检结果。"""
    status, detail = verify_integrity()
    line = "=" * 58
    log.info(line)
    log.info("campus_auth v%s    %s", __version__, WATERMARK)
    if BUILD_TIME:
        log.info("构建时间: %s", BUILD_TIME)
    if status == "ok":
        log.debug("%s", detail)
    elif status == "unstamped":
        log.debug("%s", detail)
    else:
        log.error("%s", detail)
        log.error("如果你没改过它，请从原始来源重新下载——这份可能被人动过手脚。")
    log.info(line)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

log = logging.getLogger("campus")

# --------------------------------------------------------------------------
# 连通性探测端点
#   选 http（非 https）：被门户劫持时 http 一定会被 302 到认证页，
#   而 https 在证书不匹配时只会超时，反而不好判断。
#   约定：返回期望的状态码 + 期望的响应体，才算"真在线"。
# --------------------------------------------------------------------------
DEFAULT_PROBES = [
    ("http://connect.rom.miui.com/generate_204", 204, ""),
    ("http://www.msftconnecttest.com/connecttest.txt", 200, "Microsoft Connect Test"),
    ("http://wifi.vivo.com.cn/generate_204", 204, ""),
]

# 厂商指纹：(id, 显示名, [正则...])，按顺序匹配，命中即止
FINGERPRINTS = [
    ("srun", "深澜 Srun", [
        r"srun_portal", r"srun_bx1", r"get_challenge", r"/cgi-bin/srun",
        r"深澜",
    ]),
    # 注意：wlanacname / wlanuserip / nasip 是"Portal 协议"的通用参数，
    # 深澜、H3C、华为都会带，**不能**拿来当锐捷指纹（会把普通门户误判成锐捷）。
    ("ruijie", "锐捷 ePortal", [
        r"/eportal/", r"InterFace\.do", r"锐捷", r"ruijie",
    ]),
    ("drcom", "Dr.COM 城市热点", [
        r"drcom", r"Dr\.COM", r"0MKKey", r"城市热点", r"upass",
    ]),
    # 卓智 Toplion / BOSS 系：登录页叫 webauth.do，注销叫 webdisconn.do。
    # 实测自某高校（JSESSIONID-BOSS-1 是它的会话名）。
    ("toplion", "卓智 Toplion", [
        r"webauth\.do", r"webdisconn\.do", r"JSESSIONID-BOSS",
        r"toplion", r"卓智",
    ]),
    ("sangfor", "深信服 Sangfor", [r"sangfor", r"深信服"]),
    ("h3c", "H3C Portal", [r"h3c", r"iNode"]),
    ("huawei", "华为 Portal", [r"huawei", r"华为"]),
]

# 用户名/密码字段启发式（按优先级）
USERNAME_HINTS = [
    "username", "user_name", "userid", "user_id", "user", "uname",
    "account", "acct", "loginname", "login_name", "login", "name",
    "stu", "student", "stu_id", "id", "ddddd", "0",
]
PASSWORD_HINTS = [
    "password", "passwd", "pwd", "userpass", "user_password",
    "pass", "upass", "密码",
]


# ==========================================================================
# 日志（带密码脱敏：任何日志里出现密码都会被替换掉）
# ==========================================================================
class _RedactFilter(logging.Filter):
    def __init__(self, secrets):
        super().__init__()
        self.secrets = [s for s in secrets if s and len(s) >= 3]

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            return True
        for s in self.secrets:
            if s in msg:
                msg = msg.replace(s, "***")
        record.msg = msg
        record.args = ()
        return True


def _rotate_if_huge(logfile, max_bytes=10 * 1024 * 1024, backups=3):
    """日志超过 max_bytes 就先改名，再让 FileHandler 新建一个。

    为什么不用 RotatingFileHandler：它会**在写入过程中**改名，
    多个进程（GUI 每 10 秒拉一次的子进程 + 守护）同时持有句柄时，
    Windows 上 rename 会失败并让那一条日志直接丢掉。
    这里只在"进程刚起来、还没往文件写"的时刻判断，竞态窗口极小，
    而且失败也只是继续追加，不影响记录。

    顺带解决另一个坑：旧日志里只有 %H:%M:%S，跨天之后时间戳会倒退
    （21:52 的记录排在 21:43 后面），排"开机那次为什么没连上"时
    根本没法定位。新格式带日期。
    """
    try:
        if not os.path.exists(logfile) or os.path.getsize(logfile) < max_bytes:
            return
        for i in range(backups - 1, 0, -1):
            src = "%s.%d" % (logfile, i)
            dst = "%s.%d" % (logfile, i + 1)
            if os.path.exists(src):
                try:
                    os.replace(src, dst)
                except OSError:
                    pass
        try:
            os.replace(logfile, logfile + ".1")
        except OSError:
            pass
    except OSError:
        pass


def setup_logging(verbose=False, logfile=None, secrets=None, stream=None):
    """装配日志。

    stream 默认 stdout，但**凡是往 stdout 吐 JSON 的命令必须传 stderr**。
    踩过坑：自检横幅被加进来之后，`status --json` 的 stdout 变成了
    "4 行日志 + JSON"，GUI 解析 JSON 直接失败，状态检测整个坏掉。
    """
    log.handlers.clear()
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    # 带日期：只有时分秒时跨天日志会时间倒退，排障等于瞎猜
    fmt = logging.Formatter("%(asctime)s %(levelname)-5s %(message)s",
                            "%Y-%m-%d %H:%M:%S")

    sh = logging.StreamHandler(stream if stream is not None else sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)

    if logfile:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(logfile)), exist_ok=True)
            _rotate_if_huge(logfile)
            fh = logging.FileHandler(logfile, encoding="utf-8")
            fh.setFormatter(fmt)
            log.addHandler(fh)
        except OSError as e:
            log.warning("无法写日志文件 %s: %s", logfile, e)

    if secrets:
        f = _RedactFilter(secrets)
        for h in log.handlers:
            h.addFilter(f)


# ==========================================================================
# HTTP 客户端（自己管重定向，这样才能拿到"被踢到哪去了"）
# ==========================================================================
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """返回 None 让 urllib 抛 HTTPError，从而把 302 的控制权交回给我们。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpResponse:
    __slots__ = ("status", "headers", "body", "url", "chain")

    def __init__(self, status, headers, body, url, chain):
        self.status = status
        self.headers = headers
        self.body = body
        self.url = url
        self.chain = chain

    @property
    def text(self):
        """尽力把响应体解成文本（校园网门户编码很杂，逐个试）。"""
        for enc in ("utf-8", "gbk", "gb18030", "latin-1"):
            try:
                return self.body.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return self.body.decode("utf-8", "replace")

    def header(self, name, default=""):
        try:
            return self.headers.get(name, default) or default
        except Exception:
            return default

    def json(self):
        try:
            return json.loads(self.text)
        except (ValueError, TypeError):
            return None


class HttpClient:
    def __init__(self, timeout=8, ignore_proxy=True, verify_tls=False):
        self.timeout = timeout
        self.cookies = {}
        handlers = [_NoRedirect()]
        if ignore_proxy:
            # 校园网里常配了失效的系统代理，直接绕开，否则探测结果全是假的
            handlers.append(urllib.request.ProxyHandler({}))
        ctx = ssl.create_default_context()
        if not verify_tls:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self.opener = urllib.request.build_opener(*handlers)

    def _cookie_header(self, url):
        host = urllib.parse.urlsplit(url).hostname or ""
        jar = self.cookies.get(host) or {}
        if not jar:
            return None
        return "; ".join(f"{k}={v}" for k, v in jar.items())

    def _store_cookies(self, url, resp):
        host = urllib.parse.urlsplit(url).hostname or ""
        jar = self.cookies.setdefault(host, {})
        for raw in resp.headers.get_all("Set-Cookie") or []:
            pair = raw.split(";", 1)[0].strip()
            if "=" in pair:
                k, v = pair.split("=", 1)
                jar[k.strip()] = v.strip()

    def request(self, url, data=None, headers=None, method=None,
                follow=True, max_hops=6):
        """发请求。follow=False 时不跟随重定向，把 3xx 原样返回。"""
        chain = []
        cur = url
        for _ in range(max_hops if follow else 1):
            hdrs = {"User-Agent": UA, "Accept": "*/*",
                    "Cache-Control": "no-cache", "Pragma": "no-cache"}
            if headers:
                hdrs.update(headers)
            ck = self._cookie_header(cur)
            if ck:
                hdrs["Cookie"] = ck

            body = None
            if data is not None:
                if isinstance(data, str):
                    data = data.encode("utf-8")
                body = data
                hdrs.setdefault("Content-Type",
                                "application/x-www-form-urlencoded")

            m = method or ("POST" if body is not None else "GET")
            req = urllib.request.Request(cur, data=body, headers=hdrs, method=m)
            try:
                resp = self.opener.open(req, timeout=self.timeout)
            except urllib.error.HTTPError as e:
                resp = e                      # 3xx/4xx/5xx 也走这条路
            except (urllib.error.URLError, socket.timeout, OSError) as e:
                raise NetworkError(f"{cur} 连接失败: {e}") from e

            try:
                payload = resp.read()
            except Exception:
                payload = b""
            finally:
                try:
                    resp.close()
                except Exception:
                    pass

            status = getattr(resp, "code", None) or getattr(resp, "status", 0)
            self._store_cookies(cur, resp)
            out = HttpResponse(status, resp.headers, payload, cur, chain + [cur])

            if follow and status in (301, 302, 303, 307, 308):
                loc = out.header("Location")
                if loc:
                    cur = urllib.parse.urljoin(cur, loc)
                    chain.append(cur)
                    if status == 303:
                        data, method = None, "GET"
                    continue
            return out
        return HttpResponse(0, {}, b"", cur, chain)

    def get(self, url, **kw):
        return self.request(url, method="GET", **kw)

    def post(self, url, fields, **kw):
        if isinstance(fields, dict):
            fields = urllib.parse.urlencode(fields)
        return self.request(url, data=fields, method="POST", **kw)


class NetworkError(Exception):
    pass


# ==========================================================================
# 连通性探测
# ==========================================================================
class ProbeResult:
    def __init__(self, url, ok, status, redirected_to=None, error=None,
                 body_snippet=""):
        self.url, self.ok, self.status = url, ok, status
        self.redirected_to, self.error = redirected_to, error
        self.body_snippet = body_snippet


def probe(http, url, expect_status, expect_body, timeout_hint=True):
    """探测单个 URL。返回 ProbeResult；redirected_to 非空即"被门户劫持"。"""
    try:
        r = http.get(url, follow=False)
    except NetworkError as e:
        return ProbeResult(url, False, None, error=str(e))

    loc = r.header("Location")
    if r.status in (301, 302, 303, 307, 308) and loc:
        return ProbeResult(url, False, r.status,
                           redirected_to=urllib.parse.urljoin(url, loc))

    body_ok = True
    if expect_body:
        body_ok = expect_body.encode() in r.body
    if r.status == expect_status and body_ok:
        return ProbeResult(url, True, r.status)

    return ProbeResult(url, False, r.status,
                       body_snippet=r.text[:120].replace("\n", " ").strip())


def check_online(http, probes=None):
    """任意一个探测点通过，就认为在线。返回 (online, 第一个探测结果列表)。"""
    results = []
    for url, st, expect in (probes or DEFAULT_PROBES):
        pr = probe(http, url, st, expect)
        results.append(pr)
        if pr.ok:
            return True, results
    return False, results


# ==========================================================================
# 门户发现 + 厂商指纹
# ==========================================================================
def parse_portal_params(url):
    """从门户 URL 里抠出认证常见参数（很多厂商靠这些 POST 回去）。"""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    keys = ["wlanuserip", "wlanacname", "nasip", "ac_id", "user_ip",
            "mac", "ssid", "nasid", "t", "auth_type"]
    return {k: v[0] for k, v in q.items() if k in keys and v}


def fingerprint(*texts):
    """按指纹表识别厂商。返回 (id, 显示名) 或 (None, '未识别')。"""
    blob = "\n".join(t for t in texts if t)
    for vid, name, patterns in FINGERPRINTS:
        for p in patterns:
            if re.search(p, blob, re.I):
                return vid, name
    return None, "未识别"


def discover_portal(http, page_url, timeout=8):
    """抓门户页 → 返回 PortalInfo（含厂商、表单、参数）。"""
    info = PortalInfo(url=page_url)
    try:
        r = http.get(page_url, follow=True)
    except NetworkError as e:
        info.error = str(e)
        return info
    info.final_url = r.url
    info.status = r.status
    info.html = r.text
    info.params = parse_portal_params(r.url) or parse_portal_params(page_url)
    info.vendor_id, info.vendor_name = fingerprint(r.url, info.html[:200000])
    info.forms = parse_forms(info.html, r.url)
    return info


class PortalInfo:
    def __init__(self, url=""):
        self.url = url
        self.final_url = url
        self.status = None
        self.html = ""
        self.params = {}
        self.vendor_id = None
        self.vendor_name = "未识别"
        self.forms = []
        self.error = None


# ==========================================================================
# HTML <form> 解析
# ==========================================================================
class _FormParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self._cur = None
        self._select = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag == "form":
            self._cur = {"action": a.get("action", ""),
                         "method": (a.get("method") or "get").lower(),
                         "id": a.get("id", ""), "name": a.get("name", ""),
                         "fields": []}
        elif self._cur is None:
            return
        elif tag == "input":
            t = (a.get("type") or "text").lower()
            self._cur["fields"].append({
                "name": a.get("name", ""), "type": t,
                "value": a.get("value", ""),
                "checked": "checked" in a,
                "id": a.get("id", ""),
            })
        elif tag == "select":
            self._select = {"name": a.get("name", ""), "value": None,
                            "id": a.get("id", "")}
        elif tag == "option" and self._select is not None:
            if self._select["value"] is None or "selected" in a:
                self._select["value"] = a.get("value", "")
        elif tag in ("textarea",):
            self._cur["fields"].append({"name": a.get("name", ""),
                                        "type": "textarea", "value": "",
                                        "checked": True, "id": a.get("id", "")})

    def handle_endtag(self, tag):
        if tag == "select" and self._select is not None and self._cur is not None:
            self._cur["fields"].append({"name": self._select["name"],
                                        "type": "select",
                                        "value": self._select["value"] or "",
                                        "checked": True, "id": self._select["id"]})
            self._select = None
        elif tag == "form" and self._cur is not None:
            self.forms.append(self._cur)
            self._cur = None


def parse_forms(html_text, base_url=""):
    p = _FormParser()
    try:
        p.feed(html_text or "")
    except Exception:
        pass
    for f in p.forms:
        f["action_url"] = urllib.parse.urljoin(base_url, f["action"] or base_url)
    return p.forms


# 注销/下线 的可点目标关键词。校园网门户的措辞五花八门，中英都收。
# "离线" 是实测需要的：某高校那套卓智(Toplion)门户，下线按钮就写"离线"。
LOGOUT_HINTS = [
    "注销", "下线", "离线", "退出登录", "退出", "断开连接", "断开",
    "logout", "logoff", "log_out", "signout", "sign_out", "disconnect",
    "rad_user_dm",
]

_ANCHOR_RE = re.compile(r"<a\s[^>]*href\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</a>",
                        re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def find_logout_targets(html_text, base_url=""):
    """在门户页里找"注销 / 下线"的可点目标。

    返回 [(kind, url, label)]；kind 是 link 或 form。
    优先找 <a>，因为绝大多数门户的"下线"就是个链接。
    """
    out = []
    seen = set()
    for m in _ANCHOR_RE.finditer(html_text or ""):
        href = m.group(1).strip()
        label = _TAG_RE.sub("", m.group(2)).strip()
        raw = href
        # javascript:logout() 这类，尽量把里面的 URL 抠出来
        if href.lower().startswith("javascript:"):
            inner = re.search(r"[\"']([^\"']+)[\"']", href)
            if not inner:
                continue
            href = inner.group(1)
        if not href or href.startswith("#"):
            continue
        blob = (raw + " " + href + " " + label).lower()
        if any(h.lower() in blob for h in LOGOUT_HINTS):
            url = urllib.parse.urljoin(base_url, href)
            if url not in seen:
                seen.add(url)
                out.append(("link", url, label or href))

    for f in parse_forms(html_text, base_url):
        for fl in f["fields"]:
            if fl["type"] not in ("submit", "button"):
                continue
            blob = (fl.get("value", "") + " " + fl.get("name", "")).lower()
            if any(h.lower() in blob for h in LOGOUT_HINTS):
                if f["action_url"] not in seen:
                    seen.add(f["action_url"])
                    out.append(("form", f["action_url"],
                                fl.get("value") or fl.get("name")))
    return out


def score_field(name, fid, hints, index, pw_index):
    """给字段打启发式分数，选最像用户名/密码的那个。"""
    n = (name or "").lower().strip()
    i = (fid or "").lower().strip()
    s = 0
    if n in hints:
        s += 100 - hints.index(n)          # 越靠前越可信
    else:
        for h in hints:
            if h and (h in n or h in i):
                s += 40 - hints.index(h) // 2
                break
    if pw_index is not None and index is not None and index < pw_index:
        s += 5                              # 用户名通常在密码框之前
    return s


# ==========================================================================
# 适配器
# ==========================================================================
class LoginResult:
    def __init__(self, ok, message, vendor="", detail=""):
        self.ok, self.message, self.vendor, self.detail = ok, message, vendor, detail


class Adapter:
    name = "base"
    label = "基础"
    can_logout = False
    # 注销时是否自己已经做了连通性复验。
    # 为 True 的适配器，_run_logout 就不再验一遍（否则会重复轮询、消息里
    # "（已复验掉线）"还会出现两次）。
    self_verifies_logout = False

    def login(self, http, cfg, portal):
        raise NotImplementedError

    def logout(self, http, cfg, portal):
        """主动注销/下线。失败不致命——未在线时门户本来就会报错。"""
        return LoginResult(False, f"{self.label} 不支持主动下线", self.name)


class GenericAdapter(Adapter):
    """配置里写死 POST 参数。适合你已经抓包搞清楚参数的情况。"""

    name = "generic"
    label = "通用(配置驱动)"

    @property
    def can_logout(self):
        return True

    def logout(self, http, cfg, portal):
        url = cfg.get("generic", "logout_url", fallback="").strip()
        if not url:
            return LoginResult(False, "配置缺少 [generic] logout_url", self.name)
        url = url.format(username=cfg.username,
                         **{k: urllib.parse.quote(v)
                            for k, v in (portal.params or {}).items()})
        try:
            r = http.get(url)
        except NetworkError as e:
            return LoginResult(False, f"下线请求失败: {e}", self.name)
        return LoginResult(True, f"已请求下线 (HTTP {r.status})", self.name,
                           detail=r.text[:200])

    def login(self, http, cfg, portal):
        url = cfg.get("generic", "login_url", fallback="").strip()
        if not url:
            return LoginResult(False, "配置缺少 [generic] login_url", self.name)
        method = cfg.get("generic", "method", fallback="POST").strip().upper()
        raw = cfg.get("generic", "params", fallback="")
        params = raw.format(username=cfg.username, password=cfg.password,
                            **{k: urllib.parse.quote(v) for k, v in portal.params.items()})
        headers = {}
        extra = cfg.get("generic", "headers", fallback="").strip()
        if extra:
            for line in extra.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip()] = v.strip().format(username=cfg.username)
        try:
            r = http.post(url, params, headers=headers) if method == "POST" \
                else http.get(url + ("&" if "?" in url else "?") + params,
                              headers=headers)
        except NetworkError as e:
            return LoginResult(False, f"请求失败: {e}", self.name)
        return LoginResult(True, f"已提交 (HTTP {r.status})", self.name,
                           detail=r.text[:200])


class AutoFormAdapter(Adapter):
    """【默认推荐】解析门户真实表单并提交，不硬编码任何厂商细节。"""

    name = "autoform"
    label = "自动表单"

    def login(self, http, cfg, portal):
        if not portal or not portal.forms:
            return LoginResult(False, "门户页里没找到任何 <form>", self.name)

        # 优先选带密码框的表单；没有就选字段最多的
        cands = [f for f in portal.forms
                 if any(x["type"] == "password" for x in f["fields"])]
        if not cands:
            cands = sorted(portal.forms, key=lambda f: -len(f["fields"]))[:1]
        form = max(cands, key=lambda f: len(f["fields"]))

        fields = form["fields"]
        pw_index = next((i for i, f in enumerate(fields)
                         if f["type"] == "password"), None)
        user_index = None
        best = -1
        for i, f in enumerate(fields):
            if f["type"] in ("password", "hidden", "submit", "button",
                             "image", "reset", "checkbox", "radio", "file"):
                continue
            sc = score_field(f["name"], f.get("id"), USERNAME_HINTS, i, pw_index)
            if sc > best:
                best, user_index = sc, i

        data = {}
        for i, f in enumerate(fields):
            n, t, v = f["name"], f["type"], f.get("value", "")
            if not n:
                continue
            if t == "hidden":
                data[n] = v
            elif t == "password":
                data[n] = cfg.password
            elif t in ("checkbox", "radio"):
                if f.get("checked"):
                    data[n] = v or "on"
            elif t in ("submit", "button", "image", "reset", "file"):
                continue
            elif i == user_index:
                data[n] = cfg.username
            else:
                data[n] = v          # 保留页面默认值（验证码/域名/服务名等）

        # 有些门户把关键参数放在 URL query 上，一并带上
        for k, v in (portal.params or {}).items():
            data.setdefault(k, v)

        action = form.get("action_url") or portal.final_url
        log.debug("表单字段: %s", {k: ("***" if k in
                  [f["name"] for f in fields if f["type"] == "password"] else v)
                  for k, v in data.items()})

        try:
            if form["method"] == "post":
                r = http.post(action, data)
            else:
                r = http.get(action + ("&" if "?" in action else "?") +
                             urllib.parse.urlencode(data))
        except NetworkError as e:
            return LoginResult(False, f"提交失败: {e}", self.name)

        return LoginResult(True,
                           f"已提交表单 {form.get('name') or form.get('id') or '<匿名>'} "
                           f"→ HTTP {r.status}", self.name, detail=r.text[:300])

    @property
    def can_logout(self):
        return True

    def logout(self, http, cfg, portal):
        """在门户页里找"注销/下线"链接并发出去。

        很多门户只在**已在线**时才显示下线入口；未在线时找不到是正常的，
        这种情况直接返回失败，调用方会继续走登录。
        """
        pages = []
        if portal and portal.final_url:
            pages.append(portal.final_url)
        if portal and portal.html:
            pages.append(None)          # 用已经抓到的页面
        if not pages:
            return LoginResult(False, "没有门户页面可供查找下线入口", self.name)

        tried = []
        for page in pages:
            if page is None:
                html, base = portal.html, portal.final_url
            else:
                try:
                    r = http.get(page, follow=True)
                except NetworkError as e:
                    tried.append(f"{page}: {e}")
                    continue
                html, base = r.text, r.url
            targets = find_logout_targets(html, base)
            for kind, url, label in targets:
                if kind == "link":
                    try:
                        rr = http.get(url, headers={"Referer": base})
                    except NetworkError as e:
                        tried.append(f"{url}: {e}")
                        continue
                else:
                    try:
                        rr = http.post(url, {}, headers={"Referer": base})
                    except NetworkError as e:
                        tried.append(f"{url}: {e}")
                        continue
                return LoginResult(True, f"已请求下线「{label}」→ HTTP {rr.status}",
                                   self.name, detail=rr.text[:200])
        return LoginResult(False, "门户页里没找到下线入口"
                                  + (f"（试过 {len(tried)} 个）" if tried else ""),
                           self.name)


# ---------------------------- 深澜 Srun -----------------------------------
_SRUN_B64 = ("LVoJPiCN2R8G90yg+hmFHuacZ1OWMnrsSTXkYpUq/3dlbfKwv6xztjI7DeBE45QA=")


def _srun_s(a, b):
    """字符串 → int 数组（标准 Srun 实现）。"""
    c = len(a)
    v = []
    for i in range(0, c, 4):
        v.append(
            (a[i] if i < c else 0)
            | ((a[i + 1] << 8) if i + 1 < c else 0)
            | ((a[i + 2] << 16) if i + 2 < c else 0)
            | ((a[i + 3] << 24) if i + 3 < c else 0)
        )
    if b:
        v.append(c)
    return v


def _srun_l(a, b):
    """int 数组 → 字节串。"""
    d = len(a)
    c = (d - 1) << 2
    if b:
        m = a[d - 1]
        if m < c - 3 or m > c:
            return None
        c = m
    out = bytearray()
    for i in range(d):
        w = a[i]
        out += bytes(((w >> (j * 8)) & 0xFF) for j in range(4))
    return bytes(out[:c]) if b else bytes(out)


def srun_encode(s, key):
    """Srun 自研的 XXTEA 变体（原实现里叫 base64/encode）。始终返回 bytes。"""
    if s == "":
        return b""
    v = _srun_s([ord(c) for c in s], True)
    k = _srun_s([ord(c) for c in key], False)
    if len(k) < 4:
        k += [0] * (4 - len(k))
    n = len(v) - 1
    z, y = v[n], v[0]
    c = 0x86014019 | 0x183639A0
    q = int(6 + 52 / (n + 1))
    d = 0
    while q > 0:
        q -= 1
        d = (d + c) & (0x8CE0D9BF | 0x731F2640)
        e = (d >> 2) & 3
        p = 0
        while p < n:
            y = v[p + 1]
            m = (z >> 5) ^ (y << 2)
            m = (m + (((y >> 3) ^ (z << 4)) ^ (d ^ y))) & 0xFFFFFFFF
            m = (m + (k[(p & 3) ^ e] ^ z)) & 0xFFFFFFFF
            z = v[p] = (v[p] + m) & (0xEFB8D130 | 0x10472ECF)
            p += 1
        y = v[0]
        m = (z >> 5) ^ (y << 2)
        m = (m + (((y >> 3) ^ (z << 4)) ^ (d ^ y))) & 0xFFFFFFFF
        m = (m + (k[(p & 3) ^ e] ^ z)) & 0xFFFFFFFF
        z = v[n] = (v[n] + m) & (0xBB390742 | 0x44C6F8BD)
    return _srun_l(v, False)


def srun_base64(data: bytes) -> str:
    """用 Srun 的自定义字母表做 base64（注意：不是标准 base64）。"""
    std = base64.b64encode(data).decode()
    tbl = str.maketrans(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/",
        _SRUN_B64[:64])
    return std.translate(tbl)


def srun_encode_info(info: str, token: str) -> str:
    raw = srun_encode(info, token)
    if raw is None:
        raw = b""
    return "{SRBX1}" + srun_base64(raw)


def srun_hmd5(password: str, token: str) -> str:
    return hashlib.md5((password + token).encode()).hexdigest()


class SrunAdapter(Adapter):
    """深澜 Srun v2：get_challenge → 算 info/chksum → srun_portal。"""

    name = "srun"
    label = "深澜 Srun v2"

    def _base(self, cfg, portal):
        base = cfg.get("srun", "portal_base", fallback="").strip()
        if not base:
            base = _origin((portal.final_url or portal.url) if portal else "")
        return base.rstrip("/")

    def _ip(self, cfg, portal):
        return (((portal.params.get("wlanuserip") if portal else None)
                 or cfg.get("srun", "ip", fallback="").strip()
                 or _local_ip()))

    def _acid(self, cfg):
        return cfg.get("srun", "ac_id", fallback="1").strip() or "1"

    @property
    def can_logout(self):
        return True

    def login(self, http, cfg, portal):
        base = self._base(cfg, portal)
        acid = self._acid(cfg)
        ip = self._ip(cfg, portal)
        uname = cfg.username

        try:
            ch = http.get(f"{base}/cgi-bin/get_challenge",
                          headers={"Referer": base + "/"})
        except NetworkError as e:
            return LoginResult(False, f"get_challenge 失败: {e}", self.name)
        m = re.search(r'"challenge"\s*:\s*"([^"]*)"', ch.text or "")
        if not m:
            return LoginResult(False, "get_challenge 未返回 challenge，"
                                      "该门户可能不是 Srun v2", self.name,
                               detail=(ch.text or "")[:200])
        token = m.group(1)

        n, typ = "200", "1"
        info_json = json.dumps({
            "username": uname, "password": cfg.password, "ip": ip,
            "acid": acid, "enc_ver": "srun_bx1",
        }, separators=(",", ":"), ensure_ascii=False)
        info = srun_encode_info(info_json, token)
        hmd5 = srun_hmd5(cfg.password, token)

        def x(v):
            return f"{token}{v}"

        chksum = hashlib.sha1(
            (x(uname) + x(hmd5) + x(acid) + x(ip) + x(n) + x(typ) + x(info))
            .encode()).hexdigest()

        params = {
            "action": "login", "username": uname,
            "password": "{MD5}" + hmd5, "ac_id": acid, "ip": ip,
            "chksum": chksum, "info": info, "n": n, "type": typ,
            "os": "Windows 10", "name": "Windows", "double_stack": "0",
            "callback": "jQuery" + str(random.randint(1000000, 9999999)) + "_"
                        + str(int(time.time() * 1000)),
        }
        try:
            r = http.get(f"{base}/cgi-bin/srun_portal?" +
                         urllib.parse.urlencode(params),
                         headers={"Referer": base + "/"})
        except NetworkError as e:
            return LoginResult(False, f"srun_portal 失败: {e}", self.name)

        text = r.text or ""
        if re.search(r'"error"\s*:\s*"ok"', text, re.I) or \
           re.search(r"'error'\s*:\s*'ok'", text, re.I):
            return LoginResult(True, "Srun 返回 error=ok", self.name,
                               detail=text[:300])
        err = re.search(r'"error_msg"\s*:\s*"([^"]*)"', text) or \
            re.search(r'"error"\s*:\s*"([^"]*)"', text)
        return LoginResult(False,
                           f"Srun 返回失败: {err.group(1) if err else text[:120]}",
                           self.name, detail=text[:300])

    def logout(self, http, cfg, portal):
        """深澜注销。

        主用 srun_portal?action=logout（门户"注销"按钮走的就是它），
        备用 rad_user_dm（强制下线接口）。两者都是幂等的：未在线时会返回
        错误，这不影响后续登录。
        """
        base = self._base(cfg, portal)
        if not base:
            return LoginResult(False, "拿不到门户地址，无法下线", self.name)
        acid, ip, uname = self._acid(cfg), self._ip(cfg, portal), cfg.username
        cb = ("jQuery" + str(random.randint(10 ** 6, 10 ** 7 - 1)) + "_"
              + str(int(time.time() * 1000)))
        candidates = [
            f"{base}/cgi-bin/srun_portal?" + urllib.parse.urlencode({
                "action": "logout", "username": uname, "ip": ip,
                "ac_id": acid, "callback": cb}),
            f"{base}/cgi-bin/rad_user_dm?" + urllib.parse.urlencode({
                "user_ip": ip, "username": uname, "callback": cb}),
        ]
        last = "未确认"
        for url in candidates:
            try:
                r = http.get(url, headers={"Referer": base + "/"})
            except NetworkError as e:
                last = str(e)
                continue
            text = r.text or ""
            if re.search(r'"error"\s*:\s*"ok"', text, re.I):
                return LoginResult(True, "深澜下线成功 (error=ok)", self.name,
                                   detail=text[:200])
            m = (re.search(r'"error_msg"\s*:\s*"([^"]*)"', text)
                 or re.search(r'"error"\s*:\s*"([^"]*)"', text))
            last = m.group(1) if m else (text[:120] or f"HTTP {r.status}")
        return LoginResult(False, f"深澜下线未确认：{last}", self.name)


def _origin(url):
    sp = urllib.parse.urlsplit(url)
    return f"{sp.scheme}://{sp.netloc}" if sp.netloc else ""


def derive_logout_url(portal):
    """把门户 URL 里的 webauth.do 换成 webdisconn.do（参数原样带过去）。

    有些门户的"离线"就是这么实现的：同一批参数换个路径名。

        登录/首页  /webauth.do?wlanacip=..&wlanacname=..&wlanuserip=..&mac=..&vlan=..
        注销      /webdisconn.do?<一字不差的同一批参数>

    实测自某高校（卓智 Toplion / BOSS 系）：浏览器历史里
    登录 86 次、离线 86 次，两条 URL 只差文件名。

    返回 None 表示这个门户不吃这一套（不是 webauth.do 结构）。
    """
    if not portal:
        return None
    url = portal.final_url or portal.url or ""
    sp = urllib.parse.urlsplit(url)
    if not sp.path.lower().endswith("webauth.do"):
        return None
    new_path = sp.path[: -len("webauth.do")] + "webdisconn.do"
    return urllib.parse.urlunsplit((sp.scheme, sp.netloc, new_path,
                                    sp.query, ""))


def _local_ip():
    """取本机出口 IP（不会真的发包）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("114.114.114.114", 80))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def network_ready():
    """网络底层就绪了没：能不能拿到一个真实（非链路本地）出口地址。

    开机自启的进程常常比网卡还早——WLAN 还没关联、DHCP 还没发地址，
    这时连"认证"这一步都谈不上。在这里挡住，返回 (False, 原因)，
    让守护安心等网，而不是拿退避时间去撞空气。
    """
    ip = _local_ip()
    if not ip:
        return False, "网卡还没拿到 IPv4（未连上网络 / DHCP 未完成）"
    if ip.startswith("169.254."):
        return False, "只有链路本地地址 %s（DHCP 没成功）" % ip
    if ip.startswith("127."):
        return False, "只有回环地址 %s" % ip
    return True, ip


# ---------------------------- 锐捷 ePortal --------------------------------
class RuijieAdapter(Adapter):
    """锐捷 ePortal：InterFace.do?method=login，queryString 取自门户 URL。"""

    name = "ruijie"
    label = "锐捷 ePortal"

    def _base(self, cfg, portal):
        base = cfg.get("ruijie", "portal_base", fallback="").strip()
        if not base:
            base = _origin((portal.final_url or portal.url) if portal else "")
        return base.rstrip("/")

    def _query(self, portal):
        if not portal:
            return ""
        qs = urllib.parse.urlsplit(portal.final_url or portal.url).query
        if not qs and portal.params:
            qs = urllib.parse.urlencode(portal.params)
        return qs

    @property
    def can_logout(self):
        return True

    def login(self, http, cfg, portal):
        base = self._base(cfg, portal)
        qs = self._query(portal)
        service = cfg.get("ruijie", "service", fallback="").strip()

        body = {
            "userId": cfg.username,
            "password": cfg.password,
            "service": service,
            "queryString": qs,
            "operatorPwd": "",
            "operatorUserId": "",
            "validcode": "",
            "passwordEncrypt": "false",
        }
        url = f"{base}/eportal/InterFace.do?method=login"
        try:
            r = http.post(url, body, headers={
                "Referer": portal.final_url or base + "/",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            })
        except NetworkError as e:
            return LoginResult(False, f"InterFace.do 请求失败: {e}", self.name)

        j = r.json()
        if isinstance(j, dict):
            res = str(j.get("result", "")).lower()
            msg = j.get("message") or j.get("msg") or ""
            if res in ("success", "ok", "true"):
                return LoginResult(True, "锐捷返回 success", self.name,
                                   detail=msg[:200])
            return LoginResult(False, f"锐捷返回失败: {msg or res}", self.name,
                               detail=(r.text or "")[:300])
        return LoginResult(False, "锐捷响应不是 JSON（门户版本可能不同）",
                           self.name, detail=(r.text or "")[:300])

    def logout(self, http, cfg, portal):
        """锐捷注销：InterFace.do?method=logout。"""
        base = self._base(cfg, portal)
        if not base:
            return LoginResult(False, "拿不到门户地址，无法下线", self.name)
        url = f"{base}/eportal/InterFace.do?method=logout"
        body = {"queryString": self._query(portal)}
        try:
            r = http.post(url, body, headers={
                "Referer": (portal.final_url if portal else base + "/"),
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            })
        except NetworkError as e:
            return LoginResult(False, f"锐捷下线请求失败: {e}", self.name)
        j = r.json()
        if isinstance(j, dict):
            res = str(j.get("result", "")).lower()
            msg = j.get("message") or j.get("msg") or ""
            if res in ("success", "ok", "true"):
                return LoginResult(True, "锐捷下线成功", self.name, detail=msg[:200])
            return LoginResult(False, f"锐捷下线返回: {msg or res}", self.name)
        return LoginResult(False, "锐捷下线响应不是 JSON", self.name,
                           detail=(r.text or "")[:200])


# ---------------------------- 卓智 Toplion (webauth.do) -------------------
# 门户拒绝注销时正文里会出现的字眼。实测某高校回的是
# "非法下线请求被拒绝"——HTTP 200 但内容是拒绝，只按状态码判会误报成功。
LOGOUT_REJECT_HINTS = [
    "非法", "被拒绝", "拒绝", "失败", "不允许", "无权",
    "invalid", "reject", "denied", "forbidden", "failed", "error",
]

# 注销成功的标志（门户自己的文案）
LOGOUT_OK_HINTS = [
    "下线成功", "注销成功", "已下线", "logout ok", "logout success", "logoutok",
]

# 这套门户不是"提交个表单"就完事：它按 AC 品牌（页面里的 tservertypeid）
# 走不同的 wispr 注销地址，实际动作是把地址塞进隐藏 iframe 加载。
# 下表照抄门户自己 JS 里的 wispr_logout_deal()。
# {host} 允许带端口，{hostonly} 不含端口。
WISPR_LOGOUT = [
    ("aruba",    "http://{host}/auth/logout.html"),
    ("ruckus",   "http://{hostonly}:9997/logout"),
    ("motorola", "{origin}/portal/moto_discon.html"),
    ("axe",      "http://{host}/userlogout.massrv?pap=0"),
    ("fc",       "http://{host}/cgi-bin/ace_web_auth.cgi"
                 "?logout=1&login_page=http://163.com"),
]


def _input_value(html, elem_id):
    """从 HTML 里取某个 id 的 input 的 value。"""
    for pat in (r'id=["\']%s["\'][^>]*value=["\']([^"\']*)["\']',
                r'value=["\']([^"\']*)["\'][^>]*id=["\']%s["\']'):
        m = re.search(pat % re.escape(elem_id), html or "", re.I)
        if m:
            return m.group(1).strip()
    return ""


def _tserver_host(portal):
    """注销该打哪台设备。

    门户 JS 的 aruba/ruckus 分支用 #tserverip，但真实页面里**没有**这个元素；
    真正带地址的是 serverIp（实测值 "10.99.0.1:80"）。
    两个都取不到就退回门户自己的主机名。
    """
    for eid in ("tserverip", "serverIp"):
        v = _input_value(portal.html, eid)
        if v:
            return v
    sp = urllib.parse.urlsplit(portal.final_url or portal.url or "")
    return sp.hostname or ""


def wispr_logout_url(portal):
    """按门户自己的 JS 逻辑挑出该用哪个注销地址。

    实测某高校：tservertypeid=axe，serverIp=10.99.0.1:80
        → http://10.99.0.1:80/userlogout.massrv?pap=0
    这个地址**不需要会话**，直接 GET 就下线（正文回"下线成功(Logout OK)"）。

    注意：页面里还有一行 `$("#goLoginForm").attr("action","/webdisconn.do"+...)`
    是**被注释掉的废弃代码**，照它做会被门户回"非法下线请求被拒绝"。
    """
    if not portal or not portal.html:
        return None
    tid = _input_value(portal.html, "tservertypeid").lower()
    if not tid:
        return None
    host = _tserver_host(portal)
    if not host:
        return None
    origin = _origin(portal.final_url or portal.url or "")
    for key, tpl in WISPR_LOGOUT:
        if tid == key:
            return tpl.format(host=host, hostonly=host.split(":")[0],
                              origin=origin)
    return None


def wispr_logout_candidates(portal):
    """给出可以依次尝试的注销地址。

    最佳情况：页面里有 tservertypeid → 精确命中一个（见 wispr_logout_url）。

    但**在线时门户常常只返回登录页**，没有 tservertypeid，就算不出地址。
    这时退回几个常见 wispr 地址试一把——即使试错也无害：
    只有正文出现"下线成功"才算数，别的响应不会被误判成成功。
    """
    out = []
    seen = set()

    def add(how, url):
        if url and url not in seen:
            seen.add(url)
            out.append((how, url))

    add("wispr", wispr_logout_url(portal))

    host = _tserver_host(portal)
    hostonly = host.split(":")[0] if host else ""
    if hostonly:
        # axe（石斧/华为 MA 系列）实测地址，port 用 80
        add("wispr-axe", f"http://{hostonly}/userlogout.massrv?pap=0")
        # fc 分支
        add("wispr-fc", f"http://{hostonly}/cgi-bin/ace_web_auth.cgi"
                        f"?logout=1&login_page=http://163.com")

    add("webdisconn", derive_logout_url(portal))
    return out


class ToplionAdapter(Adapter):
    """卓智 Toplion / BOSS 系门户。

    这类门户的**登录是普通表单**（交给 autoform），
    但**注销不用点按钮**：同一批参数换个路径名就是注销接口 ——

        /webauth.do?<params>      登录 / 首页
        /webdisconn.do?<params>   注销

    实测自某高校。好处是注销不依赖页面上的"离线"按钮，
    也不依赖会话，拿 URL 参数直接拼就行。
    """

    name = "toplion"
    label = "卓智 Toplion"
    # 它内部要按候选列表逐个试，必须自己复验才挑得准
    self_verifies_logout = True

    @property
    def can_logout(self):
        return True

    def login(self, http, cfg, portal):
        # 登录就是个普通表单，复用 autoform
        return ADAPTERS["autoform"].login(http, cfg, portal)

    def logout(self, http, cfg, portal):
        # 按优先级依次试：精确 wispr 地址 → 常见 wispr 地址 → 同参数换路径兜底。
        attempts = wispr_logout_candidates(portal)
        if not attempts:
            return LoginResult(False, "推不出注销地址（不是 webauth.do 结构）",
                               self.name)

        # 记下注销前是不是在线：在线的话可以**复验**（注销后就该掉线），
        # 这是唯一可靠的判据——正文里的字眼会骗人，页面里有个"离线"按钮
        # 点了返回 200 也会骗人（autoform 兜底就踩过这个坑）。
        try:
            was_online, _ = check_online(http, cfg.probes())
        except Exception:                           # noqa: BLE001
            was_online = False

        last = None
        fake_ok = None          # "门户说成功但没真下线"——最有诊断价值的一条
        for how, url in attempts:
            try:
                r = http.get(url, headers={
                    "Referer": (portal.final_url or url) if portal else url})
            except NetworkError as e:
                last = LoginResult(False, f"{how} 注销请求失败: {e}", self.name)
                continue
            plain = re.sub(r"\s+", " ",
                           re.sub(r"<[^>]+>", " ", r.text or "")).strip()
            low = plain.lower()
            if any(h in low for h in LOGOUT_OK_HINTS):
                if not was_online:
                    return LoginResult(
                        True, f"已请求注销（{how}；当前离线，无法复验）",
                        self.name, detail=plain[:200])
                # 之前在线 → 等它真的断开
                for _ in range(5):
                    time.sleep(1.5)
                    try:
                        still, _ = check_online(http, cfg.probes())
                    except Exception:               # noqa: BLE001
                        still = False
                    if not still:
                        return LoginResult(
                            True, f"注销成功且已复验掉线（{how}）",
                            self.name, detail=plain[:200])
                fake_ok = LoginResult(
                    False,
                    f"{how} 门户回成功字样，但网络仍然在线（没真生效）",
                    self.name, detail=plain[:200])
                last = fake_ok
                continue
            for hint in LOGOUT_REJECT_HINTS:
                if hint in low:
                    last = LoginResult(
                        False, f"{how} 被门户拒绝（正文含「{hint}」）",
                        self.name, detail=plain[:200])
                    break
            else:
                last = LoginResult(
                    False, f"{how} 没拿到明确的注销结果", self.name,
                    detail=plain[:200])
        # "假成功"比"被拒绝"更值得报——它说明地址挑对了、但门户没照做
        return fake_ok or last


ADAPTERS = {a.name: a for a in
            (AutoFormAdapter(), GenericAdapter(), SrunAdapter(), RuijieAdapter(),
             ToplionAdapter())}

# 厂商 → 首选适配器
VENDOR_ADAPTER = {"srun": "srun", "ruijie": "ruijie", "toplion": "toplion"}
# autoform 兜不住的厂商就优先用它
AUTOFORM_BLIND = ()


# ==========================================================================
# 配置
# ==========================================================================
class Config:
    def __init__(self, path=None):
        self.path = path
        # strict=False：允许同一个键出现两次（取最后一个）。
        #   默认 True 会直接抛 DuplicateOptionError，整份配置读不出来——
        #   手改配置时多写一行是很常见的事，不该因此全盘失效。
        # interpolation=None：关掉 %(...)s 插值。
        #   否则密码里只要有个 % 就会抛 InterpolationSyntaxError，同样是全盘失效。
        self.cp = configparser.ConfigParser(strict=False, interpolation=None)
        self._loaded = False
        self.error = None
        if path and os.path.isfile(path):
            try:
                # utf-8-sig：Windows 上 PowerShell / 记事本经常写出**带 BOM** 的
                # UTF-8，用纯 utf-8 读会在第一行留下 \ufeff，configparser 直接
                # 报 MissingSectionHeaderError。utf-8-sig 对无 BOM 文件同样适用。
                self.cp.read(path, encoding="utf-8-sig")
                self._loaded = True
            except (configparser.Error, UnicodeDecodeError, OSError) as e:
                # 配置坏了不能把整个工具炸掉——否则用户连 init --force 自救都做不到
                self.error = f"配置文件解析失败: {e}"

    def get(self, section, key, fallback=""):
        if self.cp.has_option(section, key):
            return self.cp.get(section, key)
        return fallback

    def getint(self, section, key, fallback=0):
        try:
            return int(self.get(section, key, str(fallback)).strip())
        except (ValueError, TypeError):
            return fallback

    def getbool(self, section, key, fallback=False):
        v = self.get(section, key, str(fallback)).strip().lower()
        return v in ("1", "true", "yes", "on", "是")

    # ---- 顶层快捷访问 ----
    @property
    def username(self):
        return self.get("auth", "username", "").strip()

    @property
    def password(self):
        """密码来源优先级：环境变量 > 配置文件。"""
        env = self.get("auth", "password_env", "").strip()
        if env and os.environ.get(env):
            return os.environ[env].strip()
        return self.get("auth", "password", "").strip()

    @property
    def vendor(self):
        return self.get("auth", "vendor", "auto").strip().lower() or "auto"

    @property
    def logout_first(self):
        """认证前是否先注销：auto(先直连，失败再注销) | always | never。"""
        v = self.get("auth", "logout_first", "auto").strip().lower()
        return v if v in ("auto", "always", "never") else "auto"

    @property
    def logout_settle(self):
        """注销后等几秒再登录——BRAS 释放旧会话不是瞬时的。"""
        try:
            return max(0.0, float(self.get("auth", "logout_settle", "3")))
        except (TypeError, ValueError):
            return 3.0

    @property
    def portal_url(self):
        """在线时也能手动指定门户地址（下线命令会用到）。"""
        return self.get("auth", "portal_url", "").strip()

    def probes(self):
        raw = self.get("network", "probe_urls", "").strip()
        if not raw:
            return DEFAULT_PROBES
        out = []
        for line in re.split(r"[\n,]", raw):
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split("|")]
            url = parts[0]
            status = int(parts[1]) if len(parts) > 1 and parts[1] else 200
            expect = parts[2] if len(parts) > 2 else ""
            out.append((url, status, expect))
        return out or DEFAULT_PROBES

    def http(self):
        return HttpClient(timeout=self.getint("network", "timeout", 8),
                          ignore_proxy=self.getbool("network",
                                                    "ignore_system_proxy", True),
                          verify_tls=self.getbool("network", "verify_tls", False))


DEFAULT_CONFIG_TEXT = """\
; 校园网自动认证配置
; 密码建议留空，改用环境变量（见 password_env），避免明文落盘。

[auth]
; 学号 / 上网账号
username = 20230001
; 密码：留空则从下面这个环境变量读
password =
password_env = CAMPUS_PASSWORD
; 适配器：auto(自动) | autoform | generic | srun | ruijie
vendor = auto

; ---- 认证前先注销（针对 BRAS 残留旧会话的学校）----
; 症状：门户页面正常显示，但就是上不了网；必须先点"注销/下线"再登录才通。
;   auto   = 先直接登录，失败后自动改成"先注销再登录"（通用，推荐先试这个）
;   always = 每次认证前都先注销（你已经确认自己的网络必须这样，就用它）
;   never  = 从不注销
logout_first = auto
; 注销后等几秒再登录：BRAS 释放旧会话不是瞬时的，0 表示不等
logout_settle = 3
; 在线时也想手动下线，就把门户地址填这里（离线时会自动发现，不用填）
portal_url =

[network]
timeout = 8
; 提交认证后等待网络恢复的最长秒数（小一点认证失败时反馈更快）
verify_wait = 25
; 绕过系统代理（校园网里的失效代理会让探测结果失真）
ignore_system_proxy = true
; 门户一般用自签证书，默认不校验
verify_tls = false
; 自定义探测点，格式：URL|期望状态码|期望响应体（留空用内置）
probe_urls =

[watch]
; 两次检测间隔（秒）。别调太小，30 足够，也不会给认证服务器压力。
interval = 30
; 掉线后重试退避（秒），用完后固定用最后一个
; 别一上来就 300/600：掉线多半是刚开机或刚插网线，那会儿需要的是
; 密集重试，而不是等五分钟才试第二次。
backoff = 10,15,20,30,60,120,300
; 单次掉线最多重试几次，0 = 不限
max_retries = 0
; 日志文件（留空不写文件）
logfile = campus_auth.log

[generic]
; 当 vendor = generic 时使用
login_url =
method = POST
; 支持 {username} {password} 占位，以及门户 URL 上的参数如 {wlanuserip}
params = username={username}&password={password}
; 注销地址（vendor = generic 且需要先下线时填）
logout_url =
headers =

[srun]
; 留空则自动取门户地址
portal_base =
ac_id = 1
ip =

[ruijie]
portal_base =
service =
"""


def find_config(explicit=None):
    if explicit:
        return explicit
    here = os.path.dirname(os.path.abspath(__file__))
    for c in (os.path.join(here, "config.ini"),
              os.path.expanduser("~/.campus-auth/config.ini")):
        if os.path.isfile(c):
            return c
    return os.path.join(here, "config.ini")


# ==========================================================================
# 认证主流程
# ==========================================================================
def pick_adapter(cfg, portal):
    """按配置/指纹/门户特征挑适配器。"""
    want = cfg.vendor
    if want and want != "auto":
        return ADAPTERS.get(want), f"配置指定 {want}"
    vid = (portal.vendor_id if portal else None) or None
    if vid in VENDOR_ADAPTER:
        return ADAPTERS[VENDOR_ADAPTER[vid]], f"指纹识别为 {portal.vendor_name}"
    if portal and any(any(f["type"] == "password" for f in form["fields"])
                      for form in portal.forms):
        return ADAPTERS["autoform"], "门户含标准表单，用自动表单"
    return ADAPTERS["autoform"], "兜底用自动表单"


def _wait_online(http, cfg, wait_online):
    """提交认证后轮询等待网络恢复（门户生效通常要 1~5 秒）。"""
    deadline = time.time() + max(0, wait_online)
    while True:
        try:
            ok, _ = check_online(http, cfg.probes())
        except Exception:
            ok = False
        if ok:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(2)


def remember_portal(cfg, portal_url):
    """把探测到的门户地址写回 config.ini，这样以后在线也能注销。

    背景：在线时门户不露面（HTTP 不被劫持），抓不到跳转地址，
    所以 `logout` 只能靠配置里的 portal_url。离线时既然抓到了，就顺手记下来。

    只改 portal_url 那一行（配置里没有就往 [auth] 段插一行），
    其余内容原样保留，不会动注释。返回是否真的写了。
    """
    url = (portal_url or "").strip()
    if not url or not cfg.path or not os.path.isfile(cfg.path):
        return False
    if (cfg.portal_url or "").strip() == url:
        return False                      # 没变化，不写

    try:
        with open(cfg.path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
        # 注意：这里必须用 [ \t] 而不是 \s。
        # \s 会把换行也吃进去，贪婪匹配会一路吞到下一行的段头
        # （实测把 [network] 标题整行吃掉了，配置直接废掉）。
        new_text, n = re.subn(r"(?m)^([ \t]*portal_url[ \t]*=[ \t]*).*$",
                              lambda m: m.group(1) + url, text)
        if n == 0:
            m = re.search(r"(?m)^\[auth\][^\n]*\n", text)
            if not m:
                return False              # 结构不认识，不敢乱写
            new_text = (text[:m.end()] + f"portal_url = {url}\n"
                        + text[m.end():])
        with open(cfg.path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(new_text)
    except OSError as e:
        log.warning("门户地址写入配置失败: %s", e)
        return False

    log.info("已把门户地址记入配置（以后在线也能注销）: %s", url)
    return True


def _discover_offline_portal(http, cfg):
    """离线时定位门户。

    返回 PortalInfo；如果"已经在线"或"找不到门户"，则返回 LoginResult 说明原因。
    """
    online, results = check_online(http, cfg.probes())
    if online:
        return LoginResult(True, "已经在线，无需认证")
    portal_url = next((pr.redirected_to for pr in results
                       if pr.redirected_to), None)
    if not portal_url:
        portal_url = cfg.portal_url
    if not portal_url:
        return LoginResult(
            False, "离线，但没拿到门户跳转地址"
                   "（可能不是 Portal 认证，而是 802.1X/PPPoE）")
    log.info("发现门户: %s", portal_url)
    remember_portal(cfg, portal_url)
    return discover_portal(http, portal_url)


def _run_logout(http, cfg, portal, preferred):
    """先注销/下线。厂商适配器优先，不行再让 autoform 去页面上找下线链接。

    注销失败**绝不能让主流程挂掉**：未在线时门户本来就会报错。
    """
    order = []
    if getattr(preferred, "can_logout", False):
        order.append(preferred)
    if ADAPTERS["autoform"] not in order:
        order.append(ADAPTERS["autoform"])

    # 注销前是否在线。在线才有意义复验——注销完就该掉线。
    # 这一步是整个注销流程唯一的"真话来源"：
    #   * 门户正文里的成功字样会骗人
    #   * 页面里有个"离线"按钮、点了返回 200 也会骗人（autoform 兜底踩过）
    try:
        was_online, _ = check_online(http, cfg.probes())
    except Exception:                               # noqa: BLE001
        was_online = False

    failures = []
    for a in order:
        try:
            r = a.logout(http, cfg, portal)
        except Exception as e:                      # noqa: BLE001
            r = LoginResult(False, f"{a.label} 下线异常: {e}", a.name)
        if r.ok:
            # 适配器自己已经复验过就不用再验（见 self_verifies_logout）
            if not was_online or getattr(a, "self_verifies_logout", False):
                return r
            for _ in range(5):
                time.sleep(1.5)
                try:
                    still, _ = check_online(http, cfg.probes())
                except Exception:                   # noqa: BLE001
                    still = False
                if not still:
                    r.message += "（已复验掉线）"
                    return r
            r = LoginResult(
                False, f"{a.label} 报告成功，但网络仍然在线（没真生效）",
                a.name)
        failures.append(r)

    if not failures:
        return LoginResult(False, "没有可用的下线方式")
    # 返回**第一条**失败原因（通常来自厂商适配器，信息最具体，
    # 比如门户正文写着的"非法下线请求被拒绝"）。
    # 兜底适配器那句泛泛的"没找到下线入口"只能补在后面，
    # 不能把有诊断价值的信息盖掉。
    first = failures[0]
    if len(failures) > 1:
        first.message = (first.message
                         + f"；另试了 {len(failures) - 1} 种兜底方式也不行")
    return first


def do_login(cfg, http=None, portal=None, verify=True, wait_online=25):
    http = http or cfg.http()
    if not cfg.username:
        return LoginResult(False, "没配 username，先跑 recon 或填 config.ini")

    if portal is None:
        portal = _discover_offline_portal(http, cfg)
        if isinstance(portal, LoginResult):
            return portal

    primary, why = pick_adapter(cfg, portal)
    adapters = [primary]
    # 自动识别时留一条后路：厂商指纹猜错了，还能退回通用表单解析
    if cfg.vendor == "auto" and primary.name != "autoform":
        adapters.append(ADAPTERS["autoform"])

    log.info("适配器: %s (%s)", primary.label, why)
    if portal and portal.vendor_id:
        log.info("门户指纹: %s", portal.vendor_name)

    # 认证计划：先直连还是先注销。
    # 针对"BRAS 残留旧会话"的学校：直连会返回成功但网络不通，
    # 所以 auto 模式在直连失败后会自动补一次"先注销再登录"。
    mode = cfg.logout_first
    phases = {"always": ["logout"], "never": ["direct"]}.get(
        mode, ["direct", "logout"])

    last = LoginResult(False, "没有可用的适配器")
    submitted_but_offline = []
    for phase in phases:
        if phase == "logout":
            lo = _run_logout(http, cfg, portal, primary)
            log.info("先注销: %s", lo.message)
            if lo.detail:
                log.debug("注销响应片段: %s", lo.detail)
            settle = cfg.logout_settle
            if settle:
                log.debug("等 %.1fs 让 BRAS 释放旧会话", settle)
                time.sleep(settle)
        for idx, adapter in enumerate(adapters):
            if idx:
                log.info("改用备选适配器: %s", adapter.label)
            res = adapter.login(http, cfg, portal)
            last = res
            log.info("提交结果: %s", res.message)
            if res.detail:
                log.debug("响应片段: %s", res.detail)
            if not res.ok:
                continue
            if not verify:
                return res
            if _wait_online(http, cfg, wait_online):
                if phase == "logout":
                    log.info("（这次是「先注销再登录」才通的）")
                return LoginResult(True, "认证成功，网络已恢复", adapter.name)
            submitted_but_offline.append(f"{phase}/{adapter.label}")
            log.warning("✗ %s 提交了但网络仍未通", adapter.label)

    if submitted_but_offline:
        return LoginResult(
            False,
            "已提交认证但复验未通过（账号/密码错、需要验证码，"
            "或校内还有第二处认证）",
            primary.name)
    return last


def run_watch(cfg, http=None):
    http = http or cfg.http()
    interval = max(5, cfg.getint("watch", "interval", 30))
    backoff = [int(x) for x in re.split(
        r"[,\s]+", cfg.get("watch", "backoff", "10,15,20,30,60,120,300"))
        if x.strip().isdigit()]
    if not backoff:
        backoff = [10, 15, 20, 30, 60, 120, 300]
    max_retries = cfg.getint("watch", "max_retries", 0)

    stopped = {"v": False}

    def _stop(signum, frame):
        stopped["v"] = True
        log.info("收到退出信号，正在收尾…")

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    log.info("守护启动：每 %ds 检测一次（Ctrl+C 退出）", interval)
    was_online = None
    waited_for_net = False
    last_wait_note = 0.0
    while not stopped["v"]:
        # ── 先确认"网卡起来了"，再谈认证 ──────────────────────────────
        # 开机自启跑在 WLAN 关联 / DHCP 之前是常态。旧版在这里直接开探测，
        # 一路失败后按 15/30/60/120/300/600 升级退避——等网真通的时候，
        # 下一次尝试可能排到 5~10 分钟以后，用户看到的就是"开机不会自动连"。
        # 现在：没 IP 就每 3 秒看一次，不消耗退避、不误报掉线。
        net_ok, net_why = network_ready()
        if not net_ok:
            was_online = False
            waited_for_net = True
            now = time.time()
            if now - last_wait_note >= 60:           # 一分钟提示一次，别刷屏
                log.info("等待网络就绪：%s（守护保持在线，不消耗重试次数）",
                         net_why)
                last_wait_note = now
            _sleep(3, stopped)
            continue
        if waited_for_net:
            log.info("网络已就绪（本机 IP %s），开始认证…", net_why)
            waited_for_net = False
            was_online = None        # 让下面按"启动时离线"重新走一遍

        try:
            online, _ = check_online(http, cfg.probes())
        except Exception as e:                       # 守护进程不能因单次异常退出
            log.warning("探测异常: %s", e)
            online = False

        if online:
            if was_online is False:
                log.info("✓ 网络已恢复")
            was_online = True
            _sleep(interval, stopped)
            continue

        if was_online is None:
            log.info("启动时处于离线，开始认证…")
        else:
            log.warning("检测到掉线，开始认证…")
        was_online = False

        for attempt in range(1, (max_retries or 10 ** 9) + 1):
            if stopped["v"]:
                break
            # do_login 里有一堆网络/解析分支，任何一条漏网的异常都会把
            # 整个守护带走（GUI 只能 10 秒后重启它，等于重来一次）。
            # 这里兜住，让"重试"这件事真的能重试。
            try:
                res = do_login(cfg, http)
            except Exception as e:                   # noqa: BLE001
                log.warning("认证过程异常: %s", e)
                res = LoginResult(False, "认证过程异常: %s" % e)
            if res.ok:
                log.info("✓ %s", res.message)
                was_online = True
                break
            wait = backoff[min(attempt - 1, len(backoff) - 1)]
            log.warning("第 %d 次认证未成功（%s），%ds 后重试", attempt,
                        res.message, wait)
            _sleep(wait, stopped)
        else:
            log.error("重试次数用尽，等待下一轮")
    log.info("已退出")


def _sleep(seconds, stopped):
    end = time.time() + seconds
    while time.time() < end and not stopped["v"]:
        time.sleep(min(1, end - time.time()))


# ==========================================================================
# recon：探测
# ==========================================================================
def cmd_recon(args):
    cfg = Config(find_config(args.config))
    http = cfg.http()

    print("=" * 62)
    print(f" 校园网认证环境探测  (campus_auth {__version__})")
    print(f" {WATERMARK}")
    print("=" * 62)
    if cfg.error:
        print(f" ⚠ {cfg.error}")
        print(f"   用 python campus_auth.py init --force 重新生成")
        print()

    ip, gw, dns = local_netinfo()
    print(f" 本机 IPv4  : {ip or '未知'}")
    print(f" 默认网关   : {gw or '未知'}")
    print(f" DNS       : {', '.join(dns) if dns else '未知'}")
    print()

    print("[1/3] 连通性探测")
    online, results = check_online(http, cfg.probes())
    portal_url = None
    for pr in results:
        if pr.ok:
            print(f"  ✓ {pr.url}  → HTTP {pr.status}（符合预期）")
        elif pr.redirected_to:
            print(f"  ✗ {pr.url}  → HTTP {pr.status} 被重定向")
            print(f"      跳转到: {pr.redirected_to}")
            portal_url = portal_url or pr.redirected_to
        elif pr.error:
            print(f"  ? {pr.url}  → {pr.error}")
        else:
            print(f"  ✗ {pr.url}  → HTTP {pr.status} "
                  f"{('内容不符: ' + pr.body_snippet) if pr.body_snippet else ''}")
    print(f"  结论: 当前【{'在线' if online else '离线 / 被门户拦截'}】")
    print()

    print("[2/3] 门户发现")
    if portal_url:
        print(f"  来自重定向: {portal_url}")
    else:
        found = probe_gateway(http, gw)
        for url, note in found:
            print(f"  {url} → {note}")
            if note.startswith("HTTP") and portal_url is None:
                portal_url = url
        if not found:
            print("  未发现（当前在线时这是正常的——门户只在未认证时拦截）")
    print()

    print("[3/3] 厂商识别与表单分析")
    portal = None
    if portal_url:
        remember_portal(cfg, portal_url)
        portal = discover_portal(http, portal_url)
        print(f"  门户地址 : {portal.final_url}")
        print(f"  厂商指纹 : {portal.vendor_name}"
              + (f"  (id={portal.vendor_id})" if portal.vendor_id else ""))
        if portal.params:
            print(f"  URL 参数 : {portal.params}")
        if portal.forms:
            for i, f in enumerate(portal.forms):
                names = [x["name"] for x in f["fields"] if x["name"]]
                has_pw = any(x["type"] == "password" for x in f["fields"])
                print(f"  表单[{i}] {f['method'].upper()} {f['action_url']}"
                      f"  密码框={'有' if has_pw else '无'}")
                print(f"          字段: {', '.join(names[:12])}"
                      + (" …" if len(names) > 12 else ""))
        else:
            print("  页面里没有 <form>（可能是 JS 渲染的，要看 JS 里的接口）")

        # 下线入口：判断这所学校是不是"必须先注销再登录"
        los = find_logout_targets(portal.html, portal.final_url)
        if los:
            print("  下线入口 :")
            for kind, url, label in los[:5]:
                print(f"          [{kind}] {label}  →  {url}")
        else:
            print("  下线入口 : 页面里没找到（多半只在【已在线】时才显示，属正常）")

        if not online:
            adapter, why = pick_adapter(cfg, portal)
            print(f"  建议适配器: {adapter.name} —— {why}")
    else:
        print("  无法分析（没找到门户）。")
        print("  提示：请在【掉线时】或【刚开机还没认证时】再跑一次 recon，")
        print("       那时候门户会劫持你的 HTTP 请求，才能被探测到。")
    print()

    print("=" * 62)
    if not os.path.isfile(find_config(args.config)):
        print(f" 没有配置文件。可用下面的模板：")
        print(f"   python campus_auth.py init")
    print("=" * 62)
    return 0


def local_netinfo():
    """拿本机 IP / 网关 / DNS（纯标准库，Windows/Linux 都能用）。"""
    ip = _local_ip()
    gw, dns = "", []
    try:
        if os.name == "nt":
            lines = _run_capture(["ipconfig", "/all"]).splitlines()
            i = 0
            while i < len(lines):
                s = lines[i].strip()
                if re.search(r"Default Gateway|默认网关", s):
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", s)
                    if m and not gw:
                        gw = m.group(1)
                if re.search(r"DNS Servers|DNS 服务器", s):
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", s)
                    if m:
                        dns.append(m.group(1))
                    # ipconfig 把备用 DNS 写在后续的续行上（只有 IP，无标签）
                    j = i + 1
                    while j < len(lines) and re.match(
                            r"^\d+\.\d+\.\d+\.\d+$", lines[j].strip()):
                        dns.append(lines[j].strip())
                        j += 1
                    i = j
                    continue
                i += 1
        else:
            out = _run_capture(["ip", "route"])
            m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", out)
            if m:
                gw = m.group(1)
            out = _run_capture(["cat", "/etc/resolv.conf"])
            for line in out.splitlines():
                m = re.match(r"\s*nameserver\s+(\S+)", line)
                if m:
                    dns.append(m.group(1))
    except Exception:
        pass
    return ip, gw, dns


def _run_capture(cmd):
    import subprocess
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=10)
        raw = p.stdout or b""
        for enc in ("utf-8", "gbk", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")
    except Exception:
        return ""


def probe_gateway(http, gw):
    """在线时也主动敲一下网关，很多学校的门户就架在网关上。"""
    if not gw:
        return []
    out = []
    for scheme in ("http", "https"):
        url = f"{scheme}://{gw}/"
        try:
            r = http.get(url, follow=False)
        except NetworkError as e:
            # 异常文本里已经带了 URL，去掉前缀，避免"地址 连接失败: 地址 连接失败"
            msg = re.sub(r"^\S+\s*连接失败[:：]\s*", "", str(e)) or "连接被拒绝"
            out.append((url, f"连接失败（{msg[:48]}）"))
            continue
        loc = r.header("Location")
        if r.status in (301, 302, 303, 307, 308) and loc:
            out.append((url, f"HTTP {r.status} → {loc}"))
        elif r.status == 200:
            vid, name = fingerprint(r.url, r.text[:200000])
            out.append((url, f"HTTP 200，指纹={name if vid else '未识别'}"))
        else:
            out.append((url, f"HTTP {r.status}"))
    return out


def cmd_status(args):
    cfg = Config(find_config(args.config))
    http = cfg.http()
    online, results = check_online(http, cfg.probes())
    portal_url = next((pr.redirected_to for pr in results if pr.redirected_to),
                      None)

    # --json：给 GUI / 其它程序调用，别去解析中文文本
    if getattr(args, "json", False):
        ip, gw, dns = local_netinfo()
        payload = {
            "online": online,
            "ip": ip,
            "gateway": gw,
            "dns": dns,
            "portal": portal_url,
            "username": cfg.username,
            "has_password": bool(cfg.password),
            "vendor": cfg.vendor,
            "logout_first": cfg.logout_first,
            "config": cfg.path,
            "config_error": cfg.error,
            "probes": [{"url": pr.url, "status": pr.status, "ok": pr.ok,
                        "redirect": pr.redirected_to, "error": pr.error}
                       for pr in results],
        }
        json.dump(payload, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        sys.stdout.flush()
        return 0 if online else 1

    if online:
        print("在线 ✓")
        return 0
    print("离线（或被门户拦截） ✗")
    if portal_url:
        print(f"  门户: {portal_url}")
    return 1


def _resolve_portal_for_logout(http, cfg):
    """下线需要门户地址：离线时靠重定向自动发现，在线时靠配置。"""
    online, results = check_online(http, cfg.probes())
    if not online:
        url = next((pr.redirected_to for pr in results if pr.redirected_to), None)
        if url:
            remember_portal(cfg, url)
            return discover_portal(http, url)
    if cfg.portal_url:
        return discover_portal(http, cfg.portal_url)
    base = (cfg.get("srun", "portal_base", "").strip()
            or cfg.get("ruijie", "portal_base", "").strip())
    if base:
        return discover_portal(http, base.rstrip("/") + "/")
    return None


def cmd_logout(args):
    """手动注销一次。"""
    cfg = Config(find_config(args.config))
    http = cfg.http()
    portal = _resolve_portal_for_logout(http, cfg)
    if portal is None:
        log.error("✗ 拿不到门户地址。离线下线会自动发现；想在线时也下线，"
                  "请在配置里填 [auth] portal_url")
        return 2
    adapter, why = pick_adapter(cfg, portal)
    log.info("适配器: %s (%s)", adapter.label, why)
    res = _run_logout(http, cfg, portal, adapter)
    if res.ok:
        log.info("✓ %s", res.message)
    else:
        log.error("✗ %s", res.message)
    return 0 if res.ok else 1


def _require_config(cfg):
    """登录/守护前的统一前置检查。返回退出码，或 None 表示可以继续。"""
    if cfg.error:
        print(cfg.error, file=sys.stderr)
        print("删掉它重新生成即可：python campus_auth.py init --force",
              file=sys.stderr)
        return 2
    if not cfg._loaded and not cfg.username:
        print(f"没找到配置（{cfg.path}），先跑：python campus_auth.py init",
              file=sys.stderr)
        return 2
    return None


def cmd_login(args):
    cfg = Config(find_config(args.config))
    bad = _require_config(cfg)
    if bad is not None:
        return bad
    res = do_login(cfg, wait_online=cfg.getint("network", "verify_wait", 25))
    # 结论一定要打出来：do_login 里只记过程，最终裁决在这里落一条
    if res.ok:
        log.info("✓ %s", res.message)
    else:
        log.error("✗ %s", res.message)
    return 0 if res.ok else 1


def cmd_watch(args):
    cfg = Config(find_config(args.config))
    bad = _require_config(cfg)
    if bad is not None:
        return bad
    run_watch(cfg)
    return 0


def cmd_init(args):
    path = find_config(args.config)
    if os.path.isfile(path) and not args.force:
        print(f"已存在: {path}（加 --force 覆盖）")
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(DEFAULT_CONFIG_TEXT)
    print(f"已生成配置模板: {path}")
    print("请填入 username，密码建议用环境变量 CAMPUS_PASSWORD。")
    return 0


# ==========================================================================
def build_parser():
    # -c/-v 在**两处**都注册，这样两种写法都能用：
    #     campus_auth.py login -c cfg.ini -v    （写在子命令后面）
    #     campus_auth.py -c cfg.ini -v login    （写在子命令前面，更符合习惯）
    # 关键：子 parser 那份必须 default=SUPPRESS。否则子 parser 解析时
    # 会拿自己的默认值把顶层已读到的值覆盖掉，变成"写在前面就静默失效"。
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default=argparse.SUPPRESS,
                        help="配置文件路径（默认 ./config.ini）")
    common.add_argument("-v", "--verbose", action="store_true",
                        default=argparse.SUPPRESS, help="详细日志")

    p = argparse.ArgumentParser(
        prog="campus_auth", description="校园网自动认证工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例:\n"
               "  python campus_auth.py recon\n"
               "  python campus_auth.py init\n"
               "  python campus_auth.py login\n"
               "  python campus_auth.py watch\n")
    p.add_argument("--version", action="version",
                   version=f"{__version__}  ({WATERMARK})")
    # 顶层也放一份，保证 args.config / args.verbose 一定存在
    p.add_argument("-c", "--config", default=None,
                   help="配置文件路径（默认 ./config.ini）")
    p.add_argument("-v", "--verbose", action="store_true", help="详细日志")
    sub = p.add_subparsers(dest="cmd")

    r = sub.add_parser("recon", parents=[common], help="探测认证门户与厂商")
    r.set_defaults(func=cmd_recon)

    i = sub.add_parser("init", parents=[common], help="生成配置模板")
    i.add_argument("--force", action="store_true", help="覆盖已有配置")
    i.set_defaults(func=cmd_init)

    lg = sub.add_parser("login", parents=[common], help="执行一次认证")
    lg.set_defaults(func=cmd_login)

    w = sub.add_parser("watch", parents=[common], help="守护：掉线自动重认证")
    w.set_defaults(func=cmd_watch)

    lo = sub.add_parser("logout", parents=[common], help="手动注销/下线一次")
    lo.set_defaults(func=cmd_logout)

    s = sub.add_parser("status", parents=[common], help="只查连通性")
    s.add_argument("--json", action="store_true",
                   help="输出 JSON（给 GUI 等程序调用）")
    s.set_defaults(func=cmd_status)

    v = sub.add_parser("verify", parents=[common],
                       help="自检：确认程序没被改动过（防伪）")
    v.add_argument("--json", action="store_true", help="输出 JSON")
    v.set_defaults(func=cmd_verify)
    return p


def cmd_verify(args):
    """自检：确认这份副本是原件、没被人改过。"""
    status, detail = verify_integrity()
    if getattr(args, "json", False):
        print(json.dumps({
            "ok": status == "ok",
            "status": status,
            "version": __version__,
            "watermark": WATERMARK,
            "build_time": BUILD_TIME,
            "self_hash": SELF_HASH,
            "actual_hash": self_digest(),
            "detail": detail,
        }, ensure_ascii=False, indent=2))
    else:
        print("=" * 58)
        print("  校 验 原 件 真 伪")
        print("=" * 58)
        print(f"  署名    : {WATERMARK}")
        print(f"  版本    : {__version__}")
        if BUILD_TIME:
            print(f"  构建时间: {BUILD_TIME}")
        print(f"  文件    : {os.path.abspath(__file__)}")
        print(f"  摘要    : {(SELF_HASH or '')[:32]}…")
        print("-" * 58)
        mark = {"ok": "✅", "unstamped": "➖", "tampered": "❌"}[status]
        print(f"  {mark} {detail}")
        if status == "tampered":
            print()
            print("  这份程序被人改过，不是原作者放出的版本。")
            print("  请从原作者那里重新拿一份，别用来路不明的副本。")
        elif status == "unstamped":
            print("  （开发中的副本，还没盖章，属于正常情况）")
        print("=" * 58)
    # 退出码：0 是原件，2 被改过，3 没盖章
    return {"ok": 0, "tampered": 2, "unstamped": 3}[status]


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not getattr(args, "func", None):
        build_parser().print_help()
        return 0

    cfg_path = find_config(args.config)
    cfg = Config(cfg_path)
    # 要往 stdout 吐 JSON 的命令，日志一律改走 stderr——
    # 否则横幅/INFO 会把 JSON 弄脏，调用方解析失败（GUI 就踩过这个）。
    wants_json = bool(getattr(args, "json", False))
    # 查询类命令（status / verify）**不写日志文件**。
    # 原因：GUI 每 10 秒拉一次 status，每次都会打 3 行启动横幅，
    # 两个月就攒出 88MB / 128 万行，真正有用的认证记录全被淹掉，
    # 而排"开机那次为什么没连上"时根本没法在噪音里找。
    func = getattr(args, "func", None)
    writes_file = func not in (cmd_status, cmd_verify)
    setup_logging(verbose=args.verbose,
                  logfile=((cfg.get("watch", "logfile", "") or "").strip()
                           or None) if writes_file else None,
                  secrets=[cfg.password],
                  stream=sys.stderr if wants_json else None)
    # 每次开工前自报家门 + 自检（verify 自己会打印报告，不用重复）
    if func is not cmd_verify:
        integrity_banner()
    try:
        return args.func(args)
    except KeyboardInterrupt:
        log.info("已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())
