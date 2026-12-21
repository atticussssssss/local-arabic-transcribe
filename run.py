#!/usr/bin/env python3
"""本地阿拉伯语字幕：解码 -> 人声分离 -> Whisper large-v3 -> 字幕 + 校对清单

用法（用本文件夹 .venv 里的 python 运行）:
  run.py                 处理 inbox/ 里还没做过的所有文件
  run.py 视频1 视频2      处理指定文件
选项:
  --force    重新转录已做过的文件（旧文件先移进 outputs/backup/）
  --no-sep   不做人声分离
环境变量 AR_DEVICE=cuda 可用 NVIDIA 显卡跑 Whisper，默认 cpu。

产出在 outputs/: 名字.ar.srt  名字.ar.txt  名字.review.txt  名字.words.json
"""
import argparse, json, os, re, shutil, sys, tempfile, time, traceback, warnings
from pathlib import Path

import av
import numpy as np

ROOT = Path(__file__).resolve().parent
INBOX, OUT = ROOT / "inbox", ROOT / "outputs"
WHISPER = ROOT / "models" / "faster-whisper-large-v3"
DEMUCS = ROOT / "models" / "demucs" / "955717e8-8726e21a.th"
EXT = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".flv", ".ts", ".mts", ".m2ts", ".wmv", ".mpg", ".mpeg", ".3gp",
       ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".aiff", ".aif", ".wma", ".amr"}
MAX_CUE = 7.0      # 一条字幕最长秒数，超过就在停顿处切开
LOW_PROB = 0.7     # 低于此置信度的词列入校对清单
# Whisper 在没人说话处爱编的套话。只提示，绝不自动删除：真人也会说这些话。
HINTS = ["اشترك", "لا تنسوا", "لا تنسى", "شكرا للمشاهدة", "شكراً للمشاهدة", "الحلقة القادمة",
         "أراكم", "نانسي قنقر", "ترجمة", "إلى اللقاء", "القناة", "subscribe"]

# macOS 上 numpy 的误报，不影响结果
warnings.filterwarnings("ignore", message=".*encountered in matmul", category=RuntimeWarning)


class BadMedia(Exception):
    """文件本身有问题，需要用户处理。"""


# ---------- 音频 ----------
def decode(path, raw, rate=44100, channels=2):
    """解码成 float32 写入临时文件 raw，返回 (数组[采样, 声道], 说明列表)。
    两个关键点，改动会让整条时间轴跑偏：
    1. 用 to_ndarray() 取数据；bytes(frame.planes[0]) 会带上对齐用的填充字节，越往后越慢。
    2. 按帧自带的时间戳补静音；声音晚于画面开始、或中间缺一段时，不补就会整体提前。"""
    notes, n = [], 0
    with av.open(str(path)) as c, open(raw, "wb") as f:
        if not c.streams.audio:
            raise BadMedia("这个文件没有音轨，无法转录。")
        st = c.streams.audio[0]
        t0 = (c.start_time or 0) / av.time_base
        want = None
        if st.duration and st.time_base:
            want = float(((st.start_time or 0) + st.duration) * st.time_base) - t0
        elif c.duration:
            want = c.duration / av.time_base
        rs = key = None

        def put(frames):
            nonlocal n
            for x in frames:
                a = x.to_ndarray()
                f.write(a.T.astype(np.float32).tobytes())
                n += a.shape[1]

        def flush():
            nonlocal rs
            if rs is not None:
                put(rs.resample(None))
                rs = None

        src_end = None  # 上一帧在源时间轴上的结束时刻
        for fr in c.decode(st):
            if fr.pts is not None and fr.time_base is not None:
                t = float(fr.pts * fr.time_base) - t0
                if t - (0.0 if src_end is None else src_end) > 0.1 or t - n / rate > 0.5:
                    flush()
                    gap = round(t * rate) - n
                    if gap > 0:
                        notes.append(f"音轨在 {ts(n / rate)} 缺 {gap / rate:.2f} 秒，已补静音")
                        while gap > 0:
                            k = min(gap, rate * 60)
                            f.write(bytes(4 * channels * k)); n += k; gap -= k
                src_end = t + fr.samples / fr.sample_rate
            elif src_end is not None:
                src_end += fr.samples / fr.sample_rate
            k = (fr.format.name, fr.layout.name, fr.sample_rate)
            if k != key:
                flush(); key = k
            if rs is None:
                rs = av.AudioResampler(format="fltp", layout="stereo" if channels == 2 else "mono", rate=rate)
            fr.pts = None
            put(rs.resample(fr))
        flush()
    if not n:
        raise BadMedia("音轨是空的，没有解出任何声音。")
    if want and abs(n / rate - want) > 1:
        notes.append(f"解码出 {n / rate:.1f} 秒，文件标称 {want:.1f} 秒，请抽查末尾字幕的时间")
    x = np.memmap(raw, dtype=np.float32, mode="r").reshape(-1, channels)
    loud = max(float(np.sqrt(np.mean(np.square(x[i:i + rate])))) for i in range(0, n, rate))
    if loud < 1e-3:
        raise BadMedia("音轨几乎没有声音。如果是录屏，多半是没有录进系统声音，请重新录。")
    return x, notes


def to_16k(x, rate=44100):
    """[采样, 声道] -> 16k 单声道"""
    rs, o = av.AudioResampler(format="fltp", layout="mono", rate=16000), []
    for i in range(0, len(x), rate):
        m = np.ascontiguousarray(x[i:i + rate].mean(1, dtype=np.float32))[None]
        f = av.AudioFrame.from_ndarray(m, format="fltp", layout="mono")
        f.sample_rate = rate
        o += [y.to_ndarray()[0] for y in rs.resample(f)]
    o += [y.to_ndarray()[0] for y in rs.resample(None)]
    return np.concatenate(o).astype(np.float32)


def separate(x, raw, rate=44100):
    """Demucs 提取人声。分块处理，长视频不会撑爆内存；每块两侧带上下文避免接缝。"""
    import torch
    from demucs.apply import apply_model
    from demucs.states import load_model
    # 权重已由 download_models.py 用 SHA256 校验，所以可以完整反序列化
    m = load_model(torch.load(DEMUCS, map_location="cpu", weights_only=False)).eval()
    dev = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"
    n, block, ctx = len(x), 300 * rate, 10 * rate
    s = s2 = 0.0
    for i in range(0, n, block):
        r = x[i:i + block].mean(1, dtype=np.float64)
        s += r.sum(); s2 += np.square(r).sum()
    mu = s / n
    sd = max((s2 / n - mu * mu) ** .5, 1e-8)
    with open(raw, "wb") as f:
        for i in range(0, n, block):
            a, b = max(0, i - ctx), min(n, i + block + ctx)
            seg = torch.from_numpy(((x[a:b].T - mu) / sd).astype(np.float32).copy())[None]
            while True:
                try:
                    with torch.no_grad():
                        y = apply_model(m, seg, device=dev, split=True, overlap=.25)[0]
                    break
                except RuntimeError as e:
                    if dev == "cpu":
                        raise
                    print(f"      {dev} 分离失败（{e}），改用 CPU", flush=True)
                    dev = "cpu"; m.to("cpu")
            v = (y[m.sources.index("vocals")] * sd + mu).cpu().numpy()
            f.write(v[:, i - a:min(n, i + block) - a].T.astype(np.float32).tobytes())
            print(f"      人声分离 {min(100, 100 * (i + block) // n)}%", flush=True)
    return np.memmap(raw, dtype=np.float32, mode="r").reshape(-1, 2)


# ---------- 字幕 ----------
def ts(t):
    ms = max(0, round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def split(ws):
    """ws: [(开始, 结束, 词, 置信度)]。太长就在停顿/标点处切，并尽量居中。"""
    dur = ws[-1][1] - ws[0][0]
    if dur <= MAX_CUE or len(ws) < 4:
        return [ws]

    def good(k):
        mid = (ws[k][0] - ws[0][0]) / dur
        return (ws[k][0] - ws[k - 1][1]) + (.5 if re.search(r"[.!?؟،؛…]$", ws[k - 1][2].strip()) else 0) - abs(mid - .5)
    k = max(range(2, len(ws) - 1), key=good)
    return split(ws[:k]) + split(ws[k:])


def build_cues(segs):
    cues = []
    for s in segs:
        ws = s["words"] or [(s["start"], s["end"], s["text"], 1.0)]
        for part in split(ws):
            text = "".join(w[2] for w in part).strip()
            if text:
                cues.append(dict(start=part[0][0], end=part[-1][1], text=re.sub(r"\s+", " ", text), words=part,
                                 lp=s["avg_logprob"], ns=s["no_speech_prob"]))
    cues.sort(key=lambda c: c["start"])
    for a, b in zip(cues, cues[1:] + [None]):
        a["end"] = max(a["end"], a["start"] + .3)
        if b and a["end"] > b["start"] > a["start"]:
            a["end"] = b["start"]
    return cues


def review(cues):
    out = []
    for i, c in enumerate(cues, 1):
        why = []
        low = [w[2].strip() for w in c["words"] if w[3] < LOW_PROB]
        if low: why.append("没把握的词: " + " | ".join(low))
        if any(h in c["text"] for h in HINTS): why.append("可能是编造的套话，听原声确认有没有人说")
        if c["ns"] > .6: why.append("这里可能没人说话")
        if c["lp"] < -1: why.append("整句把握低")
        if c["end"] - c["start"] > MAX_CUE: why.append("时间过长")
        if len(c["text"]) / max(.3, c["end"] - c["start"]) > 25: why.append("字数相对时长过多，查时间轴")
        if i > 1 and c["text"] == cues[i - 2]["text"]: why.append("与上一条完全相同")
        if why: out.append(f"#{i} [{ts(c['start'])}] {c['text']}\n    " + "\n    ".join(why))
    return out


# ---------- 主流程 ----------
def backup(name):
    old = [p for p in OUT.iterdir() if p.is_file() and p.name.startswith(name + ".")]
    if old:
        d = OUT / "backup" / f"{name}.{time.strftime('%Y%m%d-%H%M%S')}"
        d.mkdir(parents=True, exist_ok=True)
        for p in old: shutil.move(str(p), str(d / p.name))
        print(f"      旧文件已移到 {d}")


def transcribe(model, audio):
    it, _ = model.transcribe(
        audio, language="ar", task="transcribe", beam_size=5, temperature=[0.0, .2, .4, .6, .8, 1.0],
        condition_on_previous_text=False,  # 防止一处错误一路传下去
        compression_ratio_threshold=2.4, log_prob_threshold=-1.0, no_speech_threshold=0.6,
        vad_filter=False,                  # 实测开着会漏掉说话声
        word_timestamps=True)
    total, segs, shown = len(audio) / 16000, [], -10
    for s in it:
        segs.append(dict(start=s.start, end=s.end, text=s.text, avg_logprob=s.avg_logprob, no_speech_prob=s.no_speech_prob,
                         words=[(float(w.start), float(w.end), w.word, float(w.probability)) for w in s.words or []]))
        if 100 * s.end / total >= shown + 10:
            shown = 100 * s.end / total
            print(f"      转录 {shown:.0f}%", flush=True)
    return segs


def load_whisper():
    from faster_whisper import WhisperModel
    dev = os.environ.get("AR_DEVICE", "cpu")
    if not (WHISPER / "model.bin").exists():
        sys.exit("没有找到 Whisper 模型，请先运行 download_models.py")
    print(f"加载 large-v3（{dev}）", flush=True)
    return WhisperModel(str(WHISPER), device=dev, compute_type="float16" if dev == "cuda" else "int8")


def process(model, src, name, sep=True):
    t = time.time()
    print(f"\n=== {src.name}\n[1/3] 解码音频", flush=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        x, notes = decode(src, Path(tmp) / "a.raw")
        secs, used = len(x) / 44100, False
        v = x
        if sep:
            print("[2/3] 人声分离", flush=True)
            try:
                v = separate(x, Path(tmp) / "v.raw"); used = True
            except Exception as e:
                notes.append(f"人声分离失败，本次用的是原音频: {type(e).__name__}: {e}")
        else:
            notes.append("按要求没有做人声分离")
        audio = to_16k(v)
        del x, v  # Windows 上不先释放就删不掉临时文件
    print("[3/3] 转录", flush=True)
    segs = transcribe(model, audio)
    cues = build_cues(segs)
    if not cues:
        raise BadMedia("没有识别出任何说话内容。")
    flags = review(cues)
    OUT.mkdir(exist_ok=True)
    backup(name)
    w = lambda ext, s: (OUT / f"{name}.{ext}").write_text(s, encoding="utf-8")
    w("ar.txt", "\n".join(c["text"] for c in cues) + "\n")
    w("review.txt", f"来源: {src.name}\n时长: {secs:.1f} 秒  字幕: {len(cues)} 条  人声分离: {'是' if used else '否'}\n"
      + "".join(f"注意: {n}\n" for n in notes) + f"\n以下 {len(flags)} 条优先听原声核对。没列出的也可能有错，仍需通读：\n\n" + "\n".join(flags) + "\n")
    w("words.json", json.dumps(dict(source=src.name, seconds=secs, separated=used, notes=notes, segments=segs), ensure_ascii=False))
    w("ar.srt", "\n\n".join(f"{i}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}" for i, c in enumerate(cues, 1)) + "\n")
    for n in notes: print("  注意:", n)
    print(f"完成: {OUT / (name + '.ar.srt')}\n      {len(cues)} 条字幕，{len(flags)} 条建议优先核对，用时 {time.time() - t:.0f} 秒", flush=True)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="本地阿拉伯语字幕")
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-sep", action="store_true")
    a = ap.parse_args()
    INBOX.mkdir(exist_ok=True); OUT.mkdir(exist_ok=True)
    files = a.files
    if not files:
        seen = sorted(p for p in INBOX.iterdir() if not p.name.startswith("."))
        files = [p for p in seen if p.suffix.lower() in EXT]
        for p in seen:
            if p not in files: print(f"没有处理 {p.name}：不认识的文件类型。如果它确实是视频或音频，请在命令里直接写出文件路径。")
    if not files:
        print("inbox/ 里没有视频或音频，把文件放进去再运行。"); return 0
    stems = [p.stem for p in files]
    jobs, failed = [], []
    for p in files:
        name = p.stem if stems.count(p.stem) == 1 else p.name.replace(".", "_")
        if not p.is_file():
            failed.append((p.name, "文件不存在")); continue
        if (OUT / f"{name}.ar.srt").exists() and not a.force:
            print(f"跳过 {p.name}：已有字幕。要重做请加 --force"); continue
        jobs.append((p, name))
    model = load_whisper() if jobs else None
    for p, name in jobs:
        try:
            process(model, p, name, not a.no_sep)
        except (BadMedia, av.error.FFmpegError) as e:
            failed.append((p.name, str(e))); print("失败:", e, flush=True)
        except Exception as e:
            failed.append((p.name, f"{type(e).__name__}: {e}")); traceback.print_exc()
    if failed:
        print("\n以下文件没有成功：")
        for n, e in failed: print(f"  {n}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
