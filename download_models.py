#!/usr/bin/env python3
"""下载并校验模型：分块、多连接、断点续传、SHA256 校验。可反复运行，已完成的会跳过。"""
import concurrent.futures as cf, hashlib, os, re, shutil, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "models"
HF = ["https://huggingface.co", "https://hf-mirror.com"]
REPO = "/Systran/faster-whisper-large-v3/resolve/main/"
W = "faster-whisper-large-v3"
FILES = [  # (相对路径, 字节数, sha256, 下载地址列表)
    (f"{W}/{n}", size, sha, [h + REPO + n for h in HF]) for n, size, sha in [
        ("config.json", 2394, "a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9"),
        ("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
        ("tokenizer.json", 2480617, "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca"),
        ("vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
        ("model.bin", 3087284237, "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1"),
    ]
] + [("demucs/955717e8-8726e21a.th", 84141911,
      "8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4",
      ["https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th"])]
CHUNK, WORKERS, TRIES = 16 * 1024 * 1024, 8, 40


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(1 << 22):
            h.update(b)
    return h.hexdigest()


def fetch(urls, start, end, total, part):
    """下载 [start, end]，写入 part；中断后从已有字节继续，失败时轮换下载源。"""
    want = end - start + 1
    for i in range(TRIES):
        have = part.stat().st_size if part.exists() else 0
        if have > want:
            part.unlink(); have = 0
        if have == want:
            return
        first = start + have
        try:
            req = urllib.request.Request(urls[i % len(urls)], headers={
                "Range": f"bytes={first}-{end}", "User-Agent": "ar-subtitle-setup/1.0", "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=30) as r:
                # 服务器若无视 Range 返回整个文件，直接拼接会损坏模型，所以必须检查
                whole = r.status == 200 and first == 0 and want == total
                ranged = r.status == 206 and re.match(rf"bytes {first}-", r.headers.get("Content-Range", ""))
                if not (whole or ranged):
                    raise OSError(f"服务器没有按要求分段返回 (HTTP {r.status})")
                left = want - have
                with open(part, "ab") as f:
                    while left and (b := r.read(min(1 << 18, left))):
                        f.write(b); left -= len(b)
        except Exception as e:
            print(f"  重试 {i + 1}/{TRIES}: {type(e).__name__}: {e}", flush=True)
            time.sleep(min(2 + i, 15))
    if not part.exists() or part.stat().st_size != want:
        raise SystemExit("下载失败：网络一直中断。检查网络或代理后重新运行本脚本，会接着下载。")


def get(rel, size, sha, urls, root=ROOT):
    dst = root / rel
    if dst.exists() and dst.stat().st_size == size and sha256(dst) == sha:
        print(f"[已就绪] {rel}"); return
    tmp = dst.with_name(dst.name + ".parts"); tmp.mkdir(parents=True, exist_ok=True)
    jobs = [(s, min(s + CHUNK, size) - 1, tmp / f"{k:05d}") for k, s in enumerate(range(0, size, CHUNK))]
    print(f"[下载] {rel}  {size / 1e6:.1f} MB", flush=True)
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        futs = [ex.submit(fetch, urls, s, e, size, p) for s, e, p in jobs]
        for n, f in enumerate(cf.as_completed(futs), 1):
            f.result()
            if n % 8 == 0 or n == len(jobs):
                print(f"  {n}/{len(jobs)} 块", flush=True)
    out = dst.with_name(dst.name + ".tmp")
    with open(out, "wb") as o:
        for _, _, p in jobs:
            with open(p, "rb") as i:
                shutil.copyfileobj(i, o, 1 << 22)
    if sha256(out) != sha:
        out.unlink(); shutil.rmtree(tmp)
        raise SystemExit(f"校验失败：{rel}。损坏的文件已删除，请重新运行本脚本。")
    os.replace(out, dst); shutil.rmtree(tmp)
    print(f"[校验通过] {rel}", flush=True)


if __name__ == "__main__":
    for f in FILES:
        if f[0].startswith("demucs/") and "--no-demucs" in sys.argv:
            continue
        get(*f)
    print("全部模型就绪")
