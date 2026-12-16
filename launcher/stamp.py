#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给 campus_auth 盖章：写入署名水印 + 自检摘要。

用法：
    python launcher/stamp.py                       # 用现有署名重新盖章
    python launcher/stamp.py "署名文字"             # 换署名再盖章
    python launcher/stamp.py --check               # 只校验，不写

它做四件事：
    1. 把署名写进 campus_auth.py 的 WATERMARK
    2. 算 campus_auth.py 自身的 SHA256 写回 SELF_HASH，并记下 BUILD_TIME
    3. 把署名同步进 launcher/CampusGui.cs（界面标题/状态栏用）
    4. 生成 SHA256SUMS.txt，别人可以拿它核对整包有没有被动过

⚠️ 为什么摘要不自我循环：
    SELF_HASH 的值在计算前会被"挖空"（见 campus_auth.self_digest）。
    所以把摘要写进文件不会改变摘要本身。两边算法必须保持一致，
    这个脚本的最后一步会自校验一遍，对不上就报错。
"""

import hashlib
import io
import os
import re
import sys
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TARGET = os.path.join(ROOT, "campus_auth.py")
GUI_CS = os.path.join(HERE, "CampusGui.cs")
ASSEMBLY_CS = os.path.join(HERE, "AssemblyInfo.cs")
SUMS = os.path.join(ROOT, "SHA256SUMS.txt")

STAMP_FIELDS = ("SELF_HASH", "BUILD_TIME")


def read_text(path):
    with io.open(path, "r", encoding="utf-8", newline="") as fh:
        return fh.read().replace("\r\n", "\n").replace("\r", "\n")


def write_text(path, text):
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def blank_stamp_fields(text):
    """把 SELF_HASH / BUILD_TIME 的值挖空。

    整行替换——不用 `[^"]*` 那种局部匹配。踩过坑：占位符写成
    `"0" * 64` 时，局部匹配只吃掉 `"0"`，尾巴 ` * 64` 留着，
    结果摘要被乘了 64 遍，自检永远不过。
    """
    for fn in STAMP_FIELDS:
        text = re.sub(r'(?m)^(%s\s*=).*$' % fn,
                      lambda m: m.group(1) + ' ""', text)
    return text


def digest_of(text):
    return hashlib.sha256(blank_stamp_fields(text).encode("utf-8")).hexdigest()


def set_field(text, name, value):
    safe = value.replace('"', '\\"')
    new, n = re.subn(r'(?m)^(%s\s*=).*$' % name,
                     lambda m: m.group(1) + ' "%s"' % safe, text)
    if n == 0:
        raise SystemExit(f"✗ 在 campus_auth.py 里找不到 {name} 那一行，无法盖章")
    return new


def set_watermark_in_cs(text, watermark):
    """把 C# 里的 Watermark 常量换掉。"""
    new, n = re.subn(r'(const\s+string\s+Watermark\s*=\s*")[^"]*(")',
                     lambda m: m.group(1) + watermark + m.group(2), text)
    return new, n


def set_watermark_in_assemblyinfo(text, watermark):
    """把 exe 元数据里的署名换掉（属性→详细信息 能看到的那几项）。"""
    n = 0
    for attr in ("AssemblyDescription", "AssemblyCompany",
                 "AssemblyCopyright", "AssemblyTrademark"):
        text, c = re.subn(
            r'(\[assembly:\s*%s\(")[^"]*("\)\])' % attr,
            lambda m: m.group(1) + watermark + m.group(2), text)
        n += c
    return text, n


def collect_files():
    """要写进 SHA256SUMS.txt 的文件（只收真正发布的东西）。"""
    out = []
    skip_dirs = {"__pycache__", ".git"}
    skip_ext = (".pyc", ".log", ".bak")
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in skip_dirs
                   and not d.startswith("_backup")]
        for fn in sorted(files):
            # ".log" in fn 而不是 endswith(".log")：轮转后的
            # campus_auth.log.1 / .2 也得排除，否则 88MB 的历史日志
            # 会被算进校验清单，清单又慢又没意义。
            if fn.endswith(skip_ext) or ".log" in fn or fn.startswith("."):
                continue
            if fn.startswith("config.ini"):
                continue          # 配置文件含私人账号，不进校验清单
            p = os.path.join(base, fn)
            rel = os.path.relpath(p, ROOT).replace("\\", "/")
            if rel == "SHA256SUMS.txt":
                continue          # 清单不包含自己
            out.append((rel, p))
    return sorted(out)


def current_watermark():
    m = re.search(r'(?m)^WATERMARK\s*=\s*"([^"]*)"', read_text(TARGET))
    return m.group(1) if m else ""


def do_check():
    """只校验：campus_auth.py 的 SELF_HASH 对不对。"""
    text = read_text(TARGET)
    m = re.search(r'(?m)^SELF_HASH\s*=\s*"([^"]*)"', text)
    stamped = m.group(1) if m else ""
    actual = digest_of(text)
    print(f"  署名    : {current_watermark()}")
    print(f"  已盖摘要: {stamped[:32]}…")
    print(f"  实际摘要: {actual[:32]}…")
    if not stamped or set(stamped) <= {"0"}:
        print("  ➖ 还没盖章")
        return 3
    if stamped == actual:
        print("  ✅ 一致，文件是原件")
        return 0
    print("  ❌ 不一致——文件被改过，或盖章后又被编辑过")
    print("     改过就重新盖：python launcher/stamp.py")
    return 2


def gen_sums_here(start_dir):
    """给任意目录生成 SHA256SUMS.txt（发行包用，会覆盖到内置便携 Python）。

    和 collect_files() 的区别：那个只扫源码根目录，这个可以指向发行包。
    """
    skip_dirs = {"__pycache__", ".git"}
    lines = []
    for base, dirs, files in os.walk(start_dir):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fn in sorted(files):
            if fn.endswith((".pyc", ".log", ".bak")) or fn.startswith("."):
                continue
            if fn.startswith("config.ini") or fn == "SHA256SUMS.txt":
                continue
            p = os.path.join(base, fn)
            rel = os.path.relpath(p, start_dir).replace("\\", "/")
            with open(p, "rb") as fh:
                h = hashlib.sha256(fh.read()).hexdigest()
            lines.append(f"{h}  {rel}")
    lines.sort(key=lambda s: s.split("  ", 1)[1])
    out = os.path.join(start_dir, "SHA256SUMS.txt")
    header = ("# campus_auth 发行包校验和\n"
              "# 校验方法：certutil -hashfile <文件> SHA256\n")
    write_text(out, header + "\n".join(lines) + "\n")
    return out, len(lines)


def main(argv):
    # --sums-here [目录]：只生成校验和，不碰水印/摘要（给发行包用）
    if "--sums-here" in argv:
        i = argv.index("--sums-here")
        target = argv[i + 1] if len(argv) > i + 1 and not argv[i + 1].startswith("-") else os.getcwd()
        out, n = gen_sums_here(target)
        print(f"  ✓ 已生成 {out}（{n} 个文件）")
        return 0

    if "--check" in argv:
        return do_check()
    args = [a for a in argv if not a.startswith("-")]
    watermark = args[0] if args else current_watermark()
    if not watermark:
        raise SystemExit('✗ 没给署名。用法：python launcher/stamp.py "署名文字"')

    text = read_text(TARGET)
    text = set_field(text, "WATERMARK", watermark)
    # 先挖空再算，然后填回去——顺序不能反
    text = blank_stamp_fields(text)
    digest = digest_of(text)
    text = set_field(text, "SELF_HASH", digest)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    text = set_field(text, "BUILD_TIME", now)
    write_text(TARGET, text)

    # 自校验：写完再按运行时的算法验一遍，对不上说明两边算法不一致
    fresh = read_text(TARGET)
    if digest_of(fresh) != digest:
        raise SystemExit("✗ 盖章后自校验失败：写入算法和 campus_auth.self_digest 不一致")

    print(f"  署名    : {watermark}")
    print(f"  摘要    : {digest[:32]}…")
    print(f"  时间    : {now}")

    # 同步给 C# 界面
    if os.path.exists(GUI_CS):
        cs = read_text(GUI_CS)
        cs_new, n = set_watermark_in_cs(cs, watermark)
        if n:
            write_text(GUI_CS, cs_new)
            print(f"  ✓ 已同步署名到 {os.path.relpath(GUI_CS, ROOT)}（{n} 处）")
        else:
            print("  – CampusGui.cs 里没有 Watermark 常量，跳过")

    # 同步给 exe 元数据
    if os.path.exists(ASSEMBLY_CS):
        ai = read_text(ASSEMBLY_CS)
        ai_new, n = set_watermark_in_assemblyinfo(ai, watermark)
        if n:
            write_text(ASSEMBLY_CS, ai_new)
            print(f"  ✓ 已同步署名到 {os.path.relpath(ASSEMBLY_CS, ROOT)}（{n} 处）")
        else:
            print("  – AssemblyInfo.cs 里没有可替换的署名项，跳过")

    # 生成整包校验和
    lines = []
    for rel, p in collect_files():
        with open(p, "rb") as fh:
            h = hashlib.sha256(fh.read()).hexdigest()
        lines.append(f"{h}  {rel}")
    header = (f"# campus_auth {watermark}\n"
              f"# 生成时间 {now}\n"
              f"# 校验方法：certutil -hashfile <文件> SHA256\n")
    write_text(SUMS, header + "\n".join(lines) + "\n")
    print(f"  ✓ 已生成 {os.path.relpath(SUMS, ROOT)}（{len(lines)} 个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
