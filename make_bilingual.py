#!/usr/bin/env python3
"""把中文译文合成中文字幕和阿中对照字幕，并检查有没有漏译、错位。
用法: make_bilingual.py <名字.ar.srt> <名字.zh.txt>
zh.txt 每行一条，格式为「序号<Tab>译文」，序号和 ar.srt 一一对应。"""
import re, sys
from pathlib import Path

ar, zh = Path(sys.argv[1]), Path(sys.argv[2])
cues = []
for b in re.split(r"\n\s*\n", ar.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()):
    l = b.split("\n")
    if len(l) < 3 or "-->" not in l[1]:
        sys.exit(f"字幕格式有误：{b!r}")
    cues.append((int(l[0]), l[1], " ".join(l[2:]).strip()))
tr, bad = {}, []
for n, line in enumerate(zh.read_text(encoding="utf-8-sig").splitlines(), 1):
    if line.strip():
        m = re.match(r"\s*(\d+)\t(.+)", line)
        if not m or int(m[1]) in tr:
            bad.append(f"第 {n} 行格式有误或序号重复：{line}")
        else:
            tr[int(m[1])] = m[2].strip()
ids = [c[0] for c in cues]
if len(set(ids)) != len(ids): bad.append("阿语字幕里有重复序号")
if miss := [i for i in ids if i not in tr]: bad.append(f"漏译：{miss}")
if extra := sorted(set(tr) - set(ids)): bad.append(f"多出的序号：{extra}")
if bad:
    sys.exit("\n".join(bad))
stem = re.sub(r"\.ar\.srt$|\.srt$", "", ar.name)
for tag, body in (("zh", lambda a, z: z), ("ar-zh", lambda a, z: f"{a}\n{z}")):
    p = ar.with_name(f"{stem}.{tag}.srt")
    p.write_text("\n\n".join(f"{i}\n{t}\n{body(a, tr[i])}" for i, t, a in cues) + "\n", encoding="utf-8")
    print("已生成", p)
