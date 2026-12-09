---
name: local-kb
description: 当用户有一堆 PDF/Word/Excel（合同、标书、报告、论文、手册）想"以后直接问"、不想每次都翻文件时使用——在本地建一个全文检索知识库（一个 SQLite 文件，无服务、无向量库、可离线），并把它接到 DSH 里让任何会话都能查。也适用于问"能不能建个知识库""这些文档怎么快速检索""文件太多找不到"。
---

# 本地文档知识库

目标：一堆文件 → 一个 `kb.sqlite` → 任何新会话问一句就能查出「哪份文件第几页」。

**不要**一上来就搭向量库或装 Dify。关键词检索 + agent 做术语翻译，对这种
「术语固定、措辞规范」的文档准确率更高，而且结果可解释（能指到页码）。

## 工具

仓库里的 `kb/build_kb.py`，只用标准库 + pypdf。先自检：

```bash
python kb/build_kb.py selftest     # 不需要任何文件，验证环境
```

## 五步流程

### 1. 先探语料，别急着入库

```bash
# 文件数 / 格式 / 体积分布
```

必查三件事：

- **有没有文字层**。抽两三份看看每页字符数。整本 < 20 字/页 = 扫描件，检索方案失效，
  要 OCR（这是另一件事，先跟用户确认）。
- **页数规模**。几百页几分钟就跑完；几万页要几十分钟，先跑一批验证再全量。
- **有没有图纸类 PDF**（CAD 出图）。这类 PDF 内容流巨大，pypdf 会抛
  `LimitReachedError`，而且抽出来只有图号。用 `--exclude <目录名>` 排除。

### 2. 建索引

```bash
python kb/build_kb.py ingest "<目录>" --db kb.sqlite --exclude DWGs
```

增量：按「大小 + 修改时间」跳过没变的文件，可反复跑。内容重复的副本自动跳过。

### 3. 验证检索质量（关键，别跳过）

```bash
python kb/build_kb.py search "关键词" -n 5
python kb/build_kb.py stats
```

用用户真实会问的问题测，中英文各来几条。查不到通常是三个原因：

| 现象 | 原因 | 处理 |
|---|---|---|
| 中文查不到 | PDF 文本层字符间有空格（`投 标 保 证 金`） | 已内置 `normalize_cjk` 处理 |
| 英文命中差 | 用了缩写 | 往脚本的 `JARGON` 表加映射 |
| 首条是目录页 | 目录页也建了索引 | 已内置 TOC 识别与降权（无正文命中时才出现） |

### 4. 收尾

```bash
python kb/build_kb.py compact --db kb.sqlite
```

合并 WAL 并切回普通日志模式——**不做这步，别的进程只读打开会失败**
（只读 + WAL 需要写 `-shm`）。`ingest` 结束时会自动做一次。

### 5. 接到 DSH，让任何会话都能用

把用法写成用户级 skill：`<dshHome>/skills/<name>/SKILL.md`（本机是
`C:\Users\<用户>\.dsh\skills\`）。它会在**所有**会话的技能目录里出现，不用重启，
不依赖某个对话的上下文。

skill 里要写死：脚本绝对路径、内置 Python 路径、查询词构造表（中文问题 → 英文术语）、
以及「回答必须给出文件名 + 页码」。

## 环境坑（Windows / DSH Desktop）

- **没有系统 Python**：用 DSH 自带的
  `<profile>\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`，
  一律加 `-X utf8`，否则中文输出乱码。
- **pip 装不进去**（沙箱不让写临时目录）：直接下 wheel 解压到脚本旁的 `vendor/`：
  ```python
  url = json.load(urllib.request.urlopen("https://pypi.org/pypi/pypdf/json"))["info"]["version"]
  # 取 *-py3-none-any.whl（纯 Python）或 *-cp39-abi3-win_amd64.whl（abi3 轮子）
  zipfile.ZipFile(io.BytesIO(data)).extractall(VENDOR)
  ```
  脚本会自动把 `vendor/` 加进 `sys.path`。
- **加密 PDF**（AES）需要 `pycryptodome`，同样解压进 `vendor/`。pypdf 找不到加密库时
  报的是 `cryptography>=3.1 is required for AES algorithm`——**装的却是 pycryptodome 也行**，
  那句报错是兜底分支的文案，别被误导。
- **复制目录时的 PowerShell 陷阱**：`Copy-Item a\vendor b\vendor -Recurse` 在 `b\vendor`
  已存在时会变成 `b\vendor\vendor`。要更新依赖先删目标目录再复制。

## 规模参考

- 250 份文档 / 9500 万字 / 337 MB 索引，全量入库约 11 分钟，单次查询 < 100 ms。
- FTS5 在 GB 级文本上毫无压力，不需要额外数据库。

## 已知限制（要主动告诉用户）

- 扫描件、图纸、压缩包内容、`.dwg`/`.rvt` 都进不了库。
- 表格会变成「单元格 | 单元格」的流水文本，能搜到但别指望还原结构。
- 页码是 PDF 页序，不等于文件里印的页码。
- 入库过程中不要查询（WAL 模式），入库完再查。
