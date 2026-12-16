#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
campus_auth.py 的端到端测试：起一个真实的 HTTP 假门户，
让主程序走完整的「探测 → 识别 → 提交 → 复验」流程。

覆盖：
  1. 普通表单门户（autoform 适配器）认证成功，且提交的字段正确
  2. 已在线时不重复认证
  3. 密码错误 → 明确失败，且不会误报成功
  4. 深澜 srun 门面（指纹识别 → SrunAdapter），chksum 被门户侧独立复算校验
  5. recon 在离线态能发现门户并识别厂商

用法：
    python tests/test_e2e.py
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PY = sys.executable
MAIN = os.path.join(ROOT, "campus_auth.py")
MOCK = os.path.join(HERE, "mock_portal.py")

PASSED, FAILED = [], []


def check(name, cond, detail=""):
    if cond:
        PASSED.append(name)
        print(f"  ✓ {name}")
    else:
        FAILED.append((name, detail))
        print(f"  ✗ {name}")
        if detail:
            print(f"      {detail}")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_json(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


def wait_for(pred, timeout=20, interval=0.5):
    """轮询等待条件成立。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


class MockPortal:
    def __init__(self, vendor="generic", user="20230001", password="secret123"):
        self.port = free_port()
        self.vendor = vendor
        self.user = user
        self.password = password
        self.proc = None

    def __enter__(self):
        self.proc = subprocess.Popen(
            [PY, MOCK, "--port", str(self.port), "--vendor", self.vendor,
             "--user", self.user, "--password", self.password, "--quiet"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        base = f"http://127.0.0.1:{self.port}"
        for _ in range(60):
            try:
                http_json(base + "/__state", timeout=1)
                return self
            except (urllib.error.URLError, OSError, ValueError):
                time.sleep(0.1)
        raise RuntimeError("mock portal 没起来")

    def __exit__(self, *exc):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def state(self):
        return http_json(self.base + "/__state")

    def reset(self):
        http_json(self.base + "/__reset")

    def set_stale(self, on=True, style="silent"):
        """开关"BRAS 残留旧会话"病症。"""
        return http_json(f"{self.base}/__setstale?on="
                         f"{'1' if on else '0'}&style={style}")

    def set_fake_wispr(self, on=True):
        """让 /userlogout.massrv 回"下线成功"但实际不下线（测误报）。"""
        return http_json(f"{self.base}/__setfakewispr?"
                         f"on={'1' if on else '0'}")

    def config(self, tmpdir, vendor="auto", password=None, auth_extra="",
               extra=""):
        path = os.path.join(tmpdir, f"config-{self.vendor}-{vendor}-"
                                    f"{abs(hash(auth_extra)) % 9999}.ini")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"""\
[auth]
username = {self.user}
password = {self.password if password is None else password}
vendor = {vendor}
; 门户地址：在线时手动注销要用它，离线时工具会自动探测并记到这里
portal_url =
{auth_extra}

[network]
timeout = 5
verify_wait = 4
ignore_system_proxy = true
probe_urls = {self.base}/generate_204|204|

[watch]
interval = 2
backoff = 1,1
logfile =
{extra}
""")
        return path


def run_main(args, timeout=90):
    p = subprocess.run([PY, MAIN] + args, capture_output=True, timeout=timeout)
    return (p.returncode,
            p.stdout.decode("utf-8", "replace"),
            p.stderr.decode("utf-8", "replace"))


# --------------------------------------------------------------------------
def test_autoform(tmpdir):
    print("\n[1] 普通表单门户 —— autoform 适配器")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir, vendor="auto")
        rc, out, err = run_main(["login", "-c", cfg])
        check("登录返回 0", rc == 0, f"rc={rc}\n{out}\n{err}")
        check("输出含『认证成功』", "认证成功" in out, out[-600:])
        st = m.state()
        check("门户侧已认证", st["authed"] is True)
        att = st["attempts"][-1] if st["attempts"] else {}
        form = att.get("form", {})
        check("提交了正确的用户名", form.get("username") == m.user,
              f"form={form}")
        check("提交了正确的密码", form.get("password") == m.password,
              f"form={form}")
        check("保留了页面 hidden 字段",
              form.get("auth_type") == "portal"
              and form.get("wlanacname") == "BRAS-TEST-01", f"form={form}")
        check("保留了 select 默认值", form.get("service") == "internet",
              f"form={form}")
        check("没有把提交按钮当字段",
              "submit" not in form, f"form={form}")


def test_already_online(tmpdir):
    print("\n[2] 已经在线时不重复认证")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir)
        run_main(["login", "-c", cfg])
        before = len(m.state()["attempts"])
        rc, out, err = run_main(["login", "-c", cfg])
        check("第二次返回 0", rc == 0, f"rc={rc}\n{out}")
        check("提示『已经在线』", "已经在线" in out, out[-400:])
        check("没有产生新的登录尝试",
              len(m.state()["attempts"]) == before,
              f"before={before} after={len(m.state()['attempts'])}")


def test_wrong_password(tmpdir):
    print("\n[3] 密码错误必须明确失败（不能误报成功）")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir, password="wrong-password")
        rc, out, err = run_main(["login", "-c", cfg])
        check("返回非 0", rc != 0, f"rc={rc}\n{out[-500:]}")
        check("输出含复验未通过", "复验未通过" in out, out[-600:])
        check("门户侧仍未认证", m.state()["authed"] is False)


def test_srun(tmpdir):
    print("\n[4] 深澜 srun 门户 —— 指纹识别 + SrunAdapter")
    with MockPortal("srun") as m:
        cfg = m.config(tmpdir, vendor="auto")
        rc, out, err = run_main(["login", "-c", cfg])
        check("登录返回 0", rc == 0, f"rc={rc}\n{out}\n{err}")
        check("识别为深澜", "深澜" in out, out[-800:])
        st = m.state()
        att = st["attempts"][-1] if st["attempts"] else {}
        check("走的是 srun 分支（不是表单回退）", att.get("mode") == "srun",
              f"attempt={att}")
        check("门户侧 chksum 校验通过并已认证", st["authed"] is True,
              f"attempt={att}")
        check("info 带 {SRBX1} 前缀",
              str(att.get("args", {}).get("info", "")).startswith("{SRBX1}"),
              f"info={str(att.get('args', {}).get('info'))[:60]}")
        check("password 带 {MD5} 前缀",
              str(att.get("args", {}).get("password", "")).startswith("{MD5}"),
              f"pw={att.get('args', {}).get('password')}")


def test_srun_forced_autofallback(tmpdir):
    print("\n[5] 强制用 autoform 打 srun 门户（验证回退链不炸）")
    with MockPortal("srun") as m:
        cfg = m.config(tmpdir, vendor="autoform")
        rc, out, err = run_main(["login", "-c", cfg])
        # srun 门户的表单 action 指向 srun_portal，autoform 会提交但拿不到
        # chksum，所以允许失败——但不能崩、不能有 traceback
        check("进程没有崩（无 traceback）",
              "Traceback" not in out and "Traceback" not in err,
              (out + err)[-800:])
        check("给出了明确结论",
              ("认证成功" in out) or ("复验未通过" in out) or ("失败" in out),
              out[-600:])


def test_watch(tmpdir):
    print("\n[7] watch 守护：掉线后自动重新认证")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir)          # interval=2, backoff=1,1
        logpath = os.path.join(tmpdir, "watch.log")
        with open(logpath, "wb") as logf:
            proc = subprocess.Popen([PY, MAIN, "watch", "-c", cfg],
                                    stdout=logf, stderr=subprocess.STDOUT)
            try:
                check("启动后自动完成首次认证",
                      wait_for(lambda: m.state()["authed"], timeout=30))

                # 模拟被踢下线（认证态清掉）
                m.reset()
                check("重置后确实已离线",
                      not m.state()["authed"])
                check("掉线后自动重新认证",
                      wait_for(lambda: m.state()["authed"], timeout=40))

                # 再来一次，确认不是偶然
                m.reset()
                check("第二次掉线也能自愈",
                      wait_for(lambda: m.state()["authed"], timeout=40))
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()

        with open(logpath, "rb") as fh:
            out = fh.read().decode("utf-8", "replace")
        check("日志里有『检测到掉线』", "检测到掉线" in out, out[-500:])


def test_recon(tmpdir):
    print("\n[6] recon 能发现门户并识别厂商")
    with MockPortal("srun") as m:
        cfg = m.config(tmpdir)
        rc, out, err = run_main(["recon", "-c", cfg])
        check("recon 返回 0", rc == 0, f"rc={rc}\n{err[-400:]}")
        check("报告了离线/被拦截", "离线" in out, out[-1200:])
        check("显示了门户跳转地址", "/portal/login.html" in out, out[-1200:])
        check("识别出深澜", "深澜" in out, out[-1200:])
        check("列出了表单字段", "字段" in out, out[-1200:])


def test_stale_never_fails(tmpdir):
    print("\n[8] 复现病症：BRAS 残留旧会话 —— 不注销就该失败")
    with MockPortal("generic") as m:
        m.set_stale(True)
        cfg = m.config(tmpdir, auth_extra="logout_first = never")
        rc, out, err = run_main(["login", "-c", cfg])
        check("不注销 → 认证失败（复现了病症）", rc != 0,
              f"rc={rc}\n{out[-500:]}")
        check("门户侧确实没放行", m.state()["authed"] is False)
        check("一次注销都没发过", m.state()["logouts"] == 0,
              f"logouts={m.state()['logouts']}")


def test_stale_always_succeeds(tmpdir):
    print("\n[9] 处方：先注销再登录 —— 同一个病症就能通")
    with MockPortal("generic") as m:
        m.set_stale(True)
        cfg = m.config(tmpdir, auth_extra="logout_first = always\n"
                                          "logout_settle = 1")
        rc, out, err = run_main(["login", "-c", cfg])
        check("先注销再登录 → 成功", rc == 0, f"rc={rc}\n{out[-600:]}")
        check("门户侧已放行", m.state()["authed"] is True)
        check("确实发过注销", m.state()["logouts"] >= 1,
              f"logouts={m.state()['logouts']}")
        check("日志里有『先注销』", "先注销" in out, out[-600:])


def test_stale_auto_recovers(tmpdir):
    print("\n[10] auto 模式：直连失败后自动补一次注销并成功")
    with MockPortal("generic") as m:
        m.set_stale(True)
        cfg = m.config(tmpdir, auth_extra="logout_first = auto\n"
                                          "logout_settle = 1")
        rc, out, err = run_main(["login", "-c", cfg])
        check("auto 模式自愈成功", rc == 0, f"rc={rc}\n{out[-800:]}")
        check("门户侧已放行", m.state()["authed"] is True)
        check("确实发过注销", m.state()["logouts"] >= 1,
              f"logouts={m.state()['logouts']}")
        check("登录尝试多于 1 次（先直连后重试）",
              len([a for a in m.state()["attempts"]
                   if a.get("mode") == "form"]) >= 2,
              f"attempts={m.state()['attempts']}")


def test_stale_online_style_srun(tmpdir):
    print("\n[11] 深澜 + 门户明确报『该账号已在线』→ 注销后成功")
    with MockPortal("srun") as m:
        m.set_stale(True, style="online")
        cfg = m.config(tmpdir, vendor="auto",
                       auth_extra="logout_first = always\nlogout_settle = 1")
        rc, out, err = run_main(["login", "-c", cfg])
        check("成功", rc == 0, f"rc={rc}\n{out[-800:]}")
        check("门户侧已放行", m.state()["authed"] is True)
        modes = [a.get("mode") for a in m.state()["attempts"]]
        check("走的是深澜注销（srun_portal action=logout）",
              any(a.get("mode") == "logout" and a.get("via") == "srun_portal"
                  for a in m.state()["attempts"]), f"attempts={modes}")


def test_logout_command(tmpdir):
    print("\n[12] logout 子命令能手动下线（两个真实场景）")
    with MockPortal("generic") as m:
        # 场景一：离线态（就是"门户正常显示但上不了网"那个状态）
        # 此时探测会被劫持，门户地址能自动发现
        cfg = m.config(tmpdir)
        rc, out, err = run_main(["logout", "-c", cfg])
        check("离线态：能自动发现门户并注销", rc == 0,
              f"rc={rc}\n{out[-500:]}\n{err[-300:]}")
        check("离线态：确实发过注销请求", m.state()["logouts"] >= 1,
              f"logouts={m.state()['logouts']}")
        check("离线态：走的是页面上的注销链接", "注销" in out or "下线" in out,
              out[-400:])

        # 场景二：在线态 —— 没有重定向可循，必须在配置里给门户地址
        m.reset()
        run_main(["login", "-c", cfg])
        check("前置：已认证", m.state()["authed"] is True)
        n_before = m.state()["logouts"]
        cfg2 = m.config(tmpdir, auth_extra=f"portal_url = {m.base}/portal/login.html")
        rc2, out2, err2 = run_main(["logout", "-c", cfg2])
        check("在线态 + portal_url：也能注销", rc2 == 0,
              f"rc={rc2}\n{out2[-500:]}\n{err2[-300:]}")
        check("在线态：注销计数增加了",
              m.state()["logouts"] > n_before,
              f"{n_before} → {m.state()['logouts']}")


def test_logout_online_without_config_is_clear(tmpdir):
    print("\n[12b] 在线态但没配 portal_url：要给出可操作的提示，而不是静默失败")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir)
        run_main(["login", "-c", cfg])
        cfg2 = m.config(tmpdir, auth_extra="")
        rc, out, err = run_main(["logout", "-c", cfg2])
        check("返回明确的非 0", rc == 2, f"rc={rc}")
        check("提示里告诉用户填 portal_url",
              "portal_url" in (out + err), (out + err)[-400:])


def test_recon_reports_logout(tmpdir):
    print("\n[13] recon 能报出门户的下线入口")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir)
        rc, out, err = run_main(["recon", "-c", cfg])
        check("recon 返回 0", rc == 0, f"rc={rc}")
        check("报告了下线入口", "下线入口" in out, out[-1000:])
        check("找到了注销链接", "logout" in out, out[-1000:])


def test_config_robustness(tmpdir):
    print("\n[14] 配置健壮性：带 BOM 要能读，坏了不能崩")
    sys.path.insert(0, ROOT)
    from campus_auth import Config

    # (a) 带 BOM 的 UTF-8 —— Windows 上 PowerShell / 记事本经常这么写
    bom = os.path.join(tmpdir, "bom.ini")
    with open(bom, "wb") as fh:
        fh.write("\ufeff[auth]\nusername = zhang3\npassword = pw\n"
                 "vendor = auto\n".encode("utf-8"))
    c = Config(bom)
    check("带 BOM 的配置能解析", c.error is None, f"error={c.error}")
    check("带 BOM 时读到用户名", c.username == "zhang3", f"got={c.username!r}")

    # (b) 重复键：手改配置很容易写重，不能因此整份失效
    dup = os.path.join(tmpdir, "dup.ini")
    with open(dup, "w", encoding="utf-8") as fh:
        fh.write("[auth]\nusername = a\nusername = b\nportal_url = x\n"
                 "portal_url = http://real/\n")
    c3 = Config(dup)
    check("重复键不再让配置失效", c3.error is None, f"error={c3.error}")
    check("重复键取最后一个值", c3.username == "b", f"got={c3.username!r}")
    check("重复的 portal_url 也取最后一个",
          c3.portal_url == "http://real/", f"got={c3.portal_url!r}")

    # (c) 密码里有 % —— 插值会炸，必须关掉
    pct = os.path.join(tmpdir, "pct.ini")
    with open(pct, "w", encoding="utf-8") as fh:
        fh.write("[auth]\nusername = u\npassword = p%40ss%zz\n")
    c4 = Config(pct)
    check("密码含 % 也能解析", c4.error is None, f"error={c4.error}")
    check("密码里的 % 原样保留", c4.password == "p%40ss%zz",
          f"got={c4.password!r}")

    # (d) 彻底损坏的配置：不能抛异常，要给出可读的错误
    bad = os.path.join(tmpdir, "bad.ini")
    with open(bad, "w", encoding="utf-8") as fh:
        fh.write("这不是 ini\n随便写点什么\n")
    c2 = Config(bad)
    check("损坏配置不抛异常", True)
    check("损坏配置被记为 error", bool(c2.error), f"error={c2.error}")

    rc, out, err = run_main(["login", "-c", bad])
    check("损坏配置下 login 返回 2（而不是 traceback）",
          rc == 2 and "Traceback" not in (out + err),
          f"rc={rc}\n{(out + err)[-400:]}")

    # (e) 自救路径：坏配置上必须还能 init --force
    rc2, out2, err2 = run_main(["init", "--force", "-c", bad])
    check("坏配置上 init --force 能自救",
          rc2 == 0 and "Traceback" not in (out2 + err2),
          f"rc={rc2}\n{(out2 + err2)[-400:]}")
    check("自救后配置可解析", Config(bad).error is None)


def test_flag_order(tmpdir):
    print("\n[15] 参数顺序：-c/-v 写在子命令前面或后面都要生效")
    sys.path.insert(0, ROOT)
    from campus_auth import build_parser

    cases = [
        (["login"], "login", False, None),
        (["login", "-v"], "login", True, None),
        (["-v", "login"], "login", True, None),
        (["login", "-c", "x.ini"], "login", False, "x.ini"),
        (["-c", "x.ini", "login"], "login", False, "x.ini"),
        (["-c", "x.ini", "-v", "login"], "login", True, "x.ini"),
        (["status", "-v", "-c", "y.ini"], "status", True, "y.ini"),
    ]
    for argv, cmd, verbose, config in cases:
        ns = build_parser().parse_args(argv)
        check(f"`{' '.join(argv)}` → cmd={cmd} verbose={verbose} config={config}",
              ns.cmd == cmd and ns.verbose is verbose and ns.config == config,
              f"got cmd={ns.cmd} verbose={ns.verbose} config={ns.config}")


def _json_line(text):
    """从输出里挑出 JSON 那一行（stdout 只应该有它，但防御一下）。"""
    for ln in reversed((text or "").splitlines()):
        if ln.strip().startswith("{"):
            try:
                return json.loads(ln)
            except ValueError:
                continue
    return None


def test_status_json(tmpdir):
    print("\n[16] status --json：给 GUI 用的结构化输出")
    with MockPortal("srun") as m:
        cfg = m.config(tmpdir)

        rc, out, err = run_main(["status", "--json", "-c", cfg])
        check("离线时退出码为 1", rc == 1, f"rc={rc}")
        d = _json_line(out)
        check("输出里有合法 JSON 行", d is not None, (out or "")[-400:])
        if d:
            check("online = false", d.get("online") is False, d.get("online"))
            check("给出了门户跳转地址", bool(d.get("portal")), d.get("portal"))
            check("含 ip / gateway 字段", "ip" in d and "gateway" in d)
            check("含 logout_first 字段（GUI 要显示）", "logout_first" in d,
                  d.get("logout_first"))
            check("含 username / has_password",
                  "username" in d and "has_password" in d)

        run_main(["login", "-c", cfg])
        rc2, out2, _ = run_main(["status", "--json", "-c", cfg])
        check("在线时退出码为 0", rc2 == 0, f"rc={rc2}")
        d2 = _json_line(out2)
        check("在线时 online = true",
              d2 is not None and d2.get("online") is True,
              d2.get("online") if d2 else (out2 or "")[-200:])


def _sections(text):
    return [ln.strip() for ln in text.splitlines()
            if re.match(r"^\s*\[[^\]]+\]\s*$", ln)]


def test_portal_url_remembered(tmpdir):
    print("\n[17] 自动记住门户地址（离线探测到就写回配置）")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir)
        before = open(cfg, encoding="utf-8").read()
        check("初始 portal_url 是空的",
              re.search(r"(?m)^portal_url\s*=\s*$", before) is not None,
              [ln for ln in before.splitlines() if "portal_url" in ln])

        rc, out, err = run_main(["recon", "-c", cfg])
        after = open(cfg, encoding="utf-8").read()

        # 最重要的一条：写配置不能把文件搞坏
        check("所有段头都还在（没被正则吃掉）",
              _sections(after) == _sections(before),
              f"之前: {_sections(before)}\n之后: {_sections(after)}")
        check("portal_url 那行仍是合法键值对（没被拆成两行）",
              len([ln for ln in after.splitlines()
                   if ln.strip().startswith("portal_url")]) == 1,
              [ln for ln in after.splitlines() if "portal_url" in ln or
               ln.strip().startswith("http")])

        mm = re.search(r"(?m)^portal_url\s*=\s*(\S+)\s*$", after)
        check("portal_url 被写入且在同一行", mm is not None,
              [ln for ln in after.splitlines() if "portal_url" in ln])
        if mm:
            check("写入的是真实门户地址", m.base in mm.group(1), mm.group(1))
            check("带上了门户路径", "/portal/login.html" in mm.group(1),
                  mm.group(1))
        check("注释没被破坏", "; 门户地址" in after and "[auth]" in after)
        check("日志有提示", "已把门户地址记入配置" in (out + err),
              (out + err)[-300:])

        # 再跑一次：地址没变，不该重复写
        rc2, out2, err2 = run_main(["recon", "-c", cfg])
        check("第二次不重复写（地址没变）",
              "已把门户地址记入配置" not in (out2 + err2),
              (out2 + err2)[-300:])

        # 关键：现在在线也能注销了（配置里有地址了）
        rcL, outL, errL = run_main(["login", "-c", cfg])
        check("前置：能正常认证（说明配置没被写坏）",
              m.state()["authed"] is True,
              f"rc={rcL}\n{(outL + errL)[-400:]}")
        n0 = m.state()["logouts"]
        rc3, out3, err3 = run_main(["logout", "-c", cfg])
        check("在线时 logout 现在能成功（这就是修的东西）", rc3 == 0,
              f"rc={rc3}\n{(out3 + err3)[-400:]}")
        check("确实发出注销", m.state()["logouts"] > n0,
              f"{n0} → {m.state()['logouts']}")


def test_offline_keyword(tmpdir):
    print("\n[18] 门户用『离线』当注销按钮时也要认得")
    sys.path.insert(0, ROOT)
    from campus_auth import find_logout_targets

    # 某高校那套卓智(Toplion)门户，下线按钮写的是"离线"，
    # 而且是一个 GET 提交的 form（application.js 会把 method 改成 GET）。
    html = ('<form id="command" action="/webauth.do;JSESSIONID-BOSS-1=ABC?x=1"'
            ' method="GET">'
            '<input type="hidden" name="wlanacname" value="TEST-AC">'
            '<input type="submit" name="command" value="离线">'
            '<input type="submit" name="command" value="修改密码">'
            '</form>'
            '<a href="/webauth.do?action=logout">离线</a>')
    ts = find_logout_targets(html, "http://10.99.0.1:8888/webauth.do")
    check("认得『离线』这个下线按钮",
          any("离线" in t[2] for t in ts), ts)
    check("不会把『修改密码』误判成注销",
          not any("修改密码" in t[2] for t in ts), ts)
    check("找到了 form 提交目标",
          any(t[0] == "form" and "webauth.do" in t[1] for t in ts), ts)
    check("也认得链接形式的下线入口",
          any(t[0] == "link" and "logout" in t[1] for t in ts), ts)


def test_toplion_logout(tmpdir):
    print("\n[19] 卓智 Toplion：注销走 wispr 地址，不走废弃的 webdisconn")
    sys.path.insert(0, ROOT)
    from campus_auth import derive_logout_url, wispr_logout_url, PortalInfo

    real = ("http://10.99.0.1:8888/webauth.do?wlanacip=10.99.0.1"
            "&wlanacname=TEST-AC&wlanuserip=192.168.1.100"
            "&mac=aa:bb:cc:dd:ee:02&vlan=0&url=http://10.99.0.1")
    p = PortalInfo(real)
    p.final_url = real

    # 从真实页面结构里挑注销地址（tservertypeid=axe）
    p.html = ('<input id="tservertypeid" type="hidden" value="axe" />'
              '<input id="tserverip" type="hidden" value="10.99.0.1" />')
    w = wispr_logout_url(p)
    check("axe 品牌挑出 userlogout.massrv", w is not None
          and "userlogout.massrv?pap=0" in w, w)

    p.html = ('<input id="tservertypeid" value="ruckus">'
              '<input id="tserverip" value="10.0.0.9">')
    w2 = wispr_logout_url(p)
    check("ruckus 品牌走 :9997/logout",
          w2 is not None and "10.0.0.9:9997/logout" in w2, w2)

    p.html = '<input id="tservertypeid" value="unknownbrand">'
    check("不认识的品牌返回 None（不乱试）", wispr_logout_url(p) is None)

    p.html = "<html>没有 tservertypeid</html>"
    check("页面里没有该字段时返回 None", wispr_logout_url(p) is None)

    # 废弃写法的推导仍然可用（但不再是首选）
    p.html = ""
    d = derive_logout_url(p)
    check("webdisconn 仍能推导（留作兜底）",
          d is not None and "webdisconn.do" in d, d)
    other = PortalInfo("http://10.0.0.1/portal/login.html?x=1")
    other.final_url = other.url
    check("别的门户 webdisconn 返回 None", derive_logout_url(other) is None)

    # 端到端
    with MockPortal("toplion") as m:
        cfg = m.config(tmpdir)
        rc, out, err = run_main(["login", "-c", cfg])
        check("能正常登录", m.state()["authed"] is True,
              f"rc={rc}\n{(out + err)[-500:]}")
        check("指纹识别为卓智",
              "卓智" in (out + err) or "toplion" in (out + err).lower(),
              (out + err)[-400:])

        n0 = m.state()["logouts"]
        rc2, out2, err2 = run_main(["logout", "-c", cfg])
        check("logout 成功", rc2 == 0, f"rc={rc2}\n{(out2 + err2)[-500:]}")
        st = m.state()
        check("走的是 wispr 地址（不是废弃的 webdisconn）",
              any(a.get("via") == "wispr_axe" for a in st["attempts"]),
              [a.get("via") for a in st["attempts"]])
        check("没有去碰废弃接口",
              not any(a.get("via") == "webdisconn" for a in st["attempts"]),
              [a.get("via") for a in st["attempts"]])
        check("注销计数增加", st["logouts"] > n0, f"{n0} → {st['logouts']}")
        check("门户侧确实被下线了", st["authed"] is False, st["authed"])
        check("日志说注销成功", "注销成功" in (out2 + err2),
              (out2 + err2)[-300:])


def test_logout_false_success(tmpdir):
    print("\n[20] 门户回'下线成功'但实际没掉线 → 必须判失败（不能误报）")
    with MockPortal("toplion") as m:
        cfg = m.config(tmpdir)
        run_main(["login", "-c", cfg])
        check("前置：已在线", m.state()["authed"] is True)

        m.set_fake_wispr(True)
        rc, out, err = run_main(["logout", "-c", cfg])
        check("判为失败（不是假成功）", rc != 0, f"rc={rc}\n{(out + err)[-400:]}")
        check("说明原因：门户说成功但网络仍在线",
              "仍然在线" in (out + err) or "没真生效" in (out + err),
              (out + err)[-400:])
        check("门户侧其实没被下线", m.state()["authed"] is True)

        # 关掉假开关，恢复正常就应该真的成功
        m.set_fake_wispr(False)
        rc2, out2, err2 = run_main(["logout", "-c", cfg])
        check("恢复正常后注销成功", rc2 == 0, f"rc={rc2}\n{(out2 + err2)[-400:]}")
        check("这次复验过掉线", "复验" in (out2 + err2), (out2 + err2)[-300:])
        check("门户侧确实下线了", m.state()["authed"] is False)


def test_integrity(tmpdir):
    print("\n[21] 防伪自检：原件能验过，被改过必须识破")
    sys.path.insert(0, ROOT)
    import campus_auth as ca
    import shutil
    import subprocess

    # 1) 摘要算法要稳定：同一个文件算两次必须一样
    d1, d2 = ca.self_digest(), ca.self_digest()
    check("摘要算法稳定（两次一致）", d1 == d2 and bool(d1), d1)
    check("摘要是 64 位十六进制",
          len(d1 or "") == 64 and all(c in "0123456789abcdef" for c in d1), d1)

    # 2) 工作副本应该是"原件"（已盖章且没改过）
    st, detail = ca.verify_integrity()
    check("工作副本自检通过", st == "ok", f"{st}: {detail}")

    # 3) 署名必须是印章里那个
    check("署名已写入 WATERMARK",
          ca.WATERMARK == "Sakura的大肥鱼制作Q2145967496", ca.WATERMARK)

    # 4) 动过的副本必须被识破——用子进程跑才是真实行为。
    #    在同一进程里调 verify_integrity 会用内存里的常量，
    #    测不出"摘要值被删掉"这种情况。
    py = sys.executable
    src = os.path.join(ROOT, "campus_auth.py")
    real_hash = ca.SELF_HASH
    copy = os.path.join(tmpdir, "campus_auth.py")

    def verify_copy(label, mutate, expect_rc):
        shutil.copy2(src, copy)
        if mutate:
            with open(copy, "r", encoding="utf-8") as fh:
                t = fh.read()
            with open(copy, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(mutate(t))
        r = subprocess.run([py, copy, "verify"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           cwd=tmpdir, timeout=90)
        check(f"{label} → 退出码 {expect_rc}", r.returncode == expect_rc,
              f"rc={r.returncode}\n{((r.stdout or '') + (r.stderr or ''))[-300:]}")

    verify_copy("原件", None, 0)
    verify_copy("偷换署名", lambda t: t.replace(ca.WATERMARK, "张三出品"), 2)
    verify_copy("改一行逻辑",
                lambda t: t.replace("logout_settle", "logout_settleX", 1), 2)
    verify_copy("只加一个空格",
                lambda t: t.replace("def main(", "def  main(", 1), 2)
    verify_copy("把摘要删掉（装作没盖章）",
                lambda t: t.replace(real_hash, ""), 3)

    # 5) 换行符被编辑器改成 CRLF 不该误报（否则人人都被冤枉）
    shutil.copy2(src, copy)
    with open(copy, "r", encoding="utf-8", newline="") as fh:
        t = fh.read()
    with open(copy, "w", encoding="utf-8", newline="") as fh:
        fh.write(t.replace("\n", "\r\n"))
    st2, _ = ca.verify_integrity(copy)
    check("CRLF 版本不误报", st2 == "ok", st2)


def test_json_stdout_pure(tmpdir):
    print("\n[22] --json 的 stdout 必须是纯 JSON（日志一律走 stderr）")
    import json as _json
    import subprocess

    script = os.path.join(ROOT, "campus_auth.py")
    with MockPortal("generic") as m:
        cfg = m.config(tmpdir)
        for cmd, keys in (("status", ("online",)),
                          ("verify", ("status", "watermark"))):
            r = subprocess.run(
                [sys.executable, script, cmd, "--json", "-c", cfg],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", cwd=tmpdir, timeout=90)
            raw = (r.stdout or "").strip()
            # 唯一真正的不变量：**整份 stdout 就是一个 JSON 文档**。
            # 当年 GUI 状态检测坏掉，就是因为自检横幅被打印在 JSON 前面，
            # 调用方 json.loads 直接炸。这条断言能钉死它。
            try:
                payload = _json.loads(raw)
                parsed = True
            except Exception:
                payload, parsed = None, False
            check(f"{cmd} --json 的 stdout 整体能解析", parsed, repr(raw[:300]))
            # stdout 里不该出现带时间戳的日志行
            check(f"{cmd} 的 stdout 没混进日志",
                  " INFO " not in raw and " ERROR " not in raw, repr(raw[:200]))
            if parsed:
                check(f"{cmd} --json 里带 {keys[0]}",
                      all(k in payload for k in keys), sorted(payload))

        # 日志没丢，只是换到了 stderr（status 会打自检横幅）
        r2 = subprocess.run(
            [sys.executable, script, "status", "--json", "-c", cfg],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", cwd=tmpdir, timeout=90)
        check("横幅改到了 stderr",
              "campus_auth v" in (r2.stderr or ""),
              repr((r2.stderr or "")[:200]))

    # C# 侧的护栏：GUI 必须用"stdout/stderr 分开收"的那个方法。
    # 合并收（RunCapture）会让日志混进 JSON，状态检测直接坏掉——踩过一次。
    core = os.path.join(ROOT, "launcher", "CampusCore.cs")
    gui = os.path.join(ROOT, "launcher", "CampusGui.cs")
    if os.path.isfile(core) and os.path.isfile(gui):
        with open(core, "r", encoding="utf-8") as fh:
            core_src = fh.read()
        with open(gui, "r", encoding="utf-8") as fh:
            gui_src = fh.read()
        check("CampusCore 里存在 RunCaptureJson",
              "RunCaptureJson" in core_src)
        check("GUI 解析状态用的是 RunCaptureJson（不是合并版的 RunCapture）",
              'RunCaptureJson(new string[] { "status", "--json" }' in gui_src,
              "有人把 RefreshStatus 改回 RunCapture 了")


def main():
    import tempfile
    print("=" * 62)
    print(" campus_auth 端到端测试（真实 HTTP 假门户）")
    print("=" * 62)
    with tempfile.TemporaryDirectory() as tmpdir:
        for fn in (test_autoform, test_already_online, test_wrong_password,
                   test_srun, test_srun_forced_autofallback, test_recon,
                   test_watch, test_stale_never_fails,
                   test_stale_always_succeeds, test_stale_auto_recovers,
                   test_stale_online_style_srun, test_logout_command,
                   test_logout_online_without_config_is_clear,
                   test_recon_reports_logout, test_config_robustness,
                   test_flag_order, test_status_json,
                   test_portal_url_remembered, test_offline_keyword,
                   test_toplion_logout, test_logout_false_success,
                   test_integrity, test_json_stdout_pure):
            try:
                fn(tmpdir)
            except Exception as e:
                check(f"{fn.__name__} 抛异常", False, repr(e))

    print("\n" + "=" * 62)
    print(f" 通过 {len(PASSED)} 项，失败 {len(FAILED)} 项")
    for name, detail in FAILED:
        print(f"   ✗ {name}: {str(detail)[:200]}")
    print("=" * 62)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
