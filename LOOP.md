# LOOP — 迭代账本

> 每轮追加一行,不改历史行。新会话先读本文件,再读 `AGENTS.md`,`notes/candidates.md` 找活。

## 当前

- 当前 CAN:—(已收工;HEAD `30638c8`,CAN-001…031 全部 shipped)
- 下一动作:按「停机规则」等真实失败/门禁红/blocker 再开 CAN;评审 minor 不再自动
  立 CAN
- 最新门禁(收工核验):`pytest 171 passed` / `ruff 27 files already formatted` /
  `benchmark 4 passed` / `uv build` 成功
- 数据迁移:`data/evo/proposals.json` 手工补了一条 CAN-005 的 shipped 记录
  (`CAN-AUTO-item-schema-4554623e`,hnrss+pypi_updates),备份在
  `data/evo/proposals.json.bak-20261215`;两者都在 .gitignore 内,远端不可见
- 现状:`crawl(evo=True)`/`run.py` 默认 experience 会写信号,AST 扫描给出 features;
  但新采集尚未在真实网络上跑过一轮,`signals.jsonl` 的历史 198 行仍是静态数据;
  `notes/`、`data/` 不在版本库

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
| 2 | 2026-12-15 | CAN-013 | `evolve` 合并旧 `proposals.json`;+4 测试 | 74 passed(+4) | clean | **reject**(2 blocker);未提交,改动留在工作区 |
| 3 | 2026-12-15 | CAN-013(2) | 遗留 id 别名合并、保留手写字段、类型校验;+5 测试 | 79 passed(+5) | clean | **reject**(hnrss+pypi 集群未覆盖);未提交 |
| 4 | 2026-12-15 | CAN-013(3) | 补 CAN-005 shipped seed、写前全量校验、幂等测试;+2 测试 | 81 passed(+2) | clean | approve;commit+push 见 git log |
| 5 | 2026-12-15 | CAN-014 | 重复 id 守卫 + legacy 别名幂等测试;+2 测试 | 83 passed(+2) | clean | approve;commit+push 见 git log |
| 6 | 2026-12-15 | CAN-015 | feature-reuse 改为单 feature 归属 + 直方图;+2 测试 | 85 passed(+2) | clean | approve;commit+push 见 git log |
| 7 | 2026-12-15 | CAN-016 | `crawl(evo=True)` 追加信号行 + `util.now_iso`;+4 测试 | 89 passed(+4) | clean | approve;commit+push 见 git log |
| 8 | 2026-12-15 | CAN-017 | 信号换行修复 + bookkeeping 门控;+3 测试 | 92 passed(+3) | clean | approve;commit+push 见 git log |
| 9 | 2026-12-15 | CAN-018 | AST feature 扫描 + engine 合并;+5 测试 | 97 passed(+5) | clean | approve;commit+push 见 git log |
| 10 | 2026-12-15 | CAN-019 | 补 strip_jsonp 映射 + 28 参数化用例 | 123 passed(+26) | clean | approve;commit+push 见 git log |
| 11 | 2026-12-15 | CAN-020 | 类作用域扫描 + 坏编码回落;+4 测试 | 127 passed(+4) | clean | approve;提交前拆 CAN-021 时曾被 reject 一次,拆分后重跑 |
| 12 | 2026-12-15 | CAN-021 | UnknownSpiderClass 回落 + BOM + 运行时特征测试;+4 测试 | 131 passed(+4) | clean | approve;commit+push 见 git log |
| 13 | 2026-12-15 | CAN-022 | crawl_many evo 透传 + run.py --evo/--evolve/--usage/--gc;+5 测试 | 136 passed(+5) | clean | approve;gc 曾删 data/evo 被 reject,修 protect 后通过;commit+push 见 git log |
| 14 | 2026-12-15 | CAN-023 | detect_pits + REPORT Pits 段;+4 测试 | 140 passed(+4) | clean | reject 一次(提案渲染缩进回归),修复后 approve;commit+push 见 git log |
| 15 | 2026-12-15 | CAN-024 | 类扫描跟随同模块基类;+2 测试 | 142 passed(+2) | clean | approve;commit+push 见 git log |
| 16 | 2026-12-15 | CAN-025 | run.py --keep {experience,items},默认 experience;+1 测试 | 143 passed(+1) | clean | approve;默认不再写 items.jsonl,记入 Changed;commit+push 见 git log |
| 17 | 2026-12-15 | CAN-026 | experience 自动开 evo + 落盘断言替换类名断言 | 143 passed | clean | approve;默认 experience 写 signals,记入 Changed;commit+push 见 git log |
| 18 | 2026-12-15 | CAN-027 | append_signal(flock + 单次写,读侧共享锁);+4 测试 | 147 passed(+4) | clean | approve;commit+push 见 git log |
| 19 | 2026-12-15 | CAN-028 | fatal crawl 写信号 + close 不覆盖原异常;+3 测试 | 150 passed(+3) | clean | approve;commit+push 见 git log |
| 20 | 2026-12-15 | CAN-029 | BaseException fatal + 取消不被 close 覆盖;+1 测试 | 151 passed(+1) | clean | approve;commit+push 见 git log |
| 21 | 2026-12-15 | CAN-030 | 跨模块基类扫描(相对/绝对/包重导出/项目边界/symlink);+19 测试 | 170 passed(+19) | clean | 5 轮评审 reject 修复后 approve;commit+push 见 git log |
| 22 | 2026-12-15 | CAN-031 | 根类查找按最后绑定;+1 测试 | 171 passed(+1) | clean | approve;commit+push 见 git log |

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
- 2026-12-15(轮 2):CAN-013 被 reject。blocker 1:遗留 `CAN-AUTO-item-schema`
  (无 digest)与新 `-<sha1>` id 对不上,真实副本上同一 cnblogs+solidot 工作被重复
  proposed;blocker 2:同 id 合并把旧手写 title/problem/proposal/module 全量覆盖
  (data/ 不可回滚)。minor:`preserved` 口径不稳定、旧字段类型不校验、既有 summary
  断言被改、缺遗留 id 的二次运行测试。轮 3 全部修掉再送审。
- 2026-12-15(轮 3):CAN-013 再次 reject。blocker:纯文件迁移只命中 cnblogs+solidot,
  hnrss+pypi_updates 仍以 proposed 重现(旧 proposals.json 无该集群记录)。按评审给的
  第二条路径处理:在 `data/evo/proposals.json` 手工补一条 CAN-005 的 shipped 记录
  (`CAN-AUTO-item-schema-4554623e`),先备份为 `data/evo/proposals.json.bak-20261215`;
  代码不做站点特例。minor:缺字段会在写盘后抛 KeyError、`preserved` 把缺 status 算已决、
  既有 summary 断言被削弱、legacy 测试未逐字段断言——全部修掉。
- 2026-12-15(轮 4):CAN-013 approve。真实 data/evo 新副本首跑:198 runs / 42 spiders /
  9 proposals / 6 decided carried over,open 只剩 3 条(2 个新 schema 集群 + feature-reuse),
  已 ship 集群无一以 proposed 重现;二次运行三份产物 byte 相同。评审留下的 minor
  (重复 id 校验、legacy 别名路径的 byte 幂等测试)立为 CAN-014。
- 2026-12-15(轮 5):CAN-014 approve。门禁 83 passed;真实 data 副本验证重复 id 守卫
  不误伤(9 条 id 全唯一,二次运行 byte 相同)。评审留一个 corner case:旧文件同时有
  `CAN-AUTO-item-schema` 与同 sites 的 digest 行时,别名只消费一条、另一条作为退役
  条目保留(真实 data 不存在此组合)——留作后续 CAN。
- 2026-12-15(轮 6):CAN-015 approve。干净目录首跑 feature-reuse sites=42 / score=0.6
  (`http.delay` 42 站,`parse.json` 21 站),直方图与独立重算一致;带旧 proposals 的
  目录里 sites/score 更新、旧手写文本按 CAN-013 保留(预期交互,非虚报)。
- 2026-12-15(轮 7):CAN-016 approve。真实 fake fetcher 烟测:1 行合法 JSONL,
  `evolve()` 得 runs=1/spiders=1/proposals=0;evo 开/关返回统计完全一致、
  benchmark 无回归;默认 `evo=False` 不写盘。评审留的 minor(失败路径不写信号、
  无尾换行拼接、非 evo 路径 bookkeeping、run.py 未接线、错误字段无测试)立为 CAN-017。
- 2026-12-15(轮 8):CAN-017 approve。独立复验:无尾换行旧文件追加后 `read_signals`
  得 2 行;`evo=False` 下 failure_samples/item_keys/yield_requests 全不更新、无文件;
  evo 开/关返回统计逐键相等。评审留一个并发写竞争窗口(单写者假设)未处理,记入后续。
- 2026-12-15(轮 9):CAN-018 approve。42 个有历史记录的 spider 逐条比对最新 feature,
  只有 4 个 netease spider 缺 `extract.jsonp`(映射漏 `strip_jsonp`),其余一致;
  HN 最新记录 5 个特征完全复现。评审留的 minor(补 strip_jsonp、模块级 vs 类体、
  假阳性、非 UTF-8 回落、映射覆盖)留待后续轮。
- 2026-12-15(轮 10):CAN-019 approve。42 个 spider 的最新 feature 与历史记录逐条比对,
  missing 已为空;`_CALL_FEATURES` 22 项 / `_ATTR_FEATURES` 6 项全部有参数化断言,
  期望值硬编码非自证。评审 minor:同一 feature 的多调用去重没有组合用例,留待后续。
- 2026-12-15(轮 11):CAN-020 approve。42 spider 按类名扫描与历史 feature 比对 missing=0;
  javbus 不再出现模块级 media/pipe.jsonl;默认 class_name=None 行为逐字节不变;
  坏编码源码回收运行时特征。轮 12 评审先 reject:发现 CAN-020 未提交就把 CAN-021
  叠在工作区——已把 CAN-021 暂存到 /tmp、先单独提交 CAN-020。
- 2026-12-15(轮 12):CAN-021 重放并修评审 minor——`UnknownSpiderClass` 回落、
  UTF-8 BOM 源码用 `utf-8-sig` 读取、回落时保留运行时特征、engine 层 SyntaxError
  不静默回落。

## 余下 backlog（12 轮用完时未做）

- 信号并发写竞争窗口（单写者假设，见轮 8 评审）
- 基类/模块级 helper 里的 feature 不纳入类作用域扫描（见轮 11 评审）
- `notes/README.md` 的 pit 规则（`detect_pits` / `ERROR_RATE_PIT`）未实现
- 2026-12-15(轮 13):CAN-022 approve。`crawl_many` 两分支均透传 evo;run.py
  `--evo`/`--evolve`/`--usage`/`--gc` 可用。评审首轮 reject:`--gc` 默认策略会连
  `data/evo` 一起删(GCPolicy 未传 protect),已加 `protect=("evo",)` 并用
  max_spider_bytes=0 的压力测试钉住;真实 `--usage` / `--gc --dry-run` 烟测通过。
- 2026-12-15(轮 14):CAN-023 approve。`detect_pits` 三条规则(health/challenge/empty)
  + REPORT `## Pits`;真实 signals 副本 4 条 challenge pit、5 条 proposal 全部渲染且
  顺序正确。首轮被 reject:`for proposal` 被缩进进 `if not proposals`,已修并补
  「proposal + pit」组合测试、阈值边界、多 pit 测试。
- 2026-12-15(轮 15):CAN-024 approve。42 个真实 spider 的默认扫描/类作用域扫描
  与 HEAD 逐字节一致(都直接继承导入的 Spider);本地 Base 的 parse 能并入子类;
  循环继承终止、跨模块基类不追。评审留的重复类名/跨模块同名冲突/多级/循环测试
  见 CAN-025。
- 2026-12-15(轮 16):CAN-025 approve。`run.py --keep items` 才落 items.jsonl,
  默认 experience 不落 item 产物(行为变更已记 CHANGELOG Changed)。评审 minor:
  help 文案「experience 只写 evo 信号」与默认 `--evo=False` 不一致、缺落盘断言、
  类名断言脆——立 CAN-026 处理。
- 2026-12-15(轮 17):CAN-026 approve。`run.py` 默认 experience 现在真的写 evo 信号
  (对齐文档),`--keep items` 正交;测试改成 fake fetcher 端到端,断言 items.jsonl /
  signals.jsonl 四种组合的落盘,不再依赖类名。评审 minor(--evo help 文案、items
  组合仍存在断言)已在本轮补掉。
- 2026-12-15(轮 18):CAN-027 approve。`append_signal` 用 POSIX `flock(LOCK_EX)`
  包住「末字节探测 + 单次 write + flush」,读侧 `LOCK_SH`;无 fcntl 平台退回单次
  O_APPEND 写(docstring 写明不保证跨进程原子性)。8 线程 × 25 次后 200 行全可解析,
  fcntl=None 回落也有测试。评审建议的跨进程 multiprocessing 用例未加(本机 4 进程
  手工验证 200 行通过),留作后续。
- 2026-12-15(轮 19):CAN-028 approve。fatal crawl 现在也写一行信号(exception 填
  "Type: message"),pipeline.close 抛异常不再覆盖原始 fatal;close 失败且无 fatal 时
  以 close 异常为最终异常并写对应信号。轮 20 评审前发现 CAN-029 又叠在工作区,
  已拆分先提交 CAN-028。
- 2026-12-15(轮 20):CAN-029 approve。取消路径现在用 BaseException 记录 fatal,
  只有 Exception 才写信号;取消 + close 抛 ValueError 时最终抛 CancelledError、不写
  信号。评审指出的「已有 Exception fatal 时又被取消」的嵌套边界未处理,记入 backlog。
- 2026-12-15(轮 21):CAN-030 approve。`scan_spider_features` 现在跟随项目内跨模块
  基类:相对/绝对导入、包 `__init__` 重导出、`from . import X`、`import pkg as x`、
  子模块属性;seen(path,class) 防循环、深度 4;项目根外的文件、symlink 逃逸、
  框架 `zerg` 包自身一律不跟。41 个可发现 spider 的类作用域扫描与 HEAD 0 diff。
  评审共 5 次 reject(框架基类被扫、symlink、level 越界、嵌套作用域、多重重导出),
  逐条修复;剩余 minor:根类「class 后 import」绑定、模块级 if/try 绑定。
- 2026-12-15(轮 22):CAN-031 approve。根类查找与基类绑定同规则:顶层 ClassDef 与
  import 按 lineno 取最后绑定;最后是 import 时只解析它,失败不回退。补 class→import
  测试。评审留下的 import→class/失败不回退/深度上限用例留作覆盖类 backlog。

## 停机规则（2026-12-15 收工后生效）

1. **backlog 冻结。** 不再从评审 minor 直接立 CAN。
2. 只有三种情况允许开新 CAN:真实 `run.py` 抓取失败/回归且有站点证据;五项门禁红;
   已 ship 代码上出现 blocker。
3. 评审 minor 进下方「已知 minor」清单,不自动升级;同一问题第二次出现、或人点名,
   才升级为 CAN。
4. 每个 feature 最多一条加固 CAN。

## 已知 minor（不立 CAN）

- 模块级 `if` / `try` 内的 import/ClassDef 不参与 feature 扫描绑定(docstring 已注明;
  `try: from .new import Base except ImportError: ...` 会丢 feature)
- 扫描深度上限 4 没有专门用例
- `import → class` 方向、最后绑定解析失败不回退,只有人工验证,无用例
- 继承边界:重名类组合(循环已有用例)
- 「已有 Exception fatal 时又被取消」的嵌套边界
- close-only 失败(无 fatal)用例
