# dsh666

几个小而可运行的 Python 小东西，仅依赖标准库。

## hello

最小示例包：一个 `greet()` 函数和 `python -m hello` 入口。

```bash
python -m hello
python -m hello DSH
```

```
Hello, world!
Hello, DSH!
```

## bilinote —— 把 B 站视频字幕整理成学习笔记

`bilinote.py` 读视频字幕，切段落、分章节、抽关键词，输出带时间戳跳转的 Markdown 笔记。

```bash
python bilinote.py --demo                       # 内置示例字幕，立刻看效果
python bilinote.py BV1uPCvzzEGC                 # 在线：抓视频信息 + 字幕
python bilinote.py --srt talk.srt -o notes/talk.md   # 本地 SRT 字幕
python bilinote.py BV1uPCvzzEGC --cookie env:BILI_SESSDATA -o notes/x.md
```

示例输出（`--demo`）：

```markdown
# 示例：费曼学习法讲座（内置字幕）

## 关键词

`费曼学习法` · `复习` · `用一句话` · `卡点` · `记忆` · `熟悉感`

## 笔记大纲

### 01. [00:02] 地方
- 讲不通的地方，就是你没真正理解的地方，这就是卡点。

### 03. [00:58] 熟悉感 · 输出
- 很多人复习靠反复看书，这会产生熟悉感，而熟悉感会被误认为掌握。
- 费曼学习法用输出倒逼输入，输出暴露的漏洞比阅读暴露的多得多。
```

笔记是怎么来的（没有大模型参与，纯启发式）：

1. **字幕 → 段落**：按停顿（>1.6s）、句末标点和长度切段。
2. **段落 → 章节**：长停顿（>40s）或每 5 段切一章，章节标题取该章最热关键词。
3. **关键词**：统计中文 2~5 元片段与英文词，过滤虚词、去掉被长词包含的碎片（`悉感` ⊂ `熟悉感`），按「词频 × 长度」排序。
4. **要点**：给每句打分（命中关键词权重之和），每章取前 2 句，保持原文顺序。

关于字幕：B 站的 CC 字幕多数视频没有，AI 字幕需要登录态。工具会先访问首页拿 `buvid3` 再调接口，没有字幕时仍输出标题/UP主/简介并给出获取指引。要 AI 字幕，浏览器登录后在 Cookie 里取 `SESSDATA`：

```bash
# PowerShell
$env:BILI_SESSDATA = "你的 SESSDATA"
python bilinote.py BV1xxx --cookie env:BILI_SESSDATA
```

已知限制：启发式标题偶尔会挑到 `能否`、`地方` 这类词，句子断点对无标点的口语字幕也不完美。想要更好的摘要，可以在这里接一个 LLM 重写步骤。

## local-kb —— 把一堆文档变成可检索的本地知识库

`kb/build_kb.py` 把 PDF / Word / Excel 抽成文本、建成 SQLite FTS5 索引，之后中英文
关键词都能查，结果带「文件名 + 页码」。不联网、不起服务、不用向量模型。

```bash
python kb/build_kb.py selftest                        # 自检，不需要任何文件
python kb/build_kb.py ingest "D:\docs" --db kb.sqlite  # 建索引（增量）
python kb/build_kb.py search "performance bond" -n 5   # 查
python kb/build_kb.py search "履约保证金" -n 5            # 中文也走
python kb/build_kb.py stats
```

输出形如：

```
[1] VOLUME 1-01.pdf  p.47  score=16.478
    ...10 Performance Bond 10.1 Applicability of Performance Bonds...
```

设计取舍：这类文档术语固定、措辞规范，**关键词检索的准确率往往高于语义检索**，
而且可解释（直接指到第几页）。真正的难点是「中文提问 vs 英文原文」，交给 agent
在查询前做术语翻译即可，不需要 embedding 模型。

细节见 [`kb/README.md`](kb/README.md)，流程说明见 [`.dsh/skills/local-kb/SKILL.md`](.dsh/skills/local-kb/SKILL.md)。

## 结构

```
hello/
  __init__.py      包入口，导出 greet
  __main__.py      命令行入口（python -m hello）
  core.py          核心函数 greet()
kb/
  build_kb.py      文档 → 本地全文检索知识库
  README.md        用法与设计取舍
.dsh/skills/local-kb/
  SKILL.md         把建库流程固化成可复用的 skill
tests/
  test_core.py     hello 的测试
  test_bilinote.py bilinote 的测试（字幕解析、切段、关键词、渲染）
bilinote.py        B站字幕 → Markdown 笔记
examples/demo.srt  示例字幕
```

## 测试

```bash
python -m unittest discover -s tests -v
python kb/build_kb.py selftest
```
