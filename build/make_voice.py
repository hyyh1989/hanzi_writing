#!/usr/bin/env python3
"""预先生成中文配音：Cloudflare Workers AI 上的 MeloTTS（开源 MIT，2026-10-30 在 Story 项目试听后选定）。
做法照抄 ~/MyProjects/Story/build/tts.py：调接口 → 按文字缓存 → WSOLA 放慢（音调不变）→ 去首尾静音。

  node build/voice_plan.js                     先出清单（念哪些字、多音字怎么处理）
  python3 build/make_voice.py --sample 了 只 地 乐     出几个字的样音到 build/voice_samples/（不进仓库）
  python3 build/make_voice.py                  按清单全部生成到 app/audio/zh/（已有的跳过）

价格：每生成 1 分钟音频约 19 neurons，免费额度每天 10,000；课表全部约 1,000 以内。
密钥在 ~/.config/story/cloudflare.env（和 Story 共用，不进仓库）。缓存在 build/tts_cache/（不进仓库），
同一段文字不重复花额度。本机没有 ffmpeg，解码和压 AAC 都用 macOS 自带的 afconvert。
"""
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
ENV = Path.home() / ".config/story/cloudflare.env"
CACHE = ROOT / "build/tts_cache"
OUT = ROOT / "app/audio/zh"
SAMPLES = ROOT / "build/voice_samples"
SR = 22050
SLOW = 1.18        # 句子：时长拉长 18%（和 Story 一样）
SLOW_CHAR = 1.30   # 单念一个字再慢一点（原来系统朗读单字用 0.66 倍速、词用 0.82）
GAP_FIRST = 0.55   # 听写：字和第一个词之间停顿（秒）
GAP = 0.40         # 词和词之间
BITRATE = 32000    # AAC 单声道 32kbps，约 4KB/秒

used_sec = 0.0     # 这次实际调接口生成的音频秒数（估 neurons 用）


def load_env():
    if not ENV.exists():
        sys.exit(f"找不到 {ENV}（Story 项目里「接上 Cloudflare」那一步建的）")
    env = dict(line.split("=", 1) for line in ENV.read_text().split() if "=" in line)
    if not env.get("CF_ACCOUNT_ID") or not env.get("CF_AI_TOKEN"):
        sys.exit(f"{ENV} 里缺 CF_ACCOUNT_ID 或 CF_AI_TOKEN")
    return env


def _fetch(text):
    env = load_env()
    url = f"https://api.cloudflare.com/client/v4/accounts/{env['CF_ACCOUNT_ID']}/ai/run/@cf/myshell-ai/melotts"
    req = urllib.request.Request(url, data=json.dumps({"prompt": text, "lang": "zh"}).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {env['CF_AI_TOKEN']}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 429 or "limit" in body.lower() or "neuron" in body.lower():
            sys.exit(f"⛔ Cloudflare 拒绝了（多半是今天的免费额度用完了），北京时间早上 8 点后再跑，已生成的会跳过。\n{e.code} {body[:300]}")
        sys.exit(f"请求失败 {e.code}: {body[:400]}")
    return base64.b64decode(res.get("result", res)["audio"])


def _decode(data):
    """→ float32 单声道 22050。接口文档说返回 mp3，实测是 44.1k 的 wav，按文件头判断"""
    with tempfile.TemporaryDirectory() as td:
        src, dst = Path(td) / ("a.wav" if data[:4] == b"RIFF" else "a.mp3"), Path(td) / "b.wav"
        src.write_bytes(data)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{SR}", "-c", "1", str(src), str(dst)], check=True)
        with wave.open(str(dst)) as w:
            return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)


def stretch(x, factor, frame=1024, tol=256):
    """WSOLA 变速不变调（Story/build/tts.py 原样）：factor > 1 变慢"""
    if factor == 1 or len(x) < frame * 2:
        return x
    hop_out = frame // 2
    hop_in = hop_out / factor
    win = np.hanning(frame).astype(np.float32)
    n_out = int(len(x) * factor) + frame
    out = np.zeros(n_out, np.float32)
    norm = np.zeros(n_out, np.float32)
    x = np.concatenate([x, np.zeros(frame + tol * 2, np.float32)])
    prev = 0
    k = 0
    while True:
        pos_in = int(k * hop_in)
        if pos_in + frame >= len(x) - tol:
            break
        if k == 0:
            best = pos_in
        else:
            ref = x[prev + hop_out: prev + hop_out + frame]
            lo, hi = max(0, pos_in - tol), pos_in + tol
            seg = x[lo: hi + frame]
            corr = np.correlate(seg, ref, mode="valid")
            best = lo + int(np.argmax(corr))
        o = k * hop_out
        if o + frame > n_out:
            break
        out[o: o + frame] += x[best: best + frame] * win
        norm[o: o + frame] += win
        prev = best
        k += 1
    norm[norm < 1e-3] = 1
    return (out / norm)[: int((len(x) - frame - tol * 2) * factor)]


def melo(text, slow):
    global used_sec
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / (hashlib.sha1(f"zh|{text}".encode()).hexdigest()[:16] + ".audio")
    if not f.exists():
        f.write_bytes(_fetch(text))
        used_sec += len(_decode(f.read_bytes())) / SR
    return _trim(stretch(_decode(f.read_bytes()), slow))


def _trim(a):
    """先把音量拉到统一的峰值，再去首尾静音（MeloTTS 有的条目很小声，直接按固定门槛切会切掉字）"""
    a = a * (29000 / (np.abs(a).max() or 1))
    loud = np.nonzero(np.abs(a) > 500)[0]
    return a[max(0, loud[0] - 200): loud[-1] + 400] if len(loud) else a


def _last_syllable(a, hop=220):
    """「天，天，天。」里最后一个字：从最后一个停顿（音量最低处）切到结尾。
    字和字之间不是全静音（有气声，约峰值的 5～10%），所以找的是低谷、不是静音"""
    r = np.array([np.sqrt((a[i:i + hop] ** 2).mean()) for i in range(0, len(a) - hop, hop)])
    r = r / (r.max() or 1)
    on = np.nonzero(r > 0.25)[0]
    end = on[-1]
    k = end
    while k > 0 and r[k] > 0.12:      # 往前走出最后一个字的响亮部分
        k -= 1
    lo = max(0, k - int(0.25 * SR / hop))
    cut = lo + int(np.argmin(r[lo:k + 1]))   # 前面这个停顿里最安静的地方
    return a[cut * hop: min(len(a), (end + 1) * hop + int(SR * 0.12))]


def melo_char(c):
    """单念一个字。MeloTTS 只给一个字时念得又轻又含糊（2026-10-30 实测：0.1 秒、音量只有词语的 1/3），
    所以送「天，天，天。」，切出最后一个（句末，音调完整），再放慢"""
    global used_sec
    CACHE.mkdir(parents=True, exist_ok=True)
    text = f"{c}，{c}，{c}。"
    f = CACHE / (hashlib.sha1(f"zh|{text}".encode()).hexdigest()[:16] + ".audio")
    if not f.exists():
        f.write_bytes(_fetch(text))
        used_sec += len(_decode(f.read_bytes())) / SR
    a = _last_syllable(_decode(f.read_bytes()))
    return _trim(stretch(a, SLOW_CHAR))


def render(parts):
    """一条语音：第一段是单字（更慢），后面是「大地的地」这样的词，中间留停顿"""
    out = []
    for i, t in enumerate(parts):
        if i:
            out.append(np.zeros(int(SR * (GAP_FIRST if i == 1 else GAP)), np.float32))
        out.append(melo_char(t) if i == 0 else melo(t, SLOW))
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
    print(f"→ {SAMPLES}，共 {sec:.0f} 秒 {size / 1024:.0f}KB；这次调接口 {used_sec:.0f} 秒，约 {used_sec / 60 * 19:.0f} neurons")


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
            print(f"  {n}/{len(plan)}，调接口 {used_sec / 60:.1f} 分钟 ≈ {used_sec / 60 * 19:.0f} neurons", flush=True)
    files = sorted(OUT.glob("*.m4a"))
    (OUT / "index.json").write_text(json.dumps(sorted(f.stem for f in files), separators=(",", ":")))
    total = sum(f.stat().st_size for f in files)
    print(f"→ {OUT}：{len(files)} 条，{total / 1048576:.1f}MB；这次新生成 {done} 条，约 {used_sec / 60 * 19:.0f} neurons")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--sample":
        sample("".join(sys.argv[2:]) or "天地人了只乐")
    else:
        build_all()
