# LOOP — 迭代账本

> 每轮追加一行,不改历史行。新会话先读本文件,再读 `AGENTS.md`,`notes/candidates.md` 找活。

## 当前

- 当前 CAN:—(`CAN-012` 已 ship)
- 下一动作:CAN-013 — `evolve` 重写 `proposals.json` 时保留既有条目的 `status` /
  `source_pits`,避免首跑清空 5 条 `shipped` 并把已 ship 的 `require_keys` 重新提案
- 最新门禁(轮 1 后):`pytest 70 passed` / `ruff 27 files already formatted` /
  `benchmark 4 passed` / `uv build` 成功
- 已知缺口(不阻塞):`crawl(evo=...)` 采集端仍缺,`signals.jsonl` 是静态历史
  (198 runs / 42 spiders);`notes/`、`data/` 不在版本库

### 开跑前基线(2026-12-15 实测,顺序即门禁顺序)

- `uv run ruff check .` → `All checks passed!`
- `uv run ruff format --check .` → `25 files already formatted`
- `uv run pytest -q` → `56 passed in 0.56s`
- `uv run pytest benchmarks/ --benchmark-only --benchmark-min-rounds=1` → `4 passed in 2.97s`
  (min: parser 2.68ms / scheduler 6.60ms / engine 17.41ms / fan-out 1.22ms)
- `uv build` → `zerg-0.2.0.tar.gz` + `zerg-0.2.0-py3-none-any.whl` 构建成功
- 推送通道:`git push --dry-run origin main` → `54c9143..4605249  main -> main`(exit 0,
  本地领先 1 个 commit `4605249 Add agent loop scaffolding`,可推)
- 候选池:`notes/candidates.md` 11 条(CAN-001…011)全部 `shipped`,0 条 `accepted`;
  `data/evo/proposals.json` 唯一未 ship 的 `CAN-AUTO-feature-reuse`(score 1.04,
  module=docs)原文 "No code change yet" → 产不出 `zerg/` 或 `tests/` 改动
- 根因:`notes/README.md` 描述的 evo 引擎(`zerg/evo.py`、`python -m zerg.evo`、
  `run.py --evolve`、`crawl(evo=...)`、`scan_spider_features`)在仓库与全部 git
  历史里都不存在(`git log --all -- zerg/evo.py` 为空)

## 记录

| 轮 | 时间 | CAN | 改动 | pytest | ruff | 结果 |
|---|---|---|---|---|---|---|
| 0 | — | — | 账本初始化,未开始 | — | — | — |
| 1 | 2026-12-15 | CAN-012 | 新增 `zerg/evo.py` + `tests/test_evo.py`(14 测试):signals→memory/proposals/REPORT,`python -m zerg.evo`;真实 signals 副本烟测 198 runs / 42 spiders / 5 proposals | 70 passed(+14) | clean | approve(同族独立评审,已授权降级);commit+push 见 git log |

## Blocked

- `候选池` — 已解除(2026-12-15):CAN-012 让 `data/evo/proposals.json` 可再生;
  人已授权「按证据逐轮补 CAN」。
- `采集端` — `crawl(evo=...)` 尚无实现,`signals.jsonl` 不会增长 — 需要后续 CAN
  (不阻塞本轮,已在 CAN-012 的 decision 里显式留作后续)。

## 决策与分歧

- 2026-12-15:开轮前候选池为空。**不虚构 CAN**;人授权「按证据逐轮补 CAN」后,
  补 CAN-012(evo 聚合);采集端、AST 扫描、`run.py --evolve` 各自留作后续 CAN。
- 2026-12-15:评审模型族降级——环境只有 DeepSeek 一家(`list_subagent_models`),
  经人授权用同族模型 + 零共享上下文做独立评审;不代表等同于换家族。
- 2026-12-15:评审 approve(5 条 minor 均不阻塞)。其中「`evolve` 覆盖旧
  `proposals.json` 会丢 `shipped` status」立为 CAN-013;feature-reuse 站点并集虚报、
  无 ts 时非确定性、缺 pits 段、采集端缺失留待后续轮。
