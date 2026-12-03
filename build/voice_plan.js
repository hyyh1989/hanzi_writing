/* ──────────────────────────────────────────────────────────────
   配音清单：要预先生成哪些语音、每条念什么字（node build/voice_plan.js → build/voice_plan.json）
   之后 build/make_voice.py 照这份清单生成（2026-12-04 起用 Mac 婷婷；之前是 MeloTTS）。

   范围：课里会用到的字（LESSONS / THEMES / TEXTBOOK / 洪恩字表），不是 AVAIL 的全部 9574 个。
   每个字两条：
     c-<码>  单字（练字页、认字游戏点字）
     d-<码>  听写：字 → 「大地的地」→「土地的地」（words.js 里的词，最多 2 个）

   多音字：合成引擎只收文字、不收拼音，单念一个「了」「只」它按默认读音念。
   所以先按词语上下文定读音（「来了」→ le、「一只」→ zhī），再把要单念的那个字换成
   同音同调、只有一个读音的常用字送去合成——单独一个音节，听起来完全一样。
   词语本身（「好了」「一只」）原样送，整词的读音合成引擎会按词处理。
   ────────────────────────────────────────────────────────────── */
const fs = require("fs"), path = require("path");
const ROOT = path.resolve(__dirname, "..");
global.window = {};
for (const f of ["chardata.js", "words.js", "hongen.js"])
  eval(fs.readFileSync(path.join(ROOT, "app", f), "utf8"));
const W = window;
const pp = require(path.join(ROOT, "build/pinyin-pro.js"));

/* 课里的字，按出现顺序 */
const chars = [], seen = new Set();
const add = a => a.forEach(c => { if (!seen.has(c)) { seen.add(c); chars.push(c); } });
add([...W.HONGEN_DEFAULT]);
W.TEXTBOOK.forEach(l => { add(l.chars); add(l.write || []); });
W.LESSONS.forEach(l => add(l.chars));
W.THEMES.forEach(l => add(l.chars));

/* 「我的」→「我的的我」念出来别扭，以「的」结尾的词不用 */
const words = c => [].concat(W.WORDS[c] || []).filter(w => !/的$/.test(w));
const readings = c => pp.pinyin(c, { multiple: true, type: "array" });
const NEUTRAL_OK = new Set(["了", "的", "着", "吗", "呢", "吧", "么"]);   /* 单念也该是轻声的 */

/* 这个字在词里念什么 */
function readingIn(c, w) {
  const py = pp.pinyin(w, { type: "array" }), i = [...w].indexOf(c);
  return i >= 0 ? py[i] : null;
}
/* 单念时该念的音：第一个词里的读音；轻声（们、头）单念时用字典读音 */
function target(c) {
  if (c === "一" || c === "不") return pp.pinyin(c);   /* 「不是」里的 bú 是变调，单念还是 bù */
  const w = words(c)[0], r = w && readingIn(c, w);
  if (!r) return readings(c)[0];
  if (!/[āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ]/.test(r) && !NEUTRAL_OK.has(c))
    return (W.CHARS[c] && W.CHARS[c].p) || readings(c)[0];
  return r;
}
/* 同音替身：同音同调、只有一个读音的常用字（words.js 里有词的才算常用） */
const single = {};
Object.keys(W.WORDS).forEach(c => {
  const r = readings(c);
  if (r.length === 1 && !single[r[0]]) single[r[0]] = c;
});
/* 单念：默认读音就对的不换；「词的X」末尾那个字：多音字一律换（「的地」这种两个字连着容易念歪） */
function alone(c) {
  const t = target(c);
  return readings(c).length < 2 || pp.pinyin(c) === t ? c : (single[t] || c);
}
function tail(c, w) {          /* 按这个词里的读音：「音乐的乐」yuè、「快乐的乐」lè */
  if (readings(c).length < 2) return c;
  const r = readingIn(c, w), t = r && /[āáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜ]/.test(r) ? r : target(c);
  return single[t] || c;        /* 找不到替身就原样送 */
}

const code = c => c.codePointAt(0).toString(16);
const items = [], notes = [];
chars.forEach(c => {
  const a = alone(c), ws = words(c);
  if (readings(c).length > 1) notes.push(c + " → " + target(c) + "　单念送「" + a + "」，词后送「" +
    ws.map(w => tail(c, w)).join("」「") + "」");
  items.push({ id: "c-" + code(c), ch: c, parts: [a] });
  items.push({ id: "d-" + code(c), ch: c, parts: [a].concat(ws.map(w => w + "的" + tail(c, w))) });
});
fs.writeFileSync(path.join(ROOT, "build/voice_plan.json"),
  JSON.stringify({ chars: chars.join(""), items, polyphones: notes }, null, 1));
console.log(chars.length + " 个字，" + items.length + " 条语音，" +
  new Set(items.flatMap(i => i.parts)).size + " 段不同的文字要合成；多音字 " + notes.length + " 个");
