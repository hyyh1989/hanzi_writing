#!/usr/bin/env python3
"""预先生成中文配音：macOS 自带的「婷婷」（say 命令）→ 去首尾静音 → 压 AAC。
2026-10-30 ~ 12-04 用的是 Cloudflare 上的 MeloTTS；模型 2026-11-20 下线，12-04 用户定「暂时用 Mac 自带」，删掉了接口调用。
app/audio/zh/ 里已有的 MeloTTS 文件留着（build_all 已有的跳过），只有新加的字是婷婷的嗓音。

  node build/voice_plan.js                     先出清单（念哪些字、多音字怎么处理）
  python3 build/make_voice.py --sample 了 只 地 乐     出几个字的样音到 build/voice_samples/（不进仓库）
  python3 build/make_voice.py                  按清单全部生成到 app/audio/zh/（已有的跳过）

本机没有 ffmpeg，解码和压 AAC 都用 macOS 自带的 afconvert。
"""
import json
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
VOICE = "Tingting"
OUT = ROOT / "app/audio/zh"
SAMPLES = ROOT / "build/voice_samples"
SR = 22050
RATE = 145         # 词语的语速（say -r，每分钟词数；默认约 175，即 0.82 倍速）
RATE_CHAR = 115    # 单念一个字再慢一点（0.66 倍速，和最早用系统朗读时一样）
GAP_FIRST = 0.55   # 听写：字和第一个词之间停顿（秒）
GAP = 0.40         # 词和词之间
BITRATE = 32000    # AAC 单声道 32kbps，约 4KB/秒


def _say(text, rate):
    """→ float32 单声道 22050。用 say 自己的语速参数放慢（比合成后再拉长自然）"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "a.wav"
        subprocess.run(["say", "-v", VOICE, "-r", str(rate), "--file-format=WAVE", f"--data-format=LEI16@{SR}", "-o", str(out), text],
                       check=True, timeout=30)
        with wave.open(str(out)) as w:
            return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)


def tts(text):
    return _trim(_say(text, RATE))


def _trim(a):
    """先把音量拉到统一的峰值，再去首尾静音（有的条目很小声，直接按固定门槛切会切掉字）"""
    a = a * (29000 / (np.abs(a).max() or 1))
    loud = np.nonzero(np.abs(a) > 500)[0]
    return a[max(0, loud[0] - 200): loud[-1] + 400] if len(loud) else a


def tts_char(c):
    """单念一个字，比句子再慢一点。（MeloTTS 时期单字念得含糊，要送「天，天，天。」再切最后一个；婷婷单字念得清楚，不用）"""
    return _trim(_say(c, RATE_CHAR))


def render(parts):
    """一条语音：第一段是单字（更慢），后面是「大地的地」这样的词，中间留停顿"""
    out = []
    for i, t in enumerate(parts):
        if i:
            out.append(np.zeros(int(SR * (GAP_FIRST if i == 1 else GAP)), np.float32))
        out.append(tts_char(t) if i == 0 else tts(t))
    a = np.concatenate(out)
    return np.clip(a, -32768, 32767).astype(np.int16)


def write_wav(path, pcm):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())


def write_m4a(path, pcm):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "a.wav"
        write_wav(tmp, pcm)
        subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", str(BITRATE), "-c", "1",
                        str(tmp), str(path)], check=True)


def load_plan():
    p = ROOT / "build/voice_plan.json"
    if not p.exists():
        sys.exit("先跑 node build/voice_plan.js")
    return json.loads(p.read_text())


def sample(chars):
    """样音：每个字的「单字」和「听写」两条，再拼一个总的 wav 方便一口气听"""
    plan = {i["id"]: i for i in load_plan()["items"]}
    SAMPLES.mkdir(parents=True, exist_ok=True)
    allpcm, size, sec = [], 0, 0.0
    for c in chars:
        code = format(ord(c), "x")
        for kind in ("c", "d"):
            it = plan.get(f"{kind}-{code}")
            if not it:
                print(f"  {c} 不在课表里，跳过"); break
            pcm = render(it["parts"])
            m4a = SAMPLES / f"{c}-{'单字' if kind == 'c' else '听写'}.m4a"
            write_m4a(m4a, pcm)
            size += m4a.stat().st_size; sec += len(pcm) / SR
            allpcm += [pcm, np.zeros(int(SR * 0.9), np.int16)]
            print(f"  {m4a.name:12s} {len(pcm) / SR:4.1f} 秒 {m4a.stat().st_size / 1024:4.1f}KB  送去合成：{' / '.join(it['parts'])}")
    write_wav(SAMPLES / "全部样音.wav", np.concatenate(allpcm))
    print(f"→ {SAMPLES}，共 {sec:.0f} 秒 {size / 1024:.0f}KB")


def build_all():
    plan = load_plan()["items"]
    OUT.mkdir(parents=True, exist_ok=True)
    done = 0
    for n, it in enumerate(plan, 1):
        f = OUT / f"{it['id']}.m4a"
        if f.exists():
            continue
        write_m4a(f, render(it["parts"]))
        done += 1
        if done % 50 == 0:
            print(f"  {n}/{len(plan)}", flush=True)
    files = sorted(OUT.glob("*.m4a"))
    (OUT / "index.json").write_text(json.dumps(sorted(f.stem for f in files), separators=(",", ":")))
    total = sum(f.stat().st_size for f in files)
    print(f"→ {OUT}：{len(files)} 条，{total / 1048576:.1f}MB；这次新生成 {done} 条")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--sample":
        sample("".join(sys.argv[2:]) or "天地人了只乐")
    else:
        build_all()
