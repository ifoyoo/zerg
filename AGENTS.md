# zerg

异虫,倾巢而出 — 小而锐。核心包是 `zerg/`;`spiders/` 是本地爬虫应用,不属于发布核心。

## 循环规矩

- **每轮只推进一条 CAN**:`notes/candidates.md` 里 `status: accepted` 的那条,做完再开下一条。
- 没有 `accepted` 时,取 `data/evo/proposals.json` 中票数最高的 `CAN-AUTO-*`,先补进 `candidates.md` 再动手。
- 一次改动只服务这条 CAN。顺手重构、顺手加功能,直接放弃。
- 先写**无网**测试,再改实现。测试不许碰网络。

## 门禁(顺序固定,五项全绿才算完)

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run pytest benchmarks/ --benchmark-only --benchmark-min-rounds=1
uv build
```

改到 `spiders/` 时额外跑(该目录被 ruff exclude,显式路径才会真检查):

```bash
uv run ruff check spiders/<file>.py
```

## 禁止

- 改已有断言、加 `skip` / `xfail` 让测试变绿
- 加 `noqa` / `type: ignore`,或扩大 `.pi-lens.json` 里的既有豁免
- 吞异常、无限重试、绕过 rate limiter 或 `allowed_domains`
- `git add -A`、`git reset --hard`、删除 `data/` 下的运行产物
- 在核心包里为单个站点加特例分支

## 实时冒烟(可选,失败先归因再改代码)

```bash
uv run python run.py <spider>
```

- 站点结构变了 → 改选择器,同时补一个 fixture
- 429 / 403 / 验证码 → **不改代码**,记进 `notes/pits.md`,降级或放弃该站
- 超时 / 连接失败 → 先怀疑网络,不要开始改逻辑

## 收尾

1. `notes/candidates.md`:该条改 `status: shipped`,填版本与模块
2. `CHANGELOG.md`:`[Unreleased]` 下按 Keep a Changelog 记一行
3. `LOOP.md`:追加本轮记录,指标写实测数字
4. 需要独立评审时,按 `REVIEWER.md` 起一个 subagent,换模型家族

## 提交与推送

一轮只在**同时满足**下面三条时才提交:

1. 五项门禁全绿(贴的是自己刚跑出来的输出,不是回忆)
2. 独立评审 verdict 是 `approve`(按 `REVIEWER.md`,换模型家族)
3. 这一轮确实改了 `zerg/` 或 `tests/` 下的文件

提交规则:

- **一个 CAN 一个 commit**。message 第一行 `CAN-00X: 一句话`,正文两行:改了什么、门禁结果
- 只 `git add <本轮改动的具体文件>`,禁止 `git add -A` / `git add -u`
- 推送 `git push origin main`,禁止 `--force`、禁止 `--amend` 已推送的提交
- `git push` 失败(认证 / 网络 / 被拒)→ **立即停**,不重试、不换方式绕过,在 `LOOP.md` 标 `blocked` 并汇报
- 评审 `reject` 或 `needs-evidence` → 不提交,按 findings 改,下一轮重来
- 门禁红 → 不提交,不许为了让门禁变绿而改门禁

## 停机

- 同一 CAN 连续 3 轮指标无变化 → 标 `blocked`,`LOOP.md` 写清卡点
- `pytest` 通过数下降 → 立即停,这是回归不是进展
- 为了过门禁而修改门禁 → 立即停
- `git push` 失败且你无法自行解决 → 立即停

## 版本库

`spiders/`、`notes/`、`data/` 都在 `.gitignore` 里。这三处的改动默认不进版本库,也不能 `git checkout` 回滚。
所以每轮改动必须小到能手工撤回。`notes/candidates.md` 的 `shipped` 状态只在本地,远端靠 commit message 里的 `CAN-00X` 追溯。

## 本地与 CI 的差异

本地 `.venv` 是 3.13,CI 跑 3.12 / 3.13 / 3.14 三档 + `uv build`。改动若涉及新语法或版本相关行为,别假设本地通过就够。
