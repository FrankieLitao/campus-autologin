#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 campus.exe 用的图标 campus.ico（用 Pillow，纯本地绘制）。"""

import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
S = 512                       # 先画大图再缩，边缘更干净


def main():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 竖向蓝色渐变
    grad = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(grad)
    top = (0x2F, 0x80, 0xED)          # #2F80ED
    bot = (0x14, 0x3C, 0x8C)          # #143C8C
    for y in range(S):
        t = y / float(S - 1)
        gd.line(
            [(0, y), (S, y)],
            fill=(int(top[0] + (bot[0] - top[0]) * t),
                  int(top[1] + (bot[1] - top[1]) * t),
                  int(top[2] + (bot[2] - top[2]) * t), 255),
        )

    # 圆角矩形遮罩
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, S - 1, S - 1], radius=int(S * 0.22), fill=255)
    img.paste(grad, (0, 0), mask)

    # 白色对勾
    d = ImageDraw.Draw(img)
    w = int(S * 0.085)
    pts = [(int(S * 0.25), int(S * 0.53)),
           (int(S * 0.43), int(S * 0.71)),
           (int(S * 0.76), int(S * 0.31))]
    d.line(pts, fill=(255, 255, 255, 255), width=w, joint="curve")
    for p in pts:                      # 把两个端点也补圆，别留尖角
        d.ellipse([p[0] - w // 2, p[1] - w // 2,
                   p[0] + w // 2, p[1] + w // 2], fill=(255, 255, 255, 255))

    out = os.path.join(HERE, "campus.ico")
    img.save(out, format="ICO",
             sizes=[(256, 256), (128, 128), (64, 64),
                    (48, 48), (32, 32), (16, 16)])
    print("已生成图标: %s (%d 字节)" % (out, os.path.getsize(out)))


if __name__ == "__main__":
    main()
