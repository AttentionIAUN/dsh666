#!/usr/bin/env python3
"""build_kb — 把一堆 PDF / Word / Excel 变成可检索的本地知识库。

不联网、不装服务、不用向量模型：一个 SQLite 文件就是全部索引。

用法:
  python build_kb.py selftest                             # 不需要任何文件，先验一遍
  python build_kb.py init      --db kb.sqlite
  python build_kb.py ingest    <目录或文件> [...] --db kb.sqlite   # 增量，可反复跑
  python build_kb.py search    "关键词" [-n 12] [--json] [--doc 过滤] [--lang en|zh]
  python build_kb.py stats     --db kb.sqlite
  python build_kb.py docs      --db kb.sqlite
  python build_kb.py compact   --db kb.sqlite             # 合并 WAL + 压缩

设计要点:
  * 逐页抽取正文，保留「文件名 + 页码」，答案可以指回原文哪一页。
  * 英文走 porter 词干（bid/bidding/bidder 归一词根），中文走二元切分。
  * 索引是磁盘上的一个文件，跟对话上下文无关，任何会话都能查。
  * 同一段文字出现在多个副本里时自动合并，标注「另有同名副本」。

依赖:
  PDF 需要 pypdf（加密 PDF 还需 pycryptodome）。把它们的 wheel 解压到脚本同目录的
  vendor/ 下即可，无需 pip；DOCX/XLSX 用内置 Python 自带的 python-docx / openpyxl。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("KB_DB") or os.path.join(HERE, "kb.sqlite")
VENDOR = os.path.join(HERE, "vendor")


def use_db(path: str | None) -> None:
    """--db / KB_DB 优先；否则用脚本同目录的 kb.sqlite。"""
    global DB_PATH
    if path:
        DB_PATH = os.path.abspath(os.path.expanduser(path))

# 招标文件里的高频缩写 -> 全称（不展开就搜不到）。换行业时改这张表即可。
JARGON = {
    "itb": ["instruction to bidders", "instructions to bidders"],
    "ifb": ["invitation for bid", "invitation to bid"],
    "rfp": ["request for proposal"],
    "rfq": ["request for quotation"],
    "eoi": ["expression of interest"],
    "boq": ["bill of quantities"],
    "bom": ["bill of materials"],
    "ld": ["liquidated damages"],
    "dlp": ["defects liability period"],
    "dlp1": ["defects liability period"],
    "lds": ["liquidated damages"],
    "coc": ["conditions of contract"],
    "ecc": ["engineering and construction contract"],
    "pq": ["prequalification", "pre-qualification"],
    "noc": ["no objection certificate"],
    "loa": ["letter of acceptance"],
    "loi": ["letter of intent"],
    "scc": ["special conditions of contract"],
    "gcc": ["general conditions of contract"],
    "er": ["employer's requirements", "employers requirements"],
    "mhs": ["material handling system"],
    "asrs": ["automated storage and retrieval system"],
    "om": ["operation and maintenance", "operations and maintenance"],
    "o&m": ["operation and maintenance", "operations and maintenance"],
    "tpi": ["third party inspection"],
    "fat": ["factory acceptance test"],
    "sat": ["site acceptance test"],
    "hoa": ["handover"],
    "ncr": ["non conformance report", "non-conformance report"],
    "wbs": ["work breakdown structure"],
    "eot": ["extension of time"],
    "vo": ["variation order"],
    "tq": ["technical query"],
    "hta": ["handover"],
    "mep": ["mechanical electrical plumbing", "mechanical, electrical"],
    "itp": ["inspection and test plan"],
    "qa/qc": ["quality assurance", "quality control"],
    "hse": ["health safety environment", "health, safety"],
    "cms": ["condition monitoring"],
    "kpi": ["key performance indicator"],
    "sla": ["service level agreement"],
    "cbi": ["commissioning"],
}

STOP = {
    "the", "a", "an", "of", "for", "and", "or", "to", "in", "on", "with", "by",
    "shall", "must", "will", "is", "are", "be", "as", "at", "from", "this", "that",
    "any", "all", "which", "such", "其他", "以及", "是否", "什么", "怎么", "如何",
}

TEXT_EXT = {".pdf", ".docx", ".xlsx", ".xlsm", ".txt", ".md"}
CJK = re.compile(r"[\u4e00-\u9fff]")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9&/'\-]{1,}")


# ---------------------------------------------------------------- extraction
def _lazy_pypdf():
    try:
        from pypdf import PdfReader  # noqa: F401
        return PdfReader
    except ImportError:
        if os.path.isdir(VENDOR) and VENDOR not in sys.path:
            sys.path.insert(0, VENDOR)
        from pypdf import PdfReader
        return PdfReader


def normalize_cjk(text: str) -> str:
    """去掉中文字符之间的空格：某些 PDF 文本层是「投 标 保 证 金」。"""
    text = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[，。、；：（）「」《》])", "", text)
    text = re.sub(r"(?<=[，。、；：（）「」《》])[ \t]+(?=[\u4e00-\u9fff])", "", text)
    return text


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = normalize_cjk(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # 去掉 PDF 里常见的孤立页眉页码行
    lines = [ln for ln in text.split("\n") if len(ln.strip()) > 0]
    return "\n".join(lines).strip()


def read_pdf(path: str):
    PdfReader = _lazy_pypdf()
    reader = PdfReader(path)
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            return
    for i, page in enumerate(reader.pages, start=1):
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        txt = _clean(txt)
        if txt:
            yield i, txt


def read_docx(path: str):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(path)
    buf, page = [], 1
    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            para = Paragraph(child, doc)
            buf.append(para.text)
            # 按显式分页符粗切
            if "w:br" in child.xml and 'type="page"' in child.xml:
                yield page, _clean("\n".join(buf))
                buf, page = [], page + 1
        elif tag == "tbl":
            table = Table(child, doc)
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    buf.append(" | ".join(cells))
    if buf:
        yield page, _clean("\n".join(buf))


def read_xlsx(path: str):
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows, idx = [], 0
            for row in ws.iter_rows(values_only=True):
                cells = ["" if c is None else str(c).strip() for c in row]
                if not any(cells):
                    continue
                rows.append(" | ".join(cells).strip(" |"))
                idx += 1
                if idx % 200 == 0:
                    yield ws.title, _clean("\n".join(rows))
                    rows = []
            if rows:
                yield ws.title, _clean("\n".join(rows))
    finally:
        wb.close()


def read_txt(path: str):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        yield 1, _clean(f.read())


READERS = {
    ".pdf": read_pdf,
    ".docx": read_docx,
    ".xlsx": read_xlsx,
    ".xlsm": read_xlsx,
    ".txt": read_txt,
    ".md": read_txt,
}


# ---------------------------------------------------------------- helpers
def bigrams(text: str) -> list[str]:
    """中文按二元切分；英文/数字串保留整词。"""
    text = normalize_cjk(text)
    out, cjk_run = [], []
    for ch in text:
        if CJK.match(ch):
            cjk_run.append(ch)
        else:
            if len(cjk_run) >= 2:
                out.extend("".join(cjk_run[i:i + 2]) for i in range(len(cjk_run) - 1))
            elif len(cjk_run) == 1:
                out.append(cjk_run[0])
            cjk_run = []
    if len(cjk_run) >= 2:
        out.extend("".join(cjk_run[i:i + 2]) for i in range(len(cjk_run) - 1))
    elif len(cjk_run) == 1:
        out.append(cjk_run[0])
    out.extend(w.lower() for w in WORD.findall(text))
    return out


def en_terms(query: str) -> list[str]:
    """英文查询 -> FTS 词元，展开缩写与同义词组。"""
    raw = [w.lower() for w in WORD.findall(query)]
    raw += [w.strip(".,;:").lower() for w in re.split(r"\s+", query) if CJK.match(w)]
    groups, i = [], 0
    low = " ".join(raw)
    while i < len(raw):
        # 优先匹配两词短语（如 "liquidated damages"）
        two = " ".join(raw[i:i + 2])
        one = raw[i]
        if one in JARGON:
            groups.append([one] + JARGON[one])
            i += 1
        elif two in JARGON:
            groups.append([two] + JARGON[two])
            i += 2
        elif one in STOP or len(one) < 2:
            i += 1
        else:
            groups.append([one])
            i += 1
    if not groups and not low:
        return []
    return groups


def fts_expr(groups: list[list[str]], mode: str = "and") -> str:
    parts = []
    for g in groups:
        q = " OR ".join('"%s"' % t.replace('"', "") for t in g if t.strip())
        if q:
            parts.append("(%s)" % q)
    if not parts:
        return ""
    return (" AND " if mode == "and" else " OR ").join(parts)


def snippet(text: str, terms: list[str], width: int = 220) -> str:
    flat = " ".join(text.split())
    low = flat.lower()
    pos = -1
    for t in terms:
        t2 = t.lower()
        if not t2:
            continue
        p = low.find(t2)
        if p != -1 and (pos == -1 or p < pos):
            pos = p
    if pos == -1:
        return flat[:width] + ("…" if len(flat) > width else "")
    start = max(0, pos - width // 3)
    return ("…" if start else "") + flat[start:start + width] + "…"


def file_sha1(path: str, limit: int = 8 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        h.update(f.read(limit))
    return h.hexdigest()


def is_toc(text: str) -> bool:
    """目录页：大量「.......123」点线。检索时降权。"""
    dots = text.count("....") + text.count("……")
    return dots >= 5 or (text.count(".") / max(len(text), 1) > 0.06)


VOL_RE = re.compile(r"VOL(?:UME)?[\s．.-]*(\d)", re.I)


def doc_meta(path: str, root: str) -> dict:
    rel = os.path.relpath(path, root)
    name = os.path.basename(path)
    low = (rel + " " + name).lower()
    lang = "zh" if any(k in low for k in ("【译】", "-cn", "zh-hans", "-zh", "中文", "翻译")) else "en"
    m = VOL_RE.search(name) or VOL_RE.search(rel)
    vol = f"VOL{m.group(1)}" if m else ""
    return {"rel": rel, "name": name, "lang": lang, "vol": vol}


# ---------------------------------------------------------------- db
SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(
  id INTEGER PRIMARY KEY,
  path TEXT UNIQUE, name TEXT, rel TEXT, ext TEXT,
  lang TEXT, vol TEXT, size INTEGER, mtime REAL,
  sha1 TEXT, text_sha1 TEXT, chunks INTEGER DEFAULT 0, chars INTEGER DEFAULT 0, added REAL
);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY,
  doc_id INTEGER, page INTEGER, part INTEGER, text TEXT, bigram TEXT,
  toc INTEGER DEFAULT 0
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts_en USING fts5(text, content='', tokenize="porter unicode61");
CREATE VIRTUAL TABLE IF NOT EXISTS fts_zh USING fts5(bigram, content='', tokenize="unicode61");
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
"""


def connect(write: bool = True) -> sqlite3.Connection:
    """查询一律走只读连接：不触发 WAL 切换、不建表，任何沙箱策略下都能读。

    WAL 数据库只读打开时需要写 -shm；目录不可写时退回 immutable 模式。
    """
    if not write:
        if not os.path.exists(DB_PATH):
            raise SystemExit(f"索引不存在：{DB_PATH}（先运行 ingest）")
        base = "file:%s" % DB_PATH.replace("\\", "/")
        try:
            return sqlite3.connect(base + "?mode=ro", uri=True, timeout=10)
        except sqlite3.OperationalError:
            return sqlite3.connect(base + "?mode=ro&immutable=1", uri=True, timeout=10)
    con = sqlite3.connect(DB_PATH)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


def compact() -> dict:
    """收尾：合并 WAL 并切回普通日志模式，之后只读查询不再依赖 -shm。"""
    before = os.path.getsize(DB_PATH) if os.path.exists(DB_PATH) else 0
    con = connect(write=True)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    mode = con.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    con.execute("VACUUM")
    con.close()
    after = os.path.getsize(DB_PATH)
    return {"journal_mode": mode, "before_mb": round(before / 1e6, 1), "after_mb": round(after / 1e6, 1)}


def walk_files(roots: list[str], excludes: list[str] | None = None) -> list[str]:
    out = []
    for root in roots:
        if os.path.isfile(root):
            out.append(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if d not in (".git", "__pycache__", "node_modules", "vendor")]
            for fn in filenames:
                if os.path.splitext(fn)[1].lower() not in TEXT_EXT:
                    continue
                full = os.path.join(dirpath, fn)
                if excludes and any(x.lower() in full.lower() for x in excludes):
                    continue
                out.append(full)
    return sorted(set(out))


def ingest(roots: list[str], prune: bool = False, verbose: bool = True,
           excludes: list[str] | None = None) -> dict:
    con = connect()
    files = walk_files(roots, excludes)
    if verbose:
        print(f"发现 {len(files)} 个可处理文件", flush=True)
    stats = {"new": 0, "updated": 0, "skipped": 0, "failed": 0, "chunks": 0, "chars": 0}
    t0 = time.time()
    for idx, path in enumerate(files, 1):
        try:
            size = os.path.getsize(path)
            mtime = os.path.getmtime(path)
        except OSError:
            stats["failed"] += 1
            continue
        row = con.execute("SELECT id, size, mtime FROM docs WHERE path=?", (path,)).fetchone()
        if row and row[1] == size and abs(row[2] - mtime) < 1:
            stats["skipped"] += 1
            continue
        meta = doc_meta(path, roots[0])
        ext = os.path.splitext(path)[1].lower()
        reader = READERS.get(ext)
        if reader is None:
            stats["failed"] += 1
            continue
        try:
            sha = file_sha1(path)
        except OSError:
            stats["failed"] += 1
            continue
        try:
            pieces = list(reader(path))
        except Exception as e:
            stats["failed"] += 1
            if verbose:
                print(f"  ! {meta['rel']}: {type(e).__name__}: {e}", flush=True)
            continue
        body = "\n".join(t for _, t in pieces)
        text_sha = hashlib.sha1(body.encode("utf-8", "ignore")).hexdigest()
        # 空文档（扫描件/图片 PDF）不参与去重：它们的文本哈希全都一样，会误判为同一份
        if not row and len(body.strip()) >= 200:
            dup = con.execute(
                "SELECT path FROM docs WHERE text_sha1=? AND path<>?", (text_sha, path)
            ).fetchone()
            if dup:
                stats["duplicate"] = stats.get("duplicate", 0) + 1
                if verbose:
                    print(f"  = 内容重复，跳过 {meta['rel']}  (同 {os.path.basename(dup[0])})", flush=True)
                continue
        if row:
            con.execute("DELETE FROM chunks WHERE doc_id=?", (row[0],))
            doc_id = row[0]
            con.execute(
                "UPDATE docs SET size=?,mtime=?,sha1=?,text_sha1=?,chunks=0,chars=0,added=? WHERE id=?",
                (size, mtime, sha, text_sha, time.time(), doc_id),
            )
            stats["updated"] += 1
        else:
            cur = con.execute(
                "INSERT INTO docs(path,name,rel,ext,lang,vol,size,mtime,sha1,text_sha1,added) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (path, meta["name"], meta["rel"], ext, meta["lang"], meta["vol"],
                 size, mtime, sha, text_sha, time.time()),
            )
            doc_id = cur.lastrowid
            stats["new"] += 1
        n_chunk, n_char = 0, 0
        for page, text in pieces:
            if not text:
                continue
            n_char += len(text)
            # 超长页（BOQ 之类）按 1500 字切窗
            for part, off in enumerate(range(0, max(len(text), 1), 1500)):
                chunk = text[off:off + 1500]
                if not chunk.strip():
                    continue
                cur = con.execute(
                    "INSERT INTO chunks(doc_id,page,part,text,bigram,toc) VALUES(?,?,?,?,?,?)",
                    (doc_id, page, part, chunk, " ".join(bigrams(chunk)), 1 if is_toc(chunk) else 0),
                )
                cid = cur.lastrowid
                con.execute("INSERT INTO fts_en(rowid,text) VALUES(?,?)", (cid, chunk))
                con.execute("INSERT INTO fts_zh(rowid,bigram) VALUES(?,?)", (cid, " ".join(bigrams(chunk))))
                n_chunk += 1
        con.execute("UPDATE docs SET chunks=?,chars=? WHERE id=?", (n_chunk, n_char, doc_id))
        stats["chunks"] += n_chunk
        stats["chars"] += n_char
        if verbose:
            print(f"  [{idx}/{len(files)}] {meta['rel']}  {n_chunk} 块 / {n_char} 字", flush=True)
        if idx % 20 == 0:
            con.commit()
    con.commit()
    if prune:
        # 让索引与本次扫描范围一致：文件已消失、或被 -exclude 排除的条目都清掉
        current = set(files)
        known = {r[0] for r in con.execute("SELECT path FROM docs")}
        gone = [p for p in known if p not in current]
        for p in gone:
            did = con.execute("SELECT id FROM docs WHERE path=?", (p,)).fetchone()[0]
            con.execute("DELETE FROM chunks WHERE doc_id=?", (did,))
            con.execute("DELETE FROM docs WHERE id=?", (did,))
        con.commit()
        stats["pruned"] = len(gone)
    stats["seconds"] = round(time.time() - t0, 1)
    try:
        con.execute("PRAGMA journal_mode=DELETE")  # 收尾切回普通模式，只读查询不再需要 -shm
    except sqlite3.OperationalError:
        pass
    con.close()
    return stats


# ---------------------------------------------------------------- search
def search(query: str, top: int = 12, doc_filter: str | None = None,
           lang: str | None = None, as_json: bool = False) -> list[dict]:
    con = connect(write=False)
    zh = bool(CJK.search(query))
    if zh:
        terms = bigrams(query)
        table, col = "fts_zh", "bigram"
        expr = " AND ".join('"%s"' % t for t in terms if t.strip())
    else:
        groups = en_terms(query)
        terms = [t for g in groups for t in g]
        table, col = "fts_en", "text"
        expr = fts_expr(groups, "and")
    if not expr:
        con.close()
        return []
    sql = (
        f"SELECT c.id, d.name, d.rel, c.page, c.part, c.text, c.toc, "
        f"bm25({table}) + 3.0*COALESCE(c.toc,0) AS score "
        f"FROM {table} JOIN chunks c ON c.id={table}.rowid JOIN docs d ON d.id=c.doc_id "
        f"WHERE {table} MATCH ?"
    )
    args: list = [expr]
    if doc_filter:
        sql += " AND (d.rel LIKE ? OR d.name LIKE ?)"
        args += [f"%{doc_filter}%", f"%{doc_filter}%"]
    if lang:
        sql += " AND d.lang=?"
        args.append(lang)
    sql += " ORDER BY score LIMIT ?"
    args.append(max(top * 4, top))
    try:
        rows = con.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows and not zh:
        # 退化为 OR，避免一个生僻词就让整条查询落空
        expr2 = fts_expr(en_terms(query), "or")
        if expr2 and expr2 != expr:
            rows = con.execute(sql.replace("?", "?", 1), [expr2] + args[1:]).fetchall()
    if not rows and zh:
        expr2 = " OR ".join('"%s"' % t for t in terms if t.strip())
        if expr2 and expr2 != expr:
            rows = con.execute(sql, [expr2] + args[1:]).fetchall()

    # 同一段文字常同时出现在多个副本里（中英对照、多版次），只留一条并标注「另有」
    seen: dict[str, dict] = {}
    ordered: list[dict] = []
    for cid, name, rel, page, part, text, toc, score in rows:
        key = hashlib.sha1(text[:600].encode("utf-8", "ignore")).hexdigest()
        hit = seen.get(key)
        if hit is not None:
            if name not in hit["also"] and name != hit["doc"]:
                hit["also"].append(name)
            continue
        item = {
            "doc": name,
            "rel": rel,
            "page": page,
            "part": part,
            "score": round(-score, 3),
            "toc": bool(toc),
            "snippet": snippet(text, terms),
            "also": [],
        }
        seen[key] = item
        ordered.append(item)
    # 目录页只在没有别的命中时才出现
    body = [r for r in ordered if not r["toc"]]
    toc_rows = [r for r in ordered if r["toc"]]
    picked = (body + toc_rows)[:top]
    for r in picked:
        r.pop("toc", None)
    con.close()
    return picked


def stats() -> dict:
    con = connect(write=False)
    d = con.execute("SELECT COUNT(*), COALESCE(SUM(chunks),0), COALESCE(SUM(chars),0) FROM docs").fetchone()
    by_lang = con.execute("SELECT lang, COUNT(*), SUM(chars) FROM docs GROUP BY lang").fetchall()
    by_vol = con.execute("SELECT vol, COUNT(*) FROM docs GROUP BY vol ORDER BY vol").fetchall()
    con.close()
    return {
        "docs": d[0], "chunks": d[1], "chars": d[2],
        "by_lang": [{"lang": a, "docs": b, "chars": c} for a, b, c in by_lang],
        "by_vol": [{"vol": a or "(none)", "docs": b} for a, b in by_vol],
        "db_mb": round(os.path.getsize(DB_PATH) / 1e6, 2) if os.path.exists(DB_PATH) else 0,
    }


def cmd_docs(as_json: bool = False) -> list[dict]:
    con = connect(write=False)
    rows = con.execute(
        "SELECT name, vol, lang, chunks, chars, rel FROM docs ORDER BY rel"
    ).fetchall()
    con.close()
    out = [{"doc": r[0], "vol": r[1], "lang": r[2], "chunks": r[3], "chars": r[4], "rel": r[5]} for r in rows]
    return out


def selftest() -> int:
    """不用任何真实文件，造一个小语料走完 ingest → search → stats 全程。

    直接在脚本目录里放两个临时 txt（不建子目录），跑完删掉。
    """
    import uuid

    global DB_PATH
    tag = uuid.uuid4().hex[:8]
    a_txt = os.path.join(HERE, f"_selftest_a_{tag}.txt")
    b_txt = os.path.join(HERE, f"_selftest_b_{tag}.txt")
    db_file = os.path.join(HERE, f"_selftest_{tag}.sqlite")
    old = DB_PATH
    DB_PATH = db_file
    try:
        with open(a_txt, "w", encoding="utf-8") as f:
            f.write("Performance Bond shall be 10% of the Contract Price.\n"
                    "The bond is valid until the Defects Liability Period ends.\n")
        with open(b_txt, "w", encoding="utf-8") as f:
            f.write("履约保证金为合同价的百分之十。\n缺陷责任期结束后退还。\n")
        s = ingest([HERE], verbose=False)
        assert s["new"] >= 2, s
        hit = search("performance bond", top=3)
        assert hit and hit[0]["doc"] == os.path.basename(a_txt), hit
        zh = search("履约保证金", top=3)
        assert zh and zh[0]["doc"] == os.path.basename(b_txt), zh
        st = stats()
        assert st["docs"] >= 2, st
        print(json.dumps({"ok": True, "docs": st["docs"], "en_hit": hit[0]["doc"],
                          "zh_hit": zh[0]["doc"], "snippet": hit[0]["snippet"][:60]},
                         ensure_ascii=False, indent=1))
        return 0
    finally:
        DB_PATH = old
        for p in (a_txt, b_txt, db_file):
            try:
                os.remove(p)
            except OSError:
                pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="build_kb", description="本地文档知识库：建索引 + 检索")
    ap.add_argument("--db", default=None, help="索引文件路径，默认脚本同目录的 kb.sqlite")
    sub = ap.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", dest="db_cmd", default=None, help="索引文件路径")

    sub.add_parser("init", help="初始化数据库", parents=[common])
    sub.add_parser("selftest", help="不依赖任何文件，自检一遍")
    p_ing = sub.add_parser("ingest", help="导入 / 增量更新", parents=[common])
    p_ing.add_argument("roots", nargs="+")
    p_ing.add_argument("--prune", action="store_true",
                       help="让索引与本次扫描范围一致（清掉已删除/被排除的条目）")
    p_ing.add_argument("--exclude", action="append", default=None,
                       help="路径包含该子串则跳过，可多次给（如 --exclude DWGs）")
    p_ing.add_argument("--quiet", action="store_true")

    p_s = sub.add_parser("search", help="检索", parents=[common])
    p_s.add_argument("query")
    p_s.add_argument("-n", "--top", type=int, default=12)
    p_s.add_argument("--doc", default=None, help="只搜路径/文件名含该子串的文档")
    p_s.add_argument("--lang", choices=["en", "zh"], default=None)
    p_s.add_argument("--json", action="store_true")

    sub.add_parser("stats", parents=[common])
    sub.add_parser("compact", help="合并 WAL 并压缩数据库", parents=[common])
    p_d = sub.add_parser("docs", parents=[common])
    p_d.add_argument("--json", action="store_true")

    a = ap.parse_args(argv)
    use_db(getattr(a, "db_cmd", None) or a.db)
    if a.cmd == "selftest":
        return selftest()
    if a.cmd == "init":
        con = connect()
        con.close()
        print(f"initialized {DB_PATH}")
        return 0
    if a.cmd == "ingest":
        s = ingest(a.roots, prune=a.prune, verbose=not a.quiet, excludes=a.exclude)
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "search":
        rows = search(a.query, a.top, a.doc, a.lang, a.json)
        if a.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
        else:
            if not rows:
                print("(无结果)")
            for i, r in enumerate(rows, 1):
                print(f"\n[{i}] {r['doc']}  p.{r['page']}  score={r['score']}")
                print(f"    {r['rel']}")
                if r.get("also"):
                    print(f"    另有同名副本：{', '.join(r['also'])}")
                print(f"    {r['snippet']}")
        return 0
    if a.cmd == "stats":
        print(json.dumps(stats(), ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "compact":
        print(json.dumps(compact(), ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "docs":
        rows = cmd_docs()
        print(json.dumps(rows, ensure_ascii=False, indent=1) if a.json
              else "\n".join(f"{r['vol'] or '-':6} {r['lang']} {r['chunks']:5}块 {r['rel']}" for r in rows))
        return 0
    return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
