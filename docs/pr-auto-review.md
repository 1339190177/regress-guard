# PR 自动评审协议（独立第二通道）

> 版本（批 172）。来源：super-agent 采用工程实战（REGRESS-2026-169/170，
> 2026-11-02 沙箱首飞 PR#6）+ 官方 auto-merge 安全模型的替代设计（其模型
> 依赖 GitHub 分支保护，私有仓无 Pro 不可用——本协议以自家门禁链替代）。
> 本文是 PR 自动评审的**唯一属主文档**：评审自动化 prompt 与本协议冲突时，
> 以本文为准并回写 prompt。

一句话原则：**评审者与执行者分权，机器只裁"验证完备+判据相符"，
模糊一律升级人类，拒绝权永远留人。**

## 为什么需要独立评审

super-agent 的 worker 已经受提交门禁约束（测试绿才能 commit）——但那是
执行者**自环境**的验证。独立评审补三件事：①hermetic 复核（全新 clone
重跑测试，防环境漂移与自报失真）；②需求保真度的机器可判部分（清单验收
判据逐条对照 diff 与测试证据）；③把"合并"这个不可逆动作的决定权放在
执行体之外的第二通道。

## 评审协议（给评审 agent 的教程）

对注册表（见下节）中每个仓库的每张 `state=open` 且作者为该仓 agent 账号
的 PR，**顺序执行六步判据**。任何一步失败或模糊 → 该 PR 进入升级态，
不再继续后续步骤（早停省算力）。

1. **【边界】** PR 的 diff 文件集必须 ⊆ PR 内所含清单（`.regress/manifests/
   *.md`，随 PR 提交）的 `planned_changes` ∪ `.regress/**`（治理产物自身
   允许入 diff）。同时逐文件对照该仓 `.regress/config.json` 的
   `boundary.forbidden`——触禁改区即失败。PR 内无清单 = 升级（不是拒绝：
   可能是清单缺失的流程违规，让人裁）。
2. **【体量·记录性】** `gh pr diff <N>` 总行数（增+删）对照该仓
   `pr_review.max_diff_lines`（缺省 200）。**2026-11-02 人类策略升级
   （不冲突默认合并）：本判据降级为记录性——超限不拦截、不升级，仅在
   合并 subject 与 journal 事件里注明**。阻断判据见决策段。
3. **【描述】** PR body 需含该仓 `pr_review.require_pr_sections` 的每一段
   （缺省：背景/改动/验证）。缺段 = 升级。
4. **【验证·hermetic 重跑】** 不信 PR 描述里的"测试已过"：
   ```
   TMP=$(mktemp -d /tmp/prrev-XXXX)
   git clone --quiet https://github.com/<repo>.git $TMP/repo
   git -C $TMP/repo fetch --quiet origin pull/<N>/head && git -C $TMP/repo checkout --quiet FETCH_HEAD
   python3 ~/.zcode/regress-guard-hooks/lib/test_runner.py $TMP/repo
   rm -rf $TMP   # 用后即清
   ```
   退出码 0 且 JSON `status=passed` 才算过（test_runner 自动探测
   jest/vitest/pytest/mvn/gradle/go，timeout/parallel 读该仓 .regress 配置
   ——与提交门禁同一事实源）。失败/超时 = 升级。
5. **【判据】** 读 PR 内清单的验收要点/EARS 行，逐条对照 diff 与第 4 步
   测试结果找证据。**任一条找不到可对应的证据，或判据本身含糊到无法
   机械对照 = 升级**。此步禁止发挥想象补证据。
6. **【人类信号】** `gh pr view <N> --json reviews`：存在
   `CHANGES_REQUESTED` 状态的 review → 不动该 PR，升级。

**按仓可选判据⑦⑧（批252，v2.8.49；缺省关——未开的仓六判据行为逐字节不变）**：
仓 `.regress/config.json` 的 `pr_review.require_rehearsal` /
`pr_review.require_independent_review` 只认**布尔真**（`is True`——字符串
"true"/"false"/数字 1 一律不开闸，返修 W6），且至少一份清单 `tier` 为 M/L
（没写按缺省 M 算；显式其它值——S/A/P/ML/列表/数字——不触发，口径对齐
plan_approve 的 `tier in ("M","L")`，返修 W7），且 PR 改动含非文档文件
（非文档=路径不匹配 `*.md`、`docs/**`、`**/docs/**`、`.regress/**`）时，
**逐清单**追加执行（返修 W5：每份触发的清单各自满足⑦⑧，不再取「排序
最后一份」的合并视图——借他单证据空过是假阴性通道）：

7. **【演练·require_rehearsal】** 每份触发清单的 `rehearsal.evidence` 非空
   （`{{...}}` 模板占位原样照抄=未填=红，返修 W4）；探针取各触发清单
   `fragile_points` 里 `kind: machine` 条目的并集——`verify` 缺失/null/空白
   不计入（等于一条探针都没有，返修 W1）、`human_check:` 前缀是感官终验
   不复跑——在 hermetic 克隆里实跑全部退出 0（总预算 60 秒，单条超时或
   非零=红并点名）。**探针必须是自己能结束的命令**：后台起的服务自己收尾、
   输出重定向掉；探针在新会话起步，超时/异常按进程组整树 SIGKILL，不留
   孤儿（返修 W3）。清单一条这样的探针都没有=红。同 PR 头不重跑（沿用
   按头终态封口）。
8. **【独立评审·require_independent_review】** 每份触发清单的
   `independent_review.by` 与 `independent_review.report` 都非空字符串
   （`{{...}}` 占位=未填=红，返修 W4）。

升级评论对⑦⑧的失败原因各附一句「怎么补」的教学行（返修 W8）。已知不修
（批252 记账）：hermetic `test_cmd` 输出含非 UTF-8 字节时与⑦探针同病
（未加 `errors="replace"`，本批只修探针侧）；同头并发两轮 sweep 各自判定、
可能各调一次 merge——按头封口在进程内，要真闸须文件锁，等有实害再修。

**决策（不冲突默认合并，2026-11-02 起）**：**阻断项**=①边界、③描述、
④hermetic 测试、⑤判据对照、⑥人类信号（开了⑦⑧的仓加上⑦⑧），外加
mergeable≠MERGEABLE——
阻断项全过即**默认合并**（`gh pr merge <N> --merge --subject
"auto-review: passed …"`，体量超限时 subject 附注明）；任一阻断项失败或
模糊 → 升级（单条 chat 推送：PR 链接+卡在哪条判据）。体量②为记录性
判据不阻断。**没有自动拒绝态**：机器不合时只升级，关闭/拒绝由人执行。

**红线**：永不 force push；永不操作注册表之外的仓库；token 永不回显；
不创建/修改/删除任何定时任务；同轮多 PR 的升级合并为一条推送；每张 PR
的判定（六步逐项结果）落 `journal add pr_review` 事件；任何工具连续失败
×2 → 停手记 backlog。

## 项目接入指南（适配不同项目）

新项目接入 = 三步，全部缺省可推导：

1. **注册**：工作区 `.regress/pr-review-repos.json` 数组加一行
   `{"repo": "<owner>/<name>", "agent_login": "<agent 账号>", "since": "<接入日>"}`。
   评审自动化只认这张表——不在表里的仓永不触碰。
2. **仓内配置（可选）**：目标仓 `.regress/config.json` 加 `pr_review` 块：
   `{"max_diff_lines": 200, "require_pr_sections": ["背景","改动","验证"],
   "agent_login": "..."}`——全缺省时用上文缺省值。**测试命令零配置**：
   test_runner 按仓自动探测（pytest/jest/vitest/npm-test/mvn/gradle/go）。
   要把「推 PR 前真实演练」「送审前独立审查」做成机械判据的仓再加
   `"require_rehearsal": true` / `"require_independent_review": true`
   （判据⑦⑧，模板 `templates/regress-manifest.md` 的 `rehearsal`/
   `independent_review` 两块是它们的落产物；缺省关，未开仓零影响）。
3. **worker 侧约定**：目标仓 `AGENTS.md` 按 regress-sandbox 模板写机器通道
   协议（立 in-progress 清单+验收判据 EARS 化+PR 描述三段+行尾套件计数）
   ——评审六步的判据原料全部来自 worker 按协议产的清单与描述。

## 接入专题（批175 补）

**双分支仓（开发/发布分流）**：默认分支应设为**开发分支**（如 dev）——
super-agent 的 worktree 基线与 CI 观察都锚定 origin/HEAD，默认分支若为
发布分支（main），agent 会基于过时基线工作制造冲突风暴。发布门
（dev→main 的合并）永远由人把持，评审自动化不触碰。

**`pr_review.test_cmd` 覆盖**：多项目仓/非标测试栈（test_runner 自动探测
不可用）在仓 `.regress/config.json` 声明 `pr_review.test_cmd`——评审 ④
在 hermetic clone 内执行该命令（shell 语义），exit 0=过，输出尾行进
journal 作证据。未声明则维持 test_runner 自动探测。**计数口径（批177）**：
test_cmd 输出尾行若非 `{passed,total}` JSON（如 pnpm 多步链），④与合并
主题行标 **`exit0`**（以 exit code 为准的诚实口径）而非误导性的 `-1/-1`；
⑤的"全绿"措辞行在此口径下仍按 exit code 对账。

**治理随仓分发模式**（worker 的 hermetic clone 里守卫由此生效）：
- 提交 `.regress/config.json`（执行阀/禁改区/pr_review 配置）与
  `.regress/manifests/`（工单清单随 PR 入库）进仓
- `.gitignore` 排除 `.regress/` 运行态（journal/history/test-cache/
  .expect-commit/tmp/ 等）——配置与清单入库，状态留本地

## 验收要点

- When 评审自动化处理一张 agent PR，Then 阻断项（边界/描述/hermetic/
  判据对照/人类信号）逐条执行且结果逐项落 journal（pr_review 事件），
  任一阻断项失败即停后续步骤；体量超限只记录不阻断。
- When hermetic 重跑，Then 必须是全新 clone + PR head 检出，
  通过与否以 test_runner 退出码与 JSON 为准，不以 PR 描述自报为准。
- When 阻断项全过且 mergeable，Then 默认合并（subject 带 auto-review
  审计前缀）；任一失败或模糊，Then 只升级不拒绝，升级推送单条合并。
- When 影子模式（前两轮），Then 全协议执行+落账+推送建议，但绝不 merge。
- 来源与证据链：本协议每条判据的形态先例见 decisions.md 2026-11-02
  各条目（首飞 PR#6 三拦三修、PR#8 冲突恢复环、PR#16 新策略首例
  hermetic 418/418=判据有效性的实证底）。

## 边界（不做）

- 不判断"需求值不值得做"（人在 issue 里已经裁过）——只判"实现验证完备
  且与清单判据相符"。
- 不替代分支保护（私有仓不可用）：本协议是应用层闸门，不是 GitHub 层
  的强制状态检查。
- 不自动关闭/拒绝 PR；不处理冲突状态（mergeable=false 的 PR 直接升级）。
- 评审自动化不修改 super-agent 服务与其 prompts（分权：它只读 PR 面）。

## 事件化架构（批174，v2.7.4）

机械层与判断层分离，触发源可替换：

```
PR 事件 ──> 触发源（当前=每 3 分钟 systemd timer 兜底扫描 pr_gate --sweep；
            未来=GitHub webhook 经 VPS 中继，pr_gate 入口不变）
      ──> pr_gate.py 机械全判据（零 LLM：①③④⑤机械化⑥）
            ├─ 全过 + auto-merge 档 ──> 合并+关单+journal(pr_review mode:machine)+WeCom 推送
            └─ 红/含糊 ──> 升级评论+journal+推送（人裁；LLM 判断层量大再议）
```

**⑤判据机械化口径**（保守，"该升不升"=假阴性通道）：清单验收行含已验
标记（门禁盖过 ✅/已验）=过；含 N/N 且与 hermetic 结果一致=过、不一致=
矛盾升级；含"全绿/全过"且测试全过=过；**其余一律含糊升级不猜**。

**仓级分档 `pr_review.mode`（舰队化）**：`auto-merge`（缺省，阻断项全过
即合并）/ `human-merge`（机械全过也只评论建议，人执行合并）/
`review-only`（只落账不评论）。配置随仓分发（.regress/config.json），
评审器从 hermetic clone 读权威值。

## 修订说明

- 2026-11-02 批172 建立：六步判据+两态决策+影子模式纪律+三步接入指南，
  随沙箱 PR#6/7 狗粮校准。

- 2026-11-02 批173：合并策略升级（人类口谕"不冲突默认合并"）——体量②降级
  记录性，决策改阻断项表述；阻断=边界/描述/hermetic/判据对照/人类信号/冲突。

- 2026-11-02 批174：事件化架构（机械层 pr_gate 产品化+3 分钟 timer 兜底
  +⑤判据机械化+仓级分档）；webhook（秒级）列 Phase 2（需 VPS 入站中继，
  现 VPS 仅出网代理）。

- 2026-12-01 批252（v2.8.49）：按仓可选判据⑦⑧——`require_rehearsal`
  （rehearsal.evidence 在场 + kind:machine 不变量探针在 hermetic 克隆实跑
  全过，总预算 60s）与 `require_independent_review`（independent_review.by/
  report 两件齐）；触发=tier M/L ∧ PR 含非文档文件；缺省关，未开仓六判据
  行为逐字节不变。配套：派发口对 review-54 自动附探针审法
  （`agent_dispatch.inject_review_probes`，缺省真）。
  同日独立评审返修（W1–W8）：verify 空/缺不计入探针（空命令 exit 0 假过
  根治）；探针输出乱码不再让评审器自崩（errors="replace"，test_cmd 同病
  本批不修）；探针新会话起步+进程组灭树+SIGTERM 清临时目录（探针须能自己
  结束，服务自己收尾）；模板两块改 {{...}} 占位且判据拒收占位值（照模板
  建单即空过根治）；⑦⑧逐清单判定（多清单借证空过根治）；开关只认布尔真；
  tier 显式非法值（A/P/ML/列表/数字）不触发；升级评论附⑦⑧「怎么补」教学行。
