# Local Arabic Subtitles (offline, free)

**English | [中文说明见下方](#中文说明)**

Turn Arabic video or audio into an accurately timed `.srt` on your own computer, with no cloud service, account, API key or fee. Built on [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (Whisper large-v3), with optional [Demucs](https://github.com/adefossez/demucs) vocal separation.

Machine transcripts are drafts. Every run writes a review list, and the output still needs a human pass.

## What it does

```text
media → decode (timeline-exact) → Demucs vocals → Whisper large-v3 → .ar.srt + review list
```

- **Exact timeline.** Audio is decoded with sample-accurate timestamps, including when the audio starts after the video or has gaps. `selftest.py` checks this.
- **Clear errors.** Files with no audio track, or near-silent audio such as screen recordings made without system sound, are reported instead of producing empty subtitles.
- **Review list.** `name.review.txt` lists words the model was unsure about, likely invented boilerplate ("subscribe to the channel" and similar), suspected silence and timing problems. Nothing is deleted automatically.
- **Safe re-runs.** Files that already have subtitles are skipped. With `--force`, the previous outputs are moved to `outputs/backup/` first, so hand edits are never lost.
- **Bilingual subtitles.** `make_bilingual.py` merges a translation (`index<TAB>text` per line) into `name.zh.srt` and `name.ar-zh.srt`, and rejects missing, extra or duplicate lines.

## Measured settings

Tested on one 3-minute Gulf-dialect clip with music and several speakers, against a human-finished subtitle file (word error rate, lower is better):

| Setup | WER | Words timed within 0.5 s |
|---|---|---|
| Previous version of this repo | 33.9% | 6% (timeline drifted up to 37 s) |
| large-v3, timeline fixed, VAD on | 41.1% | 98% |
| + Demucs vocal separation | 33.2% | 99% |
| + VAD off (**current default**) | **31.3%** | **99%** |
| Qwen3-ASR-1.7B with separation | 37.5% | n/a |

Hotwords did not help, and float32 was about 1 point better but over 20× slower on a 16 GB machine, so both are off. One clip is a small sample; differences of a few points are noise.

## Setup

Requires Python 3.12 (managed by [uv](https://docs.astral.sh/uv/)), about 4 GB for models and 8 GB+ of RAM. Tested on Apple-Silicon macOS. The dependency set also resolves for Windows x64, Linux x86_64 and Intel macOS, but those have not been run.

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.txt
.venv/bin/python download_models.py      # resumable, SHA256-verified; uses hf-mirror.com as a fallback
.venv/bin/python selftest.py --asr       # must end with “自检全部通过”
```

On Windows use `.venv\Scripts\python.exe` and install the Microsoft Visual C++ 2015–2022 x64 runtime.

## Usage

Put files in `inbox/` and double-click `transcribe.command` (macOS) or `transcribe.bat` (Windows), or run:

```bash
.venv/bin/python run.py                  # everything new in inbox/
.venv/bin/python run.py video.mp4        # specific files
.venv/bin/python run.py --force video.mp4   # redo (old outputs backed up)
.venv/bin/python run.py --no-sep         # skip vocal separation
AR_DEVICE=cuda .venv/bin/python run.py   # NVIDIA GPU (needs CUDA 12 + cuDNN 9; untested)
```

Outputs in `outputs/`: `name.ar.srt`, `name.ar.txt`, `name.review.txt`, `name.words.json`.

If a coding agent such as Codex or Claude Code works in this folder, `AGENTS.md` gives it the proofreading and translation workflow.

## Correction

Earlier versions read decoded audio with `bytes(frame.planes[0])`, which includes padding bytes. The audio became longer than the video, and subtitle times drifted further towards the end. Earlier versions of this README also said vocal separation removed a 30-second hallucination. The test behind that claim did not support it, because a run where separation had failed showed the same improvement. Both are fixed in this version, and the numbers above come from re-measuring.

## License

MIT

---

## 中文说明

在自己电脑上把阿拉伯语视频转成时间准确的字幕，不联网转录、不用账号、不花钱。机器转录只是初稿，一定要人工校对。

**安装**：照上面 Setup 的四条命令。最后一条必须显示“自检全部通过”。

**使用**：把视频放进 `inbox/`，双击 `transcribe.command`（Windows 双击 `transcribe.bat`）。结果在 `outputs/`：

| 文件 | 内容 |
|---|---|
| `名字.ar.srt` | 阿语字幕 |
| `名字.ar.txt` | 纯文本 |
| `名字.review.txt` | 建议优先听原声核对的句子 |
| `名字.words.json` | 每个词的时间和置信度 |

已经做过的文件会跳过。要重做就加 `--force`，旧文件会先移到 `outputs/backup/`。

**翻译**：每行写“序号、Tab、译文”存成 `名字.zh.txt`，然后运行 `make_bilingual.py 名字.ar.srt 名字.zh.txt`，得到中文字幕和阿中对照字幕。

**更正**：旧版的音频读取有错，字幕越往后越对不上声音，最多差 37 秒。旧版说明里“人声分离消除了编造的套话”这一说法也没有依据。两处都已在本版改正。
