# local-kb —— 把一堆文档变成可检索的本地知识库

一堆 PDF / Word / Excel 找不到东西时，用这个建一个**本地全文检索库**：
一个 SQLite 文件，不联网、不起服务、不用向量模型，查询结果带「文件名 + 页码」。

```bash
python kb/build_kb.py selftest            # 先自检，不需要任何文件

python kb/build_kb.py ingest "D:\docs" --db kb.sqlite          # 建索引（增量，可反复跑）
python kb/build_kb.py search "performance bond" -n 5           # 查
python kb/build_kb.py search "履约保证金" -n 5                   # 中文也能查
python kb/build_kb.py stats                                    # 看看库里有什么
python kb/build_kb.py docs                                     # 文档清单
python kb/build_kb.py compact                                  # 压缩（一般不用手动跑）
```

## 为什么不用向量库

这类文档**术语固定、措辞规范**（合同、标书、报告、规范），关键词检索的准确率往往
高于语义检索，而且结果可解释——能直接指到「第 47 页第 10.3.2 条」。

真正的难点是「中文提问 vs 英文原文」，这交给 agent 在查询前做术语翻译就够了，
比塞一个 embedding 模型更可控，也不用下载几百 MB 的模型。

## 它做了什么

1. **抽取**：PDF 用 pypdf 逐页取字，DOCX 保留段落和表格，XLSX 按 sheet 按行。
   每块都记下「哪个文件、第几页」。
2. **索引**：SQLite FTS5。英文走 porter 词干（bid / bidding / bidder 归一），
   中文走二元切分（`投标保证金` → 投标/标保/保证/证金）。
3. **检索**：查询词展开缩写和同义词 → FTS5 BM25 → 返回片段和页码。
   - 目录页自动降权，不会把「......47」那种行排在前面
   - 同一段文字出现在多个副本里时合并，标注「另有同名副本」

## 依赖

- Python 3.10+（DSH 自带运行时即可）
- PDF 需要 `pypdf`，加密 PDF 还需 `pycryptodome`
- DOCX/XLSX 用标准发行版里就有的 `python-docx` / `openpyxl`

pypdf 装不上时（比如 pip 被沙箱挡住），把 wheel 解压到 `kb/vendor/` 即可，
脚本会自动加入 `sys.path`：

```python
import io, json, urllib.request, zipfile
meta = json.load(urllib.request.urlopen("https://pypi.org/pypi/pypdf/json"))
ver = meta["info"]["version"]
url = next(f["url"] for f in meta["releases"][ver] if f["filename"].endswith("-py3-none-any.whl"))
zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(url).read())).extractall("kb/vendor")
```

## 已知限制

- **扫描件无效**：没有文字层的 PDF 抽不出字，需要 OCR（本工具不含）。
- **图纸类 PDF 建议排除**：CAD 出图的内容流很大会触发解析上限，且抽出的文字价值低。
  用 `--exclude DWGs` 之类跳过。
- **表格结构会丢**：大表变成「单元格 | 单元格」的流水文本，能搜到但别指望还原。
- **页码是 PDF 页序**，不一定等于文件里印的页码。
- **入库过程中不要查询**：库处于 WAL 模式，`ingest` 结束会自动切回普通模式。

## 接到 DSH

想让任何会话都能用，把这个流程写成用户级 skill：
`<dshHome>/skills/local-kb/SKILL.md`（见仓库里 `.dsh/skills/local-kb/SKILL.md` 的模板）。
里面要写死脚本绝对路径、Python 路径、以及「回答必须给出文件名 + 页码」。
