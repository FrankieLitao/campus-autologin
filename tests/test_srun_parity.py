#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Srun(SRBX1) 编码的差分测试 —— 把 campus_auth.py 的 Python 移植，
和 tests/srun_ref.js 里逐行照抄原版门户 JS 的参考实现，在随机输入上对拍。

这是本次交付里最重要的一道验证：加密/编码这类东西"看着对"不算数，
必须有一位不差的对照。之所以能对拍，是因为 JS 的位运算语义（int32 回绕、
>>> 无符号右移）和 Python 的无界整数并不一样，移植时最容易错的就是这里。

用法：
    python tests/test_srun_parity.py
    NODE_BIN=/path/to/node python tests/test_srun_parity.py
"""

from __future__ import annotations

import json
import os
import random
import shutil
import string
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from campus_auth import srun_encode_info, srun_encode, srun_base64  # noqa: E402

# DSH 自带的 node（本机 PATH 上没有 node 时的兜底）。
# 用 ~ 展开，别写死用户名——写死了别人拿到就跑不了，也会泄露自己的路径。
DSH_NODE = os.path.join(
    os.path.expanduser("~"), ".dsh", "dsh-runtimes", "dsh-primary-runtime",
    "dependencies", "node", "bin", "node.exe")


def find_node():
    for cand in (os.environ.get("NODE_BIN"), shutil.which("node"),
                 shutil.which("nodejs"), DSH_NODE):
        if cand and os.path.isfile(cand):
            return cand
    return None


def make_cases():
    rnd = random.Random(20260107)
    alpha = string.ascii_letters + string.digits + "{}[]\":,.@#-_ /+="
    cases = []

    # 1) 边界长度：0..40，覆盖分组补齐（4 字节对齐）的每个余数
    for n in range(0, 41):
        s = "".join(rnd.choice(alpha) for _ in range(n))
        cases.append({"str": s, "key": "TESTTOKEN0123456789", "why": f"len={n}"})

    # 2) 短 key：原版 JS 里 `if (k.length < 4) k.length = 4` 会用 undefined
    #    补齐（位运算里等于 0）——这是移植时最容易漏的分支
    for klen in range(0, 6):
        key = "k" * klen
        cases.append({"str": "hello world", "key": key,
                      "why": f"shortkey len={klen}"})
        cases.append({"str": "a", "key": key, "why": f"shortkey len={klen}"})

    # 3) 长 key / 长文本
    cases.append({"str": "x" * 300, "key": "T" * 64, "why": "long"})

    # 4) 真实形态：srun 的 info JSON
    cases.append({
        "str": json.dumps({"username": "20230001", "password": "p@ss w0rd!",
                           "ip": "10.11.22.33", "acid": "1",
                           "enc_ver": "srun_bx1"},
                          separators=(",", ":"), ensure_ascii=False),
        "key": "TESTTOKEN0123456789",
        "why": "real info json",
    })

    # 5) 随机混杂
    for _ in range(30):
        n = rnd.randint(1, 120)
        cases.append({"str": "".join(rnd.choice(alpha) for _ in range(n)),
                      "key": "".join(rnd.choice(alpha) for _ in range(
                          rnd.randint(1, 40))),
                      "why": "random"})
    return cases


def py_impl(case):
    return srun_encode_info(case["str"], case["key"])


def main():
    node = find_node()
    if not node:
        print("跳过：找不到 node，无法做差分对拍（设置 NODE_BIN 环境变量）")
        return 2

    cases = make_cases()
    print(f"对拍 {len(cases)} 个用例（node = {node}）")

    payload = json.dumps([{"str": c["str"], "key": c["key"]} for c in cases])
    ref_js = os.path.join(HERE, "srun_ref.js")
    try:
        p = subprocess.run([node, ref_js, payload], capture_output=True,
                           timeout=120)
    except OSError as e:
        print(f"跳过：无法启动 node（{e}）")
        return 2
    if p.returncode != 0:
        print("node 参考实现报错:")
        print((p.stderr or b"").decode("utf-8", "replace")[:2000])
        return 1

    ref = json.loads(p.stdout.decode("utf-8"))
    bad = 0
    for c, r in zip(cases, ref):
        mine = py_impl(c)
        if mine != r:
            bad += 1
            if bad <= 5:
                print(f"\n✗ 不一致 [{c['why']}]")
                print(f"   str   = {c['str'][:60]!r}"
                      f"{'…' if len(c['str']) > 60 else ''}")
                print(f"   key   = {c['key'][:40]!r}")
                print(f"   JS    = {r}")
                print(f"   py    = {mine}")

    if bad:
        print(f"\n对拍失败：{bad}/{len(cases)} 个用例不一致")
        return 1

    # 额外钉住自定义字母表（防止把标准 base64 当对）：标准 "AA==" 里
    # 索引0 的 'A' 在深澜字母表里是 'L'，索引63 的 '/' 是 'A'，
    # 所以 b"\x00" 是 "LL=="，b"\xff" 是 "Av=="。
    assert srun_base64(b"\x00") == "LL==", srun_base64(b"\x00")
    assert srun_base64(b"\xff") == "Av==", srun_base64(b"\xff")
    assert srun_base64(b"") == "", srun_base64(b"")
    assert srun_encode("", "k") == b""

    print(f"✓ 全部 {len(cases)} 个用例与 JS 参考实现逐位一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
