# hello

一个最小可运行的 Python 示例项目，仅依赖标准库。

## 运行

```bash
python -m hello
python -m hello DSH
```

输出：

```
Hello, world!
Hello, DSH!
```

## 测试

```bash
python -m unittest discover -s tests -v
```

## 结构

```
hello/
  __init__.py    包入口，导出 greet
  __main__.py    命令行入口（python -m hello）
  core.py        核心函数 greet()
tests/
  test_core.py   unittest 测试用例
```
