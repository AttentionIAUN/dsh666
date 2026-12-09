#!/usr/bin/env python3
"""bilinote —— 把 B 站视频的字幕整理成结构化学习笔记。

只用标准库，无第三方依赖。三种用法：

    python bilinote.py BV1uPCvzzEGC           # 在线：抓视频信息 + 字幕
    python bilinote.py --srt talk.srt         # 离线：本地字幕文件
    python bilinote.py --demo                 # 内置示例字幕，直接看效果

字幕来源优先级：--srt / --json > 在线字幕（需要登录 Cookie，见 README）。
没有字幕时仍然输出视频信息与大纲骨架，并提示如何补字幕。
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

API = "https://api.bilibili.com"
HOME = "https://www.bilibili.com/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 虚词与高频功能词：含这些字的候选一律不算关键词
STOP_CHARS = set("的了着过是在有和与及或者把被给让对从到而其所为之也都就还又很太更最不没别这那你我他她它们个些么呢吧啊呀哦嗯")
STOP_TERMS = {
    "我们", "你们", "他们", "这个", "那个", "什么", "怎么", "就是", "可以",
    "然后", "因为", "所以", "但是", "如果", "这样", "那样", "自己", "一个",
    "已经", "还是", "没有", "时候", "现在", "知道", "觉得", "其实", "东西",
}
# 以这些字结尾的多为动补/语气片段（讲得、出来、下去），不当作名词性关键词
STOP_SUFFIX = set("得了着过来去在上")


# ---------------------------------------------------------------- 数据模型

@dataclass
class Segment:
    """一行字幕：起止时间（秒）+ 文本。"""

    start: float
    end: float
    text: str


@dataclass
class Video:
    bvid: str = ""
    title: str = ""
    owner: str = ""
    duration: int = 0
    desc: str = ""
    url: str = ""


# ---------------------------------------------------------------- 解析字幕

_TS = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")
_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")


def _ts(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[Segment]:
    """解析 SRT 字幕。容忍缺序号、CRLF、HTML/ASS 标记。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    segments: list[Segment] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        m = next((_TS.search(ln) for ln in lines if _TS.search(ln)), None)
        if not m:
            continue
        g = m.groups()
        body = " ".join(ln for ln in lines if not _TS.search(ln) and not ln.isdigit())
        body = _TAG.sub("", body).strip()
        if body:
            segments.append(Segment(_ts(*g[:4]), _ts(*g[4:]), body))
    segments.sort(key=lambda s: s.start)
    return segments


def parse_bili_json(text: str) -> list[Segment]:
    """解析 B 站字幕接口返回的 {"body":[{"from":1.2,"to":3.4,"content":"..."}]}。"""
    data = json.loads(text)
    items = data.get("body") if isinstance(data, dict) else data
    segments = []
    for it in items or []:
        content = str(it.get("content", "")).strip()
        if content:
            segments.append(Segment(float(it.get("from", 0)), float(it.get("to", 0)), content))
    segments.sort(key=lambda s: s.start)
    return segments


# ---------------------------------------------------------------- 文本处理

_SENTENCE_END = "。！？!?；;…"
_CJK = re.compile(r"[\u4e00-\u9fff]+")


def merge_paragraphs(segments: list[Segment], gap: float = 1.6, max_len: int = 160) -> list[list[Segment]]:
    """把碎字幕合并成段落：停顿过长、句末标点或超长时断开。"""
    paragraphs: list[list[Segment]] = []
    cur: list[Segment] = []
    for seg in segments:
        if cur and (seg.start - cur[-1].end > gap or len(_join(cur)) >= max_len
                    or cur[-1].text.rstrip().endswith(tuple(_SENTENCE_END))):
            paragraphs.append(cur)
            cur = []
        cur.append(seg)
    if cur:
        paragraphs.append(cur)
    return paragraphs


def _join(segs: list[Segment]) -> str:
    return "".join(s.text for s in segs).strip()


def extract_terms(text: str, top_k: int = 10, min_count: int = 2) -> list[tuple[str, int]]:
    """无分词器的粗粒度关键词。

    做法：英文单词 + 中文 2~5 元连续片段（n-gram）统计，剔除含虚词的片段，
    再用「长词优先、被更长同频词包含则丢弃」的规则去掉 的地/悉感 这类碎片。
    """
    counts: dict[str, int] = {}
    for word in re.findall(r"[A-Za-z][A-Za-z0-9+#.\-]{1,}", text):
        w = word.lower()
        if len(w) > 1 and w not in STOP_TERMS:
            counts[w] = counts.get(w, 0) + 1
    for run in _CJK.findall(text):
        for n in (2, 3, 4, 5):
            for i in range(len(run) - n + 1):
                gram = run[i:i + n]
                if any(ch in STOP_CHARS for ch in gram) or gram in STOP_TERMS:
                    continue
                if len(gram) == 2 and gram[-1] in STOP_SUFFIX:
                    continue
                counts[gram] = counts.get(gram, 0) + 1

    candidates = [(g, c) for g, c in counts.items() if c >= min_count]
    # 长词优先；若候选是已保留长词的子串（如「悉感」⊂「熟悉感」）就丢弃
    candidates.sort(key=lambda kv: (len(kv[0]), kv[1]), reverse=True)
    kept: list[tuple[str, int]] = []
    for gram, count in candidates:
        if any(gram != longer and gram in longer for longer, _ in kept):
            continue
        kept.append((gram, count))

    def score(item: tuple[str, int]) -> float:
        gram, count = item
        return count * (1.0 + 0.35 * (len(gram) - 2))

    kept.sort(key=score, reverse=True)
    return kept[:top_k]


def _split_sentences(text: str) -> list[str]:
    parts, buf = [], ""
    for ch in text:
        buf += ch
        if ch in _SENTENCE_END:
            parts.append(buf.strip())
            buf = ""
    if buf.strip():
        parts.append(buf.strip())
    return [p for p in parts if len(p) >= 4]


def pick_key_points(paragraph_text: str, terms: dict[str, int], k: int = 2) -> list[str]:
    """按「句子里命中的关键词权重之和」打分选要点，输出时保持原文顺序。"""
    sentences = _split_sentences(paragraph_text)
    if not sentences:
        return []
    scored = []
    for idx, sent in enumerate(sentences):
        hit = sum(count * (1 + 0.2 * len(term)) for term, count in terms.items() if term in sent)
        scored.append((hit, idx, sent))
    best = [item for item in sorted(scored, key=lambda x: x[0], reverse=True)[:k] if item[0] > 0] or scored[:1]
    best.sort(key=lambda x: x[1])
    return [sent for _, _, sent in best]


def fmt_time(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _slug(text: str, fallback: str = "notes") -> str:
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", text).strip("-")
    return (slug[:40] or fallback)


# ---------------------------------------------------------------- 章节化

def build_sections(paragraphs: list[list[Segment]], chunk: int = 5, gap: float = 40.0) -> list[dict]:
    """按长停顿或每 chunk 段切章，章标题取该章最热关键词。"""
    groups: list[list[list[Segment]]] = []
    cur: list[list[Segment]] = []
    for para in paragraphs:
        if cur and (len(cur) >= chunk or para[0].start - cur[-1][-1].end > gap):
            groups.append(cur)
            cur = []
        cur.append(para)
    if cur:
        groups.append(cur)

    sections = []
    for group in groups:
        text = "".join(_join(p) for p in group)
        terms = dict(extract_terms(text, top_k=6))
        title = " · ".join(list(terms)[:2]) or text[:14]
        sections.append({
            "start": group[0][0].start,
            "title": title,
            "points": pick_key_points(text, terms, k=2),
            "terms": list(terms)[:4],
        })
    return sections


# ---------------------------------------------------------------- 渲染

def render_note(video: Video, segments: list[Segment], paragraphs: list[list[Segment]],
                sections: list[dict], terms: list[tuple[str, int]]) -> str:
    lines: list[str] = []
    title = video.title or "（未命名视频）"
    lines.append(f"# {title}")
    lines.append("")
    meta = []
    if video.owner:
        meta.append(f"UP主：{video.owner}")
    if video.duration:
        meta.append(f"时长：{fmt_time(video.duration)}")
    if video.bvid:
        meta.append(f"[原视频]({video.url or f'https://www.bilibili.com/video/{video.bvid}'})")
    if meta:
        lines.append("> " + " · ".join(meta))
        lines.append("")

    if terms:
        lines.append("## 关键词")
        lines.append("")
        lines.append(" · ".join(f"`{w}`" for w, _ in terms))
        lines.append("")

    if video.desc:
        desc = " ".join(video.desc.split())
        lines.append("## 简介")
        lines.append("")
        lines.append(desc[:400] + ("…" if len(desc) > 400 else ""))
        lines.append("")

    if sections:
        lines.append("## 笔记大纲")
        lines.append("")
        for i, sec in enumerate(sections, 1):
            stamp = fmt_time(sec["start"])
            head = f"### {i:02d}. {sec['title']}"
            if video.bvid:
                head = f"### {i:02d}. [{stamp}](https://www.bilibili.com/video/{video.bvid}?t={int(sec['start'])}) {sec['title']}"
            else:
                head = f"### {i:02d}. [{stamp}] {sec['title']}"
            lines.append(head)
            for point in sec["points"]:
                lines.append(f"- {point}")
            lines.append("")
    else:
        lines.append("## 笔记大纲")
        lines.append("")
        lines.append("_没有拿到字幕，暂时无法生成大纲。_")
        lines.append("")

    if segments:
        span = segments[-1].end - segments[0].start
        lines.append("---")
        lines.append("")
        lines.append(f"_共 {len(segments)} 条字幕、{len(paragraphs)} 个段落、{fmt_time(span)} 时长；"
                     f"关键词与要点由词频+位置启发式生成。_")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- 在线抓取

class BiliClient:
    """极简 B 站客户端：先访问首页拿 buvid3，否则 view 接口会 412。"""

    def __init__(self, sessdata: str | None = None) -> None:
        self.sessdata = sessdata
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _headers(self, referer: str = HOME) -> dict[str, str]:
        headers = {"User-Agent": UA, "Referer": referer, "Accept": "application/json, text/plain, */*"}
        if self.sessdata:
            headers["Cookie"] = f"SESSDATA={self.sessdata}"
        return headers

    def _get(self, url: str, referer: str = HOME) -> bytes:
        last: Exception | None = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers=self._headers(referer))
                with self.opener.open(req, timeout=25) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code not in (403, 412, 429):
                    raise
                time.sleep(1.5 * (attempt + 1))
            except urllib.error.URLError as exc:
                last = exc
                time.sleep(1.0)
        raise RuntimeError(f"请求失败：{last}") from last

    def get_json(self, url: str, referer: str = HOME) -> dict:
        return json.loads(self._get(url, referer))

    def bootstrap(self) -> None:
        try:
            self._get(HOME)
        except Exception:
            pass

    def video(self, bvid: str) -> Video:
        data = self.get_json(f"{API}/x/web-interface/view?bvid={bvid}")
        if data.get("code") != 0:
            raise RuntimeError(f"获取视频信息失败：{data.get('message')}")
        d = data["data"]
        return Video(bvid=bvid, title=d.get("title", ""), owner=(d.get("owner") or {}).get("name", ""),
                     duration=int(d.get("duration", 0)), desc=d.get("desc", ""),
                     url=f"https://www.bilibili.com/video/{bvid}")

    def subtitles(self, bvid: str, cid: int) -> list[dict]:
        data = self.get_json(f"{API}/x/player/v2?bvid={bvid}&cid={cid}",
                             referer=f"https://www.bilibili.com/video/{bvid}")
        return ((data.get("data") or {}).get("subtitle") or {}).get("subtitles") or []

    def cid(self, bvid: str) -> int:
        data = self.get_json(f"{API}/x/web-interface/view?bvid={bvid}")
        pages = (data.get("data") or {}).get("pages") or []
        return int(pages[0]["cid"]) if pages else 0

    def fetch_subtitle(self, track: dict) -> list[Segment]:
        url = track.get("subtitle_url", "")
        if url.startswith("//"):
            url = "https:" + url
        return parse_bili_json(self._get(url, referer="https://www.bilibili.com/").decode("utf-8", "replace"))


# ---------------------------------------------------------------- CLI

BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")


def parse_bvid(text: str) -> str:
    """从 BV 号、完整链接或带参数的链接里取出 BV 号。"""
    m = BV_RE.search(text or "")
    return m.group(1) if m else ""


def demo_segments() -> list[Segment]:
    return parse_srt((Path(__file__).parent / "examples" / "demo.srt").read_text(encoding="utf-8"))


def build(video: Video, segments: list[Segment]) -> str:
    paragraphs = merge_paragraphs(segments)
    sections = build_sections(paragraphs)
    terms = extract_terms("".join(s.text for s in segments))
    return render_note(video, segments, paragraphs, sections, terms)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把 B 站视频字幕整理成学习笔记")
    ap.add_argument("target", nargs="?", help="BV 号或视频链接")
    ap.add_argument("--srt", type=Path, help="本地 SRT 字幕")
    ap.add_argument("--json", type=Path, help="本地 B 站字幕 JSON")
    ap.add_argument("--demo", action="store_true", help="用内置示例字幕")
    ap.add_argument("--title", default="", help="无在线信息时的标题")
    ap.add_argument("--cookie", default="", help="SESSDATA 值，或填 env:BILI_SESSDATA")
    ap.add_argument("-o", "--out", type=Path, help="输出到文件（默认打印到终端）")
    args = ap.parse_args(argv)

    video, segments = Video(title=args.title), []

    if args.demo:
        segments = demo_segments()
        video = Video(title="示例：费曼学习法讲座（内置字幕）", owner="demo")
    elif args.srt or args.json:
        path = args.srt or args.json
        text = path.read_text(encoding="utf-8", errors="replace")
        segments = parse_srt(text) if args.srt else parse_bili_json(text)
        if not segments:
            print(f"未能解析出字幕：{path}", file=sys.stderr)
            return 2
        if args.target:
            video = Video(bvid=parse_bvid(args.target), title=args.title)
        elif not args.title:
            video = Video(title=path.stem)
    elif args.target:
        bvid = parse_bvid(args.target)
        if not bvid:
            print(f"无法识别 BV 号：{args.target}", file=sys.stderr)
            return 2
        cookie = args.cookie
        if cookie.startswith("env:"):
            import os
            cookie = os.environ.get(cookie[4:], "")
        client = BiliClient(cookie or None)
        client.bootstrap()
        video = client.video(bvid)
        tracks = client.subtitles(bvid, client.cid(bvid))
        zh = [t for t in tracks if str(t.get("lan", "")).startswith("zh")] or tracks
        if zh:
            try:
                segments = client.fetch_subtitle(zh[0])
            except Exception as exc:
                print(f"字幕下载失败：{exc}", file=sys.stderr)
        else:
            print("这个视频（匿名访问下）没有可用字幕。", file=sys.stderr)
            print("  想要 AI 字幕，请用浏览器登录后从 Cookie 里取 SESSDATA：", file=sys.stderr)
            print("  python bilinote.py BVxxx --cookie env:BILI_SESSDATA", file=sys.stderr)
    else:
        ap.print_help()
        return 1

    note = build(video, segments)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(note, encoding="utf-8")
        print(f"已写入 {args.out}（{len(note)} 字符）")
    else:
        print(note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
