#!/usr/bin/env python3
"""安装自检。selftest.py 检查环境、时间轴和异常处理；selftest.py --asr 再用真实语音跑完整流程（目前仅 macOS）。"""
import subprocess, sys, tempfile, wave
from pathlib import Path

import av
import numpy as np

import run

ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("通过  " if cond else "失败  ") + name, info, flush=True)


def make(path, secs, clicks, rate=44100, delay=0.0, silent=False, hole=None):
    """生成 aac 音频的 mp4，在 clicks 各秒处放 50ms 的 1kHz 音。delay: 声音晚于画面的秒数。hole: 丢掉的时间段。"""
    x = np.zeros(int(secs * rate), np.float32)
    if not silent:
        for c in clicks:
            i = int((c - delay) * rate); k = int(.05 * rate)
            x[i:i + k] = .8 * np.sin(2 * np.pi * 1000 * np.arange(k) / rate)
    with av.open(str(path), "w") as o:
        vs = o.add_stream("mpeg4", rate=10); vs.width = vs.height = 64; vs.pix_fmt = "yuv420p"
        st = o.add_stream("aac", rate=rate); st.layout = "stereo"
        for i in range(int((secs + delay) * 10)):
            f = av.VideoFrame.from_ndarray(np.zeros((64, 64, 3), np.uint8), format="rgb24"); f.pts = i
            for p in vs.encode(f): o.mux(p)
        for p in vs.encode(None): o.mux(p)
        for i in range(0, len(x), 1024):
            if hole and hole[0] <= i / rate + delay < hole[1]: continue
            b = np.ascontiguousarray(np.stack([x[i:i + 1024]] * 2))
            f = av.AudioFrame.from_ndarray(b, format="fltp", layout="stereo"); f.sample_rate = rate
            f.pts = i + int(delay * rate)
            for p in st.encode(f): o.mux(p)
        for p in st.encode(None): o.mux(p)


def onsets(a, rate=16000):
    hot = np.flatnonzero(np.abs(a) > .2)
    return [hot[0] / rate] + [hot[i + 1] / rate for i in np.flatnonzero(np.diff(hot) > rate // 2)] if len(hot) else []


def near(a, b): return len(a) == len(b) and all(abs(x - y) < .1 for x, y in zip(a, b))


for s in (sys.stdout, sys.stderr): s.reconfigure(encoding="utf-8", errors="replace")
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
    d = Path(d)
    for label, secs, clicks, kw in [("长音频时间不漂移", 180, [1, 60, 120, 178], {}), ("48k 音频时间不漂移", 60, [1, 30, 58], dict(rate=48000)),
                                    ("声音比画面晚 2 秒", 30, [5, 25], dict(delay=2.0)), ("中间缺 3 秒声音", 40, [5, 30], dict(hole=(10, 13)))]:
        p = d / "t.mp4"; make(p, secs, clicks, **kw)
        x, notes = run.decode(p, d / "t.raw"); got = onsets(run.to_16k(x)); del x
        check(label, near(got, clicks), f"应为 {clicks}，实测 {[round(float(g), 2) for g in got]}")
    make(d / "s.mp4", 5, [], silent=True)
    with wave.open(str(d / "ok.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(bytes(32000))
    with av.open(str(d / "v.mp4"), "w") as o:
        vs = o.add_stream("mpeg4", rate=10); vs.width = vs.height = 64; vs.pix_fmt = "yuv420p"
        for i in range(10):
            f = av.VideoFrame.from_ndarray(np.zeros((64, 64, 3), np.uint8), format="rgb24"); f.pts = i
            for p in vs.encode(f): o.mux(p)
        for p in vs.encode(None): o.mux(p)
    for label, f, word in [("静音视频有明确提示", "s.mp4", "几乎没有声音"), ("静音 wav 有明确提示", "ok.wav", "几乎没有声音"), ("无音轨视频有明确提示", "v.mp4", "没有音轨")]:
        try: run.decode(d / f, d / "t.raw"); check(label, False, "没有报错")
        except run.BadMedia as e: check(label, word in str(e), str(e))

    W = [(i * 1.0, i + .8, f" w{i}", .9) for i in range(20)]
    c = run.build_cues([dict(start=0, end=20, text="", words=W, avg_logprob=0, no_speech_prob=0)])
    check("长字幕会切开且不丢词", all(q["end"] - q["start"] <= run.MAX_CUE for q in c) and " ".join(q["text"] for q in c).split() == [f"w{i}" for i in range(20)])
    check("时间格式", run.ts(3599.9996) == "01:00:00,000" and run.ts(61.5) == "00:01:01,500")

    try:
        t = np.arange(44100 * 12) / 44100
        y = run.separate(np.stack([.3 * np.sin(2 * np.pi * 220 * t)] * 2, 1).astype(np.float32), d / "v.raw")
        check("人声分离模型可用", y.shape == (44100 * 12, 2) and np.isfinite(y).all()); del y
    except Exception as e:
        check("人声分离模型可用", False, f"{type(e).__name__}: {e}")
    model = run.load_whisper()
    list(model.transcribe(np.zeros(16000, np.float32), language="ar")[0])
    check("Whisper 模型可用", True)

    if "--asr" in sys.argv:
        aiff, want = d / "say.aiff", "السلام عليكم. ذهبت اليوم إلى السوق مع أخي واشترينا الخبز والحليب."
        r = subprocess.run(["say", "-v", "Majed", "-o", str(aiff), want], capture_output=True, text=True) if sys.platform == "darwin" else None
        if r is None or r.returncode or not aiff.exists():
            print("未测  本机没有阿语语音，请改用一个真实阿语视频验收")
        else:
            run.OUT = d / "out"; run.process(model, aiff, "say")
            got = (run.OUT / "say.ar.txt").read_text(encoding="utf-8")
            print("原文:", want, "\n识别:", got.replace("\n", " "))
            check("真实语音端到端", sum(w in got for w in ["السلام", "السوق", "الخبز", "الحليب"]) >= 3)
print("\n自检全部通过" if ok else "\n自检有失败项，不能算安装完成")
sys.exit(0 if ok else 1)
