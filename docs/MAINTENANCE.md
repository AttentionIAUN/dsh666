# 维护手册

这份文件是给「每周一 09:00 的维护会话」看的：即使没有历史对话上下文，照着它也能跑通。

## 仓库约定

- **只用标准库**，不引入第三方依赖；`tests/` 里不要发真实网络请求（用本地 fixture）。
- 提交信息用中文，`type: 标题` 前缀（`feat:` / `fix:` / `test:` / `docs:` / `chore:`）。
- 每次改动都要：加/改测试 → 跑全量测试 → 更新 `README.md` 对应段落 → 更新 `docs/IDEAS.md` 状态。
- 用户偏好「小而好玩」，不要一次性铺开大工程。

## 这台机器的环境坑（重要）

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `python` / `node` 命令不存在 | PATH 里没有 | 用 DSH 自带解释器：`C:\Users\01495053\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe` |
| `git fetch/push` 报 `schannel: AcquireCredentialsHandle failed: SEC_E_NO_CREDENTIALS` | Windows schannel  TLS 在此进程下不可用 | 加参数 `-c http.sslBackend=openssl` |
| 推送要求用户名密码 | 本机没有持久凭据 | 没凭据就不要硬试：本地提交后在报告里写「待推送」，等用户给 token |
| B 站接口 412/403 | 缺 `buvid3` Cookie 或触发风控 | 先 GET 首页拿 Cookie，再调接口；`bilinote.py` 里已实现并带重试 |
| 控制台中文乱码 | 代码页 | 跑 Python 时加 `-X utf8` |
| 推送报 `refusing to allow a Personal Access Token to create or update workflow` | token 缺 `Workflow` 权限，且 GitHub 按路径拦截 | CI 暂存 `docs/ci.yml`；拿到权限后 `git mv docs/ci.yml .github/workflows/ci.yml` 再推 |

## 每次维护的固定动作

1. `git log --oneline -5` + 读 `docs/IDEAS.md`，挑一条「待做」。
2. 实现它：一个文件、几十行、附测试。
3. 验证：跑全量测试，并且**实际执行**新功能（拿到真实输出，不要只跑测试就宣称可用）。
4. 通过后：更新 README 与 IDEAS 状态，`git add -A && git commit`。
5. 尝试推送：`git -c http.sslBackend=openssl push`（有凭据才会成功；失败不算问题）。
6. 如果验证发现是**已有功能坏了**（接口漂移、测试红了），优先修它，新增想法顺延。

## 报告格式（发回给用户）

```
## 本周新增：<一句话>
- 改了什么：<文件 + 行为>
- 验证：<真实输出摘要 / 测试数量>
- commit：<hash>（已推送 / 待推送）
- 下周建议：<IDEAS 里下一条，或提醒用户给凭据>
```
