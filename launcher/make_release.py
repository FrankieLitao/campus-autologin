#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打发行包。**只用白名单，并在压缩前强制做一遍敏感信息扫描。**

为什么要有这个脚本：以前是在 shell 里手拼 Copy-Item 打包的，
结果把 config.ini（含真实账号密码）和 campus_auth.log 混进了发行包，
差点发出去。手拼命令太容易漏，改成脚本 + 硬闸门。

用法：
    python launcher/make_release.py --out D:\\dpgzq\\dist
    python launcher/make_release.py --out DIR --python-zip py.zip   # 免安装版
    python launcher/make_release.py --out DIR --deny-file .release-deny.txt

扫描规则（任一命中就中止，绝不产出压缩包）：
    1. 文件名黑名单：config.ini / *.log / *.bak / *.pyc / __pycache__
    2. 正文里出现硬编码的 Windows 用户目录绝对路径（盘符 + 用户目录）
    3. 正文里出现 --deny-file 里列出的字串
       （自己的账号、MAC、门户地址等放在那个文件里，别写进这个脚本——
         否则脚本本身就泄露了。该文件不会被复制进包。）
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# 只有这些顶层文件能进包
ALLOW_FILES = [
    "campus_auth.py", "campus.cmd", "campus.exe", "CampusAuth.exe",
    "README.md", "SHA256SUMS.txt",
]
# 这些目录整个进包（内部再过滤黑名单）
ALLOW_DIRS = ["tests", "launcher", "docs"]

# 永不进包
DENY_NAMES = {"config.ini", "campus_auth.log", "SHA256SUMS.txt.tmp"}
DENY_EXT = (".log", ".bak", ".pyc", ".pyo", ".db", ".tmp")
DENY_DIRS = {"__pycache__", ".git", ".vscode"}
DENY_SUBSTR = ("before-scrub",)

# 硬编码的个人目录绝对路径，例如盘符 + 用户目录 + 用户名。
# 模式**拼出来**而不是直接写字面量：否则扫描器会命中它自己，
# 变成"闸门把自己的规则当成脏数据"，第一次跑就自锁了。
# 分隔符两种写法都要认：反斜杠和正斜杠（有人习惯用后者）。
_SEP = re.escape("\\")
USERPATH_RE = re.compile(
    r"[A-Za-z]:" + r"[\\/]?" + "Users" + r"[\\/]?[^\\/\s\"']+", re.I)

TEXT_EXT = (".py", ".md", ".cmd", ".bat", ".cs", ".txt", ".ini", ".js",
            ".json", ".yml", ".yaml")


def read_text(path):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def is_denied_name(name):
    if name in DENY_NAMES:
        return True
    if name.lower().endswith(DENY_EXT):
        return True
    return any(s in name for s in DENY_SUBSTR)


def build(out_dir, python_zip=None, verbose=True):
    pkg = os.path.join(out_dir, "campus-autologin")

    if verbose:
        print(f"[1/4] 重建目录 {pkg}")
    if os.path.isdir(pkg):
        shutil.rmtree(pkg)
    os.makedirs(pkg)

    # ---- 复制白名单文件 ----
    copied = []
    for f in ALLOW_FILES:
        src = os.path.join(ROOT, f)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(pkg, f))
            copied.append(f)

    for d in ALLOW_DIRS:
        src_dir = os.path.join(ROOT, d)
        if not os.path.isdir(src_dir):
            continue
        for base, dirs, files in os.walk(src_dir):
            dirs[:] = [x for x in dirs if x not in DENY_DIRS]
            rel = os.path.relpath(base, ROOT)
            tgt_dir = os.path.join(pkg, rel)
            os.makedirs(tgt_dir, exist_ok=True)
            for fn in sorted(files):
                if is_denied_name(fn) or fn.startswith("."):
                    continue
                shutil.copy2(os.path.join(base, fn), os.path.join(tgt_dir, fn))
                copied.append(os.path.join(rel, fn))

    # ---- 便携 Python ----
    if python_zip:
        if verbose:
            print(f"[2/4] 内置便携 Python: {os.path.basename(python_zip)}")
        py_dir = os.path.join(pkg, "python")
        os.makedirs(py_dir, exist_ok=True)
        with zipfile.ZipFile(python_zip) as z:
            z.extractall(py_dir)
        copied.append("python/ (内置解释器)")
    elif verbose:
        print("[2/4] 不内置 Python（对方需自备）")

    # ---- 兜底：扫掉任何不在白名单里的东西 ----
    allowed_top = set(ALLOW_FILES) | set(ALLOW_DIRS) | {"python"}
    for name in os.listdir(pkg):
        if name not in allowed_top:
            victim = os.path.join(pkg, name)
            if verbose:
                print(f"      ! 清掉白名单外的: {name}")
            shutil.rmtree(victim) if os.path.isdir(victim) else os.remove(victim)

    return pkg, copied


def scan(pkg, deny_strings, verbose=True):
    """返回问题列表。空列表 = 干净。"""
    problems = []
    for base, dirs, files in os.walk(pkg):
        dirs[:] = [d for d in dirs if d not in DENY_DIRS]
        for fn in files:
            p = os.path.join(base, fn)
            rel = os.path.relpath(p, pkg).replace("\\", "/")
            if is_denied_name(fn):
                problems.append(f"黑名单文件: {rel}")
                continue
            if not fn.lower().endswith(TEXT_EXT):
                continue
            text = read_text(p)
            for m in USERPATH_RE.finditer(text):
                line = text[:m.start()].count("\n") + 1
                problems.append(
                    f"硬编码个人路径: {rel}:{line}  {m.group(0)[:60]}")
            for s in deny_strings:
                if s and s in text:
                    line = text[:text.index(s)].count("\n") + 1
                    problems.append(f"敏感字串命中: {rel}:{line}  {s[:40]}")
    return problems


def write_sums(pkg):
    lines = []
    for base, dirs, files in os.walk(pkg):
        dirs[:] = [d for d in dirs if d not in DENY_DIRS]
        for fn in sorted(files):
            if fn == "SHA256SUMS.txt" or is_denied_name(fn):
                continue
            p = os.path.join(base, fn)
            rel = os.path.relpath(p, pkg).replace("\\", "/")
            with open(p, "rb") as fh:
                lines.append(f"{hashlib.sha256(fh.read()).hexdigest()}  {rel}")
    lines.sort(key=lambda s: s.split("  ", 1)[1])
    out = os.path.join(pkg, "SHA256SUMS.txt")
    with io.open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# campus_auth 发行包校验和\n"
                 "# 校验方法：certutil -hashfile <文件> SHA256\n")
        fh.write("\n".join(lines) + "\n")
    return len(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="打发行包（带安全闸门）")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--python-zip", default=None,
                    help="嵌入式 Python 的 zip（给了就打成免安装版）")
    ap.add_argument("--deny-file", default=None,
                    help="每行一个敏感字串（自身不进包）")
    ap.add_argument("--zip", action="store_true", help="顺便压成 .zip")
    args = ap.parse_args(argv)

    deny = []
    if args.deny_file and os.path.isfile(args.deny_file):
        deny = [l.strip() for l in read_text(args.deny_file).splitlines()
                if l.strip() and not l.startswith("#")]
        print(f"  从 {args.deny_file} 读入 {len(deny)} 条敏感字串")

    pkg, copied = build(args.out, args.python_zip)

    print("[3/4] 敏感信息扫描")
    problems = scan(pkg, deny)
    if problems:
        print(f"\n  ✗ 发现 {len(problems)} 处问题，**中止打包**：")
        for p in problems[:40]:
            print(f"      {p}")
        if len(problems) > 40:
            print(f"      …还有 {len(problems) - 40} 处")
        print("\n  修掉之后重跑。这一关就是为了防止把私人数据发出去。")
        return 2
    n_files = sum(len(f) for _, _, f in os.walk(pkg))
    print(f"  ✓ 干净（{n_files} 个文件）")

    n = write_sums(pkg)
    print(f"  ✓ 已生成 SHA256SUMS.txt（{n} 个文件）")

    if args.zip:
        print("[4/4] 压缩")
        zpath = os.path.join(args.out, "campus-autologin.zip")
        if os.path.exists(zpath):
            os.remove(zpath)
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for base, dirs, files in os.walk(pkg):
                dirs[:] = [d for d in dirs if d not in DENY_DIRS]
                for fn in files:
                    p = os.path.join(base, fn)
                    z.write(p, os.path.relpath(p, args.out))
        size = os.path.getsize(zpath) / 1048576
        print(f"  ✓ {zpath}  {size:.2f} MB")
    else:
        print("[4/4] 跳过压缩")
    return 0


if __name__ == "__main__":
    sys.exit(main())
