#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模拟校园网认证门户 —— 仅用于本地端到端测试 campus_auth.py。

它模仿真实 Portal 的关键行为：
  * 未认证时，访问任何 HTTP 地址都被 302 劫持到登录页（带 wlanuserip 等参数）
  * 登录页是一个真实 <form>（含 hidden 字段与"注销下线"链接），不是硬编码接口
  * 认证成功后，探测端点返回 204
  * 支持 srun 模式：实现 /cgi-bin/get_challenge 与 /cgi-bin/srun_portal，
    并独立复算 chksum 校验，用来验证 SrunAdapter 的请求是否正确

★ 还能复现一种很常见的校园网病症（BRAS 残留旧会话）：
    stale = 开 时，登录**看起来成功**（页面正常返回），但实际连不上网；
    必须先注销/下线，再登录才会真正生效。

    这对应真实症状："门户页面正常显示，但本地就是未联网，
    得先在门户上注销一次再登录才行。"

用法：
    python tests/mock_portal.py --port 18080 --vendor generic
    python tests/mock_portal.py --port 18080 --vendor srun
    python tests/mock_portal.py --port 18080 --vendor toplion
    # 复现病症：
    curl "http://127.0.0.1:18080/__setstale?on=1&style=silent"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {
    "authed": False,
    "user": "20230001",
    "pass": "secret123",
    "attempts": [],          # 每次登录/注销的记录
    "challenges": 0,
    "vendor": "generic",
    # ---- 病症模拟 ----
    "stale": False,          # True = BRAS 上残留旧会话
    "stale_style": "silent",  # silent = 假装成功; online = 报"该账号已在线"
    "logouts": 0,
    # 模拟"门户回成功字样但实际没下线"——用来验证客户端不会误报成功
    "fake_wispr_ok": False,
}
LOCK = threading.Lock()

PORTAL_PARAMS = "wlanuserip=10.11.22.33&wlanacname=BRAS-TEST-01&nasip=10.11.22.1&ac_id=1"

_LOGIN_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<title>校园网认证</title></head><body>
<h2>上网认证</h2>
<form id="loginForm" name="loginForm" action="/portal/login" method="post">
  <input type="hidden" name="auth_type" value="portal">
  <input type="hidden" name="nasip" value="10.11.22.1">
  <input type="hidden" name="wlanacname" value="BRAS-TEST-01">
  <input type="hidden" name="ac_id" value="1">
  <label>学号 <input type="text" name="username" id="username" value=""></label>
  <label>密码 <input type="password" name="password" id="password" value=""></label>
  <select name="service"><option value="internet">互联网</option></select>
  <input type="submit" name="submit" value="登录">
</form>
<p class="tip">已在线？请先 <a href="/portal/logout" id="logoutLink">注销下线</a> 再登录。</p>
</body></html>"""

# srun 模式的门户页：URL 和正文都带 srun 特征，用来触发指纹识别
_SRUN_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<title>深澜认证</title></head><body>
<script>var srun_bx1 = true; var url = '/cgi-bin/srun_portal';</script>
<h2>深澜网络认证</h2>
<form action="/cgi-bin/srun_portal" method="post">
  <input type="text" name="username"><input type="password" name="password">
</form>
<p class="tip"><a href="/cgi-bin/srun_portal?action=logout&username=x">注销</a></p>
</body></html>"""

# ---- 卓智 Toplion / BOSS 风格（实测自某高校）----
# 特征：登录页 /webauth.do，注销接口 /webdisconn.do，参数完全一样。
TOPLION_PARAMS = ("wlanacip=10.99.0.1&wlanacname=TEST-AC"
                  "&wlanuserip=10.11.22.33&mac=aa:bb:cc:dd:ee:01&vlan=0")

_TOPLION_LOGIN = """<!DOCTYPE html><html><head><meta charset="utf-8">
<title>WIFI authentication</title></head><body>
<h2>校园网实名认证系统</h2>
<form id="command" action="/webauth.do?%s" method="post">
  <input type="text" name="username" id="username">
  <input type="password" name="password" id="password">
  <input type="submit" name="command" value="登录">
</form>
</body></html>""" % TOPLION_PARAMS

_TOPLION_ONLINE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<title>网络认证</title></head><body>
<h2>晚上好！</h2>
<p>此IP已在线请勿重复认证</p>
<form id="command" action="/webauth.do?%s" method="GET">
  <input id="serverIp" name="serverIp" type="hidden" value="__SERVERIP__" />
  <input id="tservertypeid" type="hidden" value="axe" />
  <input type="submit" name="command" value="离线">
  <input type="submit" name="command" value="修改密码">
</form>
<!-- 废弃写法：门户自己都注释掉了，照它做会回"非法下线请求被拒绝" -->
<!-- $("#goLoginForm").attr("action","/webdisconn.do?"+urlPam).submit(); -->
</body></html>""" % TOPLION_PARAMS



class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # ---------- 工具 ----------
    def _send(self, code, body=b"", ctype="text/html; charset=utf-8",
              extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _redirect(self, loc, code=302):
        self._send(code, b"", extra={"Location": loc})

    def _json(self, obj):
        self._send(200, json.dumps(obj), "application/json")

    def log_message(self, *a):
        pass                              # 静音，别污染测试输出

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n).decode("utf-8", "replace") if n else ""

    # ---------- 路由 ----------
    def do_GET(self):
        sp = urllib.parse.urlsplit(self.path)
        path = sp.path
        q = urllib.parse.parse_qs(sp.query)

        if path == "/__state":
            with LOCK:
                return self._json(STATE)
        if path == "/__reset":
            with LOCK:
                STATE["authed"] = False
                STATE["attempts"] = []
                STATE["challenges"] = 0
                STATE["logouts"] = 0
            return self._json({"ok": True})
        if path == "/__setstale":
            on = q.get("on", ["1"])[0] not in ("0", "false", "")
            style = q.get("style", ["silent"])[0]
            with LOCK:
                STATE["stale"] = on
                STATE["stale_style"] = style
            return self._json({"stale": on, "style": style})

        if path == "/__setfakewispr":
            # 开：/userlogout.massrv 会回"下线成功"但**不真的**下线
            on = q.get("on", ["1"])[0] not in ("0", "false", "")
            with LOCK:
                STATE["fake_wispr_ok"] = on
            return self._json({"fake_wispr_ok": on})

        # 探测端点：只有认证后才放行，否则劫持到门户
        if path == "/generate_204":
            with LOCK:
                authed = STATE["authed"]
                vendor = STATE["vendor"]
            if authed:
                return self._send(204, b"")
            target = ("/webauth.do?" + TOPLION_PARAMS if vendor == "toplion"
                      else f"/portal/login.html?{PORTAL_PARAMS}")
            return self._redirect(target, 302)

        if path == "/portal/login.html":
            with LOCK:
                vendor = STATE["vendor"]
            return self._send(200, _SRUN_PAGE if vendor == "srun"
                              else _LOGIN_PAGE)

        # ---- 卓智 Toplion：登录页 / 注销接口 ----
        if path == "/webauth.do":
            with LOCK:
                authed = STATE["authed"]
            if authed:
                # serverIp 指向本 mock 自己，注销才会打回这里，
                # 而不是打到真实世界的 10.99.0.1
                page = _TOPLION_ONLINE.replace(
                    "__SERVERIP__",
                    "127.0.0.1:%d" % self.server.server_address[1])
                return self._send(200, page)
            return self._send(200, _TOPLION_LOGIN)

        if path == "/webdisconn.do":
            # 门户自己 JS 里这行是注释掉的废弃写法，照它做会被拒
            return self._send(200, '<script>var s = \'<span id="e">'
                                   '非法下线请求被拒绝</span>\';</script>')

        # 真正生效的 wispr 注销地址（tservertypeid=axe）
        if path == "/userlogout.massrv":
            with LOCK:
                fake = STATE["fake_wispr_ok"]
                if not fake:
                    STATE["authed"] = False
                    STATE["logouts"] += 1
                    STATE["stale"] = False
                    STATE["attempts"].append({"mode": "logout",
                                              "via": "wispr_axe",
                                              "cleared_stale": False})
            # 假成功：正文照样写"下线成功"，但不改 authed
            return self._send(200, 'alert("下线成功(Logout OK)"); '
                                   'location.replace("/axeportal"); '
                                   'Logout success!')

        if path == "/portal/logout":
            return self._do_logout("link")

        if path == "/cgi-bin/get_challenge":
            with LOCK:
                STATE["challenges"] += 1
                token = "TESTTOKEN0123456789"
            cb = q.get("callback", ["cb"])[0]
            return self._send(
                200, f'{cb}({{"challenge":"{token}","client_ip":"10.11.22.33"}})',
                "application/javascript")

        if path == "/cgi-bin/rad_user_dm":
            return self._do_logout("rad_user_dm")

        if path == "/cgi-bin/srun_portal":
            action = q.get("action", [""])[0]
            if action == "logout":
                return self._do_logout("srun_portal")
            return self._srun_login(q)

        # 其它任何路径：没认证就劫持，认证了就当作"外网"
        with LOCK:
            authed = STATE["authed"]
            vendor = STATE["vendor"]
        if not authed:
            target = ("/webauth.do?" + TOPLION_PARAMS if vendor == "toplion"
                      else f"/portal/login.html?{PORTAL_PARAMS}")
            return self._redirect(target, 302)
        return self._send(200, "你已上网")

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/portal/login":
            return self._form_login()
        if path == "/webauth.do":
            return self._form_login()          # 卓智：登录表单直接 POST 到这里
        return self._send(404, "not found")

    # ---------- 注销 ----------
    def _do_logout(self, via):
        with LOCK:
            had_stale = STATE["stale"]
            STATE["stale"] = False        # 注销 = 释放 BRAS 上的旧会话
            STATE["authed"] = False
            STATE["logouts"] += 1
            STATE["attempts"].append({"mode": "logout", "via": via,
                                      "cleared_stale": had_stale})
        return self._send(200, '{"error":"ok","error_msg":"已下线"}',
                          "application/json")

    # ---------- 普通表单登录 ----------
    def _form_login(self):
        form = {k: v[0] for k, v in
                urllib.parse.parse_qs(self._read_body()).items()}
        with LOCK:
            stale = STATE["stale"]
            style = STATE["stale_style"]
            ok = (form.get("username") == STATE["user"]
                  and form.get("password") == STATE["pass"])
            STATE["attempts"].append({
                "mode": "form", "form": form, "stale_at_login": stale,
                "accepted": bool(ok and not stale)})
            if stale:
                # 病症：页面**看起来正常**，但不给放行
                if style == "online":
                    return self._send(
                        200, "<html><body>该账号已在线，请先下线</body></html>")
                return self._send(
                    200, "<html><body>登录成功，正在跳转…</body></html>")
            if ok:
                STATE["authed"] = True
        if ok:
            return self._send(200, "<html><body>登录成功</body></html>")
        return self._send(200, "<html><body>用户名或密码错误</body></html>")

    # ---------- Srun 登录 ----------
    def _srun_login(self, q):
        g = lambda k, d="": q.get(k, [d])[0]
        try:
            body = json.loads(self._read_body()) if self.headers.get(
                "Content-Length") else {}
        except ValueError:
            body = {}
        args = {**body, **{k: v[0] for k, v in q.items()}}

        with LOCK:
            token = "TESTTOKEN0123456789"
            # 注意：chksum 里参与计算的是**裸的 md5 十六进制**，
            # 不是带 {MD5} 前缀的那个字段值。这里如果传 expect_pw，
            # 校验就会永远失败（此坑已在测试里踩过一次）。
            raw_md5 = hashlib.md5(
                (STATE["pass"] + token).encode()).hexdigest()
            expect_pw = "{MD5}" + raw_md5
            expect_chk = _expect_chksum(token,
                                        args.get("username", ""), raw_md5,
                                        args.get("ac_id", "1"),
                                        args.get("ip", ""),
                                        args.get("n", "200"),
                                        args.get("type", "1"),
                                        args.get("info", ""))
            stale = STATE["stale"]
            style = STATE["stale_style"]
            valid = (args.get("username") == STATE["user"]
                     and args.get("password") == expect_pw
                     and args.get("chksum") == expect_chk
                     and str(args.get("info", "")).startswith("{SRBX1}"))
            STATE["attempts"].append({
                "mode": "srun", "args": args, "expect_chksum": expect_chk,
                "stale_at_login": stale,
                "accepted": bool(valid and not stale)})
            if valid and not stale:
                STATE["authed"] = True

        cb = g("callback", "cb")
        if valid and not stale:
            return self._send(200, f'{cb}({{"error":"ok","error_msg":""}})',
                              "application/javascript")
        if valid and stale:
            # 病症：凭据都对，但 BRAS 上旧会话还在
            if style == "online":
                return self._send(
                    200, f'{cb}({{"error":"login_error",'
                         f'"error_msg":"该账号已在线"}})',
                    "application/javascript")
            return self._send(200, f'{cb}({{"error":"ok","error_msg":""}})',
                              "application/javascript")
        return self._send(200, f'{cb}({{"error":"login_error",'
                               f'"error_msg":"chksum/密码校验失败"}})',
                          "application/javascript")


def _expect_chksum(token, username, password, acid, ip, n, typ, info):
    """门户侧独立复算 chksum（与客户端实现互相印证）。"""
    x = lambda v: f"{token}{v}"
    return hashlib.sha1((x(username) + x(password) + x(acid) + x(ip)
                         + x(n) + x(typ) + x(info)).encode()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--vendor", default="generic",
                    choices=["generic", "srun", "toplion"])
    ap.add_argument("--user", default="20230001")
    ap.add_argument("--password", default="secret123")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    STATE["vendor"] = args.vendor
    STATE["user"] = args.user
    STATE["pass"] = args.password

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    if not args.quiet:
        print(f"mock portal on http://127.0.0.1:{args.port} "
              f"(vendor={args.vendor})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    sys.exit(main())
