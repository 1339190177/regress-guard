# 工作流

> 自动触发为主，人类只在决策点。命令无需手动召唤——说需求即可（v1.12 起计划
> 待人类批准，v1.17 起收尾有流水线）。

## Full 模式（团队/大需求）

```
说需求（自然语言，无需敲命令）
      ↓ UserPromptSubmit 钩子提示 AI 走 plan 流程（含 /regress-init 自动兜底）
/regress-plan 逻辑       → 清单（F1/F2 + 脆弱点拓扑 + 边界 + 实施顺序 + 验收标准/设计取舍/用户所见草图；产品需求读产品上下文卡；修 bug 类先过假设账本），status: planning
      ↓ （顾问预审=方向四问（方向/脆弱点/边界/产品适定——产品适定必带搜索）+判据三问（判据三件齐/When 可观察/验命令可复跑）；有方向性异议必等人）
📋 计划卡片 → 人类 30 秒：批准 / 修改 / 取消      ← 人类决策点 ①
      ↓ plan_approve.py：status→in-progress + approved.at 落产物
      ↓ （预授权任务无异议可 --provisional 临行，进否决窗）
[AI 开发]                ← 边界守卫事前拦截越界编辑；受阻则四问落产物
      ↓                    （人类决策点 ②：给 need 所需的输入/权限）
/regress-finish          → track 回写 F3 → verify 全证据（rescue 自救/感官问人收布尔）→ 代谢沉淀 → 产物干净检查（产品否决已埋 design_rejected 化石）
      ↓                    （人类决策点 ③：感官终验 human_check）
git commit               ← 门禁自跑测试 + locked 复验，通过自动写 done
```

**长任务进度心跳（v1.33 企业级）**：授权自决策任务预计 >30 分钟时，每个阶段边界
（F 项完成/测试转绿/进入下一段）推一条 `progress`——离场人类看到的是"⏳ 进度：
F1 完成，进入 F2"，而不是两小时黑箱后一声终响：

```bash
python3 "<插件路径>/hooks/scripts/lib/notify.py" . progress --title "⏳ 进度 <id>：<阶段一句话>" --body "<下一步是什么>"
```

**企业级推送覆盖（v1.33）**：决策类=plan_approval/blocked/sensory/finish_open/🦴固化候选；
进程类=done（收尾）/progress（心跳）/💬每轮回复；元层=链外看门狗
（systemd timer 每小时体检治理链，死亡时独立报警腿：deploy/watchdog.sh）；
通道故障=全通道失败时本机声音兜底 + 发送台账（~/.zcode/wecom-send.log）可审计。

## 智能体通道定界（v1.28.1，实测）

ZCode 智能体（Agent 工具）的子代理**不受 PreToolUse 治理**（边界/先读后改/执行阀
均不覆盖——2026-09-03 对照实验实锤；业界同构：Claude Code #34692 早期同样形态，
后以"钩子在子代理内触发+载荷带 agent 身份"收口——我们的钩子是 config 级，
宿主跟进后覆盖自动延伸）。纪律：**子代理只做只读分析，写操作归主智能体**。

## 旁路矩阵（v1.29：状态改变通道 × 治理覆盖）

| 通道 | 覆盖 | 依据 |
|---|---|---|
| 主智能体 Edit/Write/ApplyPatch | ✅ 拦截（活体实证） | planning 阻断活体首证 |
| 主智能体 Bash 写目标（rm/mv/cp/tee/truncate/touch/sed -i/dd of= 及 >、>> 重定向） | ✅ v1.29 收口（高置信形态；2> 与 /dev/null 豁免防误拦） | 病例：rm 删边界内文件零拦截；37 项单测 |
| 主智能体 Bash 不可逆命令 | ✅ 执行阀（活体实证） | dd 字样拦截首证 |
| 子代理工具调用 | ⚠️ 定界（宿主领土，见上） | 对照实验实锤 |
| MCP 工具写文件 / 浏览器改外部状态 | ⚠️ 未测定界 | 待病例 |
| 无活跃清单时的编辑 | 没配禁改区：✅ fail-open（设计语义）；配了禁改区：已跟踪文件与新文件仍拦、被忽略的本地产物放行 | 提交门禁对无清单的提交照常放行，这道是唯一挡着无单可改的（批251 把话说对，见「单之外的时刻」） |

## git worktree：独立任务舱（v1.27，实测于临时仓）

`git worktree add` 出的每个工作目录是一套独立治理（2026-09-03 四项实测）：
无 `.regress` 的 worktree 守卫放行（fail-open）；自建 `.regress` 后哨兵/边界/
清单自成一体。v1.93 起边界守卫沿祖先链取并集（见下节）：worktree 建在主仓
目录之内（如 `work/<name>`）时主仓清单同样生效；建在仓外时主仓清单互不可见
——两种布局下 base_head 漂移都不会被其他舱的提交污染。
产物层随分支走，**merge 即知识回流**；注意三点：

- worktree 清理前先确认 `.regress` 变更已随分支提交（finish 步骤 5 会检查——
  未合并就 remove = 学费蒸发）
- journal 同位置追加在两个舱都写过时 merge 必冲突：两边都保留即可
- 边界交叉（两个舱都含同一文件）留给 git merge——冲突检测是 git 的领土

### 多层 .regress 根：祖先链并集（v1.93，批233 补测试落地）

一个仓里可以有多个 `.regress`：主仓根一份、子包目录一份（monorepo 的
子包常自带治理层），worktree 里还各有一份。会话锚在哪一层，最近的那个根就是
它的项目目录——在那之前，边界守卫只看得见这一层的清单与禁改区，锚在子包或
worktree 的会话对父层清单整体失明（通途双层布局实证：worktree 作业只能靠
bypass 窗口续命，单会话 6 窗）。

现在的规则：

- **收集**：从项目目录向上，凡含 `.regress` 的目录都是根（最近者优先）；
  非祖先的同级 `.regress` 不并入。
- **并集**：各根的活跃清单、`boundary.forbidden`、`boundary.include` 取并集；
  `bypass_until` 任一层生效即赦免（主路径与崩溃兜底路径同律）。子代理派发口
  列出的边界同口径。
- **路径匹配按「各根相对路径同形」**：同一个文件对每个根各算一次相对路径，
  任一命中即算在边界内。父层清单写 `src/**` 也能命中子层的 `src/`——这与
  精确集的后缀匹配是同一取舍（宁宽勿锁死），不是笔误；需要精确到层时在父层
  清单里写带子包前缀的路径。
- **残余**：提交门禁的越界文件检查仍只认最近一层 `.regress`——守卫按并集
  拦、门禁按单层放。

出处：并集语义由并行会话于 2026-11-22 写入并在真机运行两天半，批233 补上
测试后落地（对照实验：同一组用例在已提交版本上 8 红 1 绿）。

## 多会话同仓（v1.34 会话作用域）

worktree 是**物理隔离**；不开 worktree、多会话直接并行同一仓库时
（2026-09-07 五标本：门禁被他人清单挡/git add -A 扫走他人暂存/清单号
竞争/版本碰撞/活体编辑竞态），治理按**会话归属**切分：

- **身份**：钩子进程带会话 env（Bash 工具进程不带）。UserPromptSubmit
  每轮把它写进会话中继（last-writer-wins，原子写）；plan_approve 批准/
  临行/受阻时给清单盖 `session:` 戳——中继优先，env 兜底
- **门禁**：mine=无戳或戳==本会话；env 缺失时全部视为 mine（老行为）。
  他人清单只在本提交 staged 撞其清单文件时拦（跨会话冲突=集成态检查），
  否则放行+警示——他人清单不再挡你的提交
- **边界**：编辑撞他会话活跃清单边界 → 拦+对焦提示（冲突只在集成点
  现形，编辑时对焦比提交后回滚便宜）；无戳清单保持共享语义
- **哨兵视图**：`python3 hooks/scripts/lib/sentinel.py`——活跃清单 ×
  会话归属 × 悬停时长 × 多会话文件重叠，提交前扫一眼
- **已知边界**：中继错归属一拍时，错向是"自己的清单被当他人的"
  （拦截可见可修），不是静默放行；清单号竞争/他人 git add -A 扫暂存
  仍靠 git 自身与事后审计（F3 检查以我的清单为基准，他人文件天然不在
  我清单内→拦，方向正确）

### 任务租约（v1.109 批161：死会话占边界的到期出口）

多会话守卫的死穴：会话死了，它的清单还在占边界（人工重盖戳是唯一出口）。
v1.109 起批准/临行/受阻转写时自动盖 `lease: {holder, expires_at, input_hash}`
（域逻辑单一来源 lib/lease.py；holder 与 session 戳同源）：

- **过期 = 收回跨会话保护**：门禁 mine/others 分桶归 mine + 边界守卫 foreign
  拦截失效 + 哨兵标 ⏳ 可收回——**不改 status 不处置清单**（清单不过期公理）
- **input_hash = 输入钉**：边界文件内容快照；哨兵重算不符标 📥 输入已漂移
  ——接管者先对账再动手（非盲接管）
- **格式坏 = 过期**（bypass 先例）；**无 lease 块 = 旧语义逐位不变**
- TTL 缺省 72h，config `lease.ttl_hours` 覆写；**重盖戳 = 接管/续租**
  （接管者重跑转写即成新 holder）；心跳自动续租=观察位未实现

### 单之外的时刻（v2.8.48 批251：边界只管产品代码）

任务边界管的是产品代码。真仓 T 的 44 个 bypass 窗逐条按根因重分，约 17 个落在
「没有任何清单覆盖的时刻」。三处补了机器位，判决的放宽只有一处：

- **被 git 忽略的本地产物不进任务边界**。PR 合并后、清扫作业树前把走查截图挪进被
  忽略的取证目录，此前每次开 3–15 分钟窗（5–7 次）。现在 `git check-ignore` 认的
  被忽略路径直接放行，并留一行 `boundary_exempt`。只挂在「没有清单认领这个路径」的
  两个分支上（无单时刻、越界兜底）——被他会话清单声明的文件，跨会话/待批准/受阻的
  保护一律不变。`.git`、`node_modules`、第三方目录（vendor 等）、`.env*` 与 `*.env`
  不算本地产物（真仓 T 里 `config/live-media.local.env` 是真实直播参数，虽然也被
  忽略）；已跟踪文件即使命中忽略规则也不算（git 的定义）；经符号链接指过去的按真实
  路径判。禁改区先于豁免；git 不在、超时、不是 git 仓都按不豁免处理，判决同批251 之前；
  config `boundary.local_artifacts: false` 可整体关闭。
- **无单时刻把话说对**（判决不变）。配了禁改区的项目在没有活跃清单时，已跟踪文件与
  新文件继续拦——v1.29.0 起就是这样，只是文案列着一个空的清单名单，三条路没有一条
  对得上（真仓 T 的人类明令删杂物被拦后开窗）。为什么不按 docstring 放行：顾问预审
  判「全放行是实质放宽」，对照本地代码核实成立——提交门禁对无活跃清单的提交照常放行，
  这道兜底是唯一挡着无单可改的。消息现在写明三条出路：立单、`--reopen`、杂物目录进
  `boundary.include`。
- **done 之后返修有动词**：`plan_approve.py <清单> --reopen --reason "…"`（done→
  in-progress；清掉上一次收尾的验证戳，session 与租约重盖给重开的会话，原会话从此
  视同他会话）。此前只能手翻 status。
- **拦截入地层**：守卫每个拦截分支埋 `boundary_blocked{cls, tkind, target, tool, active}`，
  每次豁免放行埋 `boundary_exempt{rule, target, …}`。此前守卫只打印，传感器看得见走窗
  （结果）看不见拦截（原因）。入地层是 best-effort，写不成不改变判决；`REGRESS_JOURNAL=off`
  可关。`history.py .regress aifriendly` 的 S3 多一行边界拦截读数，`escalate` 把拦够
  三次的类别列成候选；v2.8.48 之前的历史没有这些行，读数照实说。

没做的两件（证据各 1 窗，先由入地层计量）：未跟踪杂物的删除（写目标解析器只给路径
不给动词，`.git`、`.env` 按定义都是「已存在的未跟踪文件」）、系统临时目录（与「项目外
路径一律拦」的既有语义冲突）。两者在项目侧现在就能用 `boundary.include` 解决。

并行子代理开发的移交界面见 [subagent-playbook.md](subagent-playbook.md)

## 原生计划模式桥（v1.39：批准点对齐）

ZCode 原生计划模式的批准由 plan_bridge 钩子自动转录成治理清单——两条批准
通道，产物层只有一份：

```
ExitPlanMode(计划原文) ──批准──→ PostToolUse → 转录+盖章原子完成
                       ──拒绝──→ PostToolUseFailure → 零残留 + design_rejected 化石
```

- **幂等键** = session + plan_hash：重复事件 no-op；计划修订整档重写（落 plan_refined）
- **双轨合一**：同 session 已有 /regress-plan 的 planning 清单 → 直接盖章它
- **顾问预审豁免有据**：原生批准时人刚逐字读完计划=意图裁决（顾问否决权
  为保护不在场者，人在环即最高裁决）
- 边界从计划文本尽力提取（cap 12），提取不到留空——F3/track 扩界留痕兜底
- 双重防御：成功事件内含拒绝语义（tool_response 特征）也按拒绝处理（拒绝
  载荷语义未证，failure 事件与 response 特征双保险）
- 注册漂移：脚本在而 config.json 未注册时 self_heal 警示（不自动改用户配置），
  修复出口=重跑 install.sh；钩子未生效时 AI 按契约条款 1 补转录（幂等无害）
- **回执（v1.52 试验位 → v1.79 转正默认开）**：转录成功向对话注入一行
  additionalContext（agent 和人都看得见桥在工作）——PostToolUse 契约已经
  ZCode 3.14.0 开源源码证实（hookEventName 严格匹配/唯一 stdout JSON）；
  `RG_PLAN_BRIDGE_RECEIPT=off/0/false` 逃生

## 推送闭环（v1.34：广播 → 可度量可校准）

决策型推送（plan_approval/blocked/sensory/finish_open）送出即落
`~/.zcode/regress-pending.jsonl` 待决台账（正文带〔待决#N〕）；人类回
「有用/误报/忽略」，agent 记 `pending.py resolve <N> <outcome>`——
误报率是推送策略的校准指标（防 alert fatigue：噪音推送腐蚀信任，
与「该推没推」是对称的病）。观察仪表盘：

```bash
python3 hooks/scripts/lib/notify.py stats   # 送达率 + event 分布 + 待决/误报率
```

发送台账（~/.zcode/wecom-send.log）v1.34 起带 event= 维度；轮末提醒 v1.38
起是独立 `chat` 事件（曾冒充 done——台账 done×375 几乎全是轮末提醒，真 done
仅 3 次）。blocked 推送按「项目+清单 ref+拦截原因指纹」合并（v1.38）：同键
未决 30 分钟窗口内折叠不重发、不重记账，只追加旁路行进 stats（治了多少轰炸
要看得见）——病例：另一项目同清单 6 分钟 6 连推，主动制造 alert fatigue。

**幂等律（v1.108 批160，PHILOSOPHY §17）**：推送/写盘/埋化石三类副作用必带
幂等键，崩溃恢复先按幂等键对账后重发。v1.108 三处病灶实修：固化候选推送按
候选集合指纹（sig 排序哈希）走显式合并键（rules_ledger health 每跑必新增
待决的重复推送闭——notify 合并分支从仅 blocked 扩为「blocked+显式
coalesce_key」）；plan_bridge 幂等重入守卫性补写 plan_approved 化石（清单写
成功而 journal 写崩的窗口，重入自愈）；_save_fpr / test_cache.record /
rules_ledger._save 三处原子性/锁硬化（tmp+os.replace / file_lock，v1.95.1
锁缺席降级语义不变）。

## Fast 模式（个人/小改动）

```
[先改好代码]
      ↓
/regress-quick <需求>    → 基于 diff 生成清单（全 actual）
      ↓
git commit               ← 门禁跑测试，通过放行
```

## 测试结果缓存（v1.85：同树重试不重跑全量）

门禁跑全量前先查 `.regress/test-cache.jsonl`：键=测试目录所在 git 仓的
组合哈希（HEAD+status porcelain+diff 补丁+未跟踪内容，`.regress/` 排除）。
TTL 4h 内同键有通过记录 → 跳过全量（stderr ♻️ 复用 + `commit_passed` 事件
带 `cached:true`/`cache_key`）；真跑通过才落账（只缓存通过，上限 50 条）。

立场（顾问裁）：**优化位，非安全边界**——命中大声可审计；伪造缓存者本有
更廉价的 `/regress-bypass`。关闭：环境变量 `RG_TEST_CACHE=off` 或
`.regress/config.json` 的 `test_cache.enabled: false`（ttl_minutes/max_entries
同节可调）。验收环（EARS 勾验）不受缓存影响——它读清单，不读树。

## 特征测试（v1.45：改无测试老代码前先钉住现状）

`/regress-characterize <文件>` 五步：枚举公开入口（私有/外部服务依赖标"不可钉"）
→ **探针真跑**三类输入（典型/空值/边界）落 JSON → 生成断言**真值**的 golden
master pytest（浮点 approx/异常只记类型）→ 跑绿=行为已钉 → 回写 F3+脆弱点
`kind: machine`。证据律沿用：断言探针捕获的真值，不猜 AI 以为的值——
不 mock 外部服务（mock 出的行为不是现状，钉了也是假钉）。

## Bypass 模式（紧急 hotfix）

```
/regress-bypass 10       → 10 分钟赦免窗口（边界/门禁统一放行，赦后记债）
      ↓
git commit               ← 放行（审计日志 + 技术债记账，测试通过的提交才还债）
      ↓
（到期自动恢复严格模式；逾期未还会被哨兵点名）
```

## 信任链

hook 在 commit 时**自己跑测试**（自动探测 jest/pytest/maven/go test）：
- **测试通过** → 写入 `test_verified_by: hook` + `status: done` → 放行
- **测试失败** → 阻断，列出失败用例
- **无测试运行器** → 回退到检查清单 status（降级信任）
- **locked 脆弱点** → 门禁复验 verify 命令（证据律：locked = 此刻能过）；
  sensory 类验 human_check 化石存在性，不复跑感官

## 状态机（v1.20）

```
planning ──批准/临行──→ in-progress ──→ verifying ──门禁测试过──→ done
   │                      │    ↑
   │取消                  受阻 └─解阻
   ↓                      ↓
 cancelled ←──────────────（临行任务否决窗内可取消；正式批准的任务走受阻/完成）
```

`done` 由门禁写入（测试通过时），不由 AI 手动标记。blocked 期间边界守卫拦编辑。

## 责任矩阵（谁做什么）

| 角色 | 职责 | 触发频率 |
|---|---|---|
| **人类（ZCode 外）** | 物理动作（权限/凭据/真机）、感官感知（听/看）、意图理解（批卡前的 30 秒） | 按需 |
| **人类（ZCode 内，必做）** | ①说需求 ②批准/修改/取消卡片 ③答 flagged 疑问 ④转达受阻输入 ⑤感官终验一个词 | 每任务 4-5 句 |
| **人类（ZCode 内，罕见）** | `/regress-install`（新机一次）、`/regress-bypass`（紧急）、否决临行（"停"） | 一次性/紧急 |
| **AI（可被对话引导）** | 需求解析/脆弱点拓扑/清单与卡片/写码修测/越界找路/知识型先问顾问/finish 收尾/提交 | 全程 |
| **hook（铁律层）** | 边界拦截/执行阀/门禁自跑测试/证据律复验/哨兵/地层采集/自愈升级/老项目迁移 | 全程无感 |

人类**不需要**做的：说"提交"（AI 自提）、init/plan/track/verify/finish/resume（自动或哨兵指路后 AI 自跑）。

三原则：物理世界的动作只能人做；意图的裁决只能人做；其余默认自动且人可随时介入。

## 自迭代协议（v1.43：两次实战后固化——批2/10 自迭代 run）

自迭代≠自批准（同模型审自己=相关错误整队穿透）；它的形态是**临行机制的成批运用**：

- **.regress 写入防丢纪律（批154，四次实证）**：写清单/journal 族文件优先走
  Edit 工具或 `cat >>`（append 通道零丢失记录）；用 python 读改写时**必须
  写后独立读回验证**（`grep -c 关键字`）——python heredoc 曾四次打印成功
  而盘上未持久化（并发竞态嫌疑面=会话事件钩子对清单族的读改写窗口，
  纯机制已排除；tests/test_write_integrity.py 钉住环境级再现）。
- **授权句式**：`自迭代，N 批`（有界预授权）或 `自迭代，按照你的思想来`（默认 1 批+
  检点回报——首跑校准用）。可加目标与停止条件。
- **否决窗**：整个 run 一个大否决窗——人类随时说"停"；任一批被顾问拦或受阻即停。
- **批内全治理环不豁免**：清单→顾问预审（队列级 consult 一次覆盖+批级引用化石，
  新决策点才追加咨询）→临行→实现→门禁→发布→done 推送→落账（**每条裁决附
  解释边界一行：「本裁决不许被引用来证明 X」——防裁决被越界引用**，v1.88.3/102
  better-harness 借抄；纪律位，实践两批稳后议升必填）。
- **批前自驳自查两问**（v1.88.3/102——diff 可见后、提交前跑；预审期只能填猜测
  故不进 5a）：①计划里哪些约束是模型可读软约束，各自的硬通道（exit 2/机器位）
  在哪？没有硬通道的记观察位；②哪个假设被证伪整个计划作废？有没有更早发现
  的量测位？跳过两次即升 gate 硬通道（升格触发器与批 100 同款）。
- **检点节奏**：首跑 1 批即检点；多批 run 在中点做方向检点（复利目标漂移——顾问
  每次只看一份计划，没人查"N 批加起来还在服务原目标吗"——是人检点的唯一职责）。
- **任务来源**：业界对比优先级清单 / decisions 排队项 / 观察项，AI 自选自报。
- **停止条件**：N 批完成 / 顾问拦 / 受阻 / 队列价值耗尽（宁缺毋滥——恒零键删除
  原则同样适用于批）。
- 每批一条 done 推送（离场人类的进度信号）；run 结束出综合检点报告。
- **run 制已验证三形态**（1 批校准制 / 10 批有界制 / 3 批密集制 / 10 批混合制
  含研究批）：研究批（结论落 decisions + 后续批号）是合法产物形态——宁缺毋滥
  的意思不是硬凑代码，是"没代码结论也是交付"。run3（v1.56→1.64）另证两条
  操作纪律：FP verify 须选 15s 内的快子集（全量门禁套件超 5.6 窗口）；被门禁
  拦的是整条工具调用——同命令行里的 git add 不会执行，提交前必须 git status
  核验暂存完整性。

### 自迭代轮收尾检查

自迭代 run 每批收尾（含研究批）过一遍三行：

1. **卡片对齐**：product-arch.md 的模块卡片与本次结构性变更对齐了吗
   （新增/删除/改名/契约变化，验证路径仍走得住）？
2. **焦点重写**：frontier-focus.md 的焦点还指向真前沿吗（被本批改变的
   要重写）？
3. **记忆索引**：MEMORY.md 相关条目刷新了吗（新决策/新踩坑入条）？

动机（2026-09-21 标本）：自迭代模式绕过 finish 代谢位 + 双仓拓扑规则 B
对嵌套仓提交失明 → 卡片停更 v1.83 被对齐审计逮住——自迭代的收尾纪律
不能只靠"批内全治理环"自觉，run 级另设此明文检查位。

## 无感层（自动，零操作）

（v1.81）分发双轨：marketplace 就绪（marketplace.json+hooks 全插件根相对）——
用户可经个人市场源一键安装（插件开关/升级走宿主原生）；开发轨 install.sh 不变。
两轨只取其一（同装双钩子）。

（v1.80）UserPromptSubmit 治理上下文前置：每轮对话注入活跃清单边界行+规律账本
TOP-1 召回行（`RG_PROMPT_CONTEXT=off` 逃生）——防线从"拦截时才教育"前移到"开工前就看见"。

（v1.78）Stop 级版本漂移警示：每轮收尾顺带比对已装副本与源仓版本，新漂移对
首次出现 stderr+chat 各一（消除前不重复）——SessionStart 只跑一次的时代盲区补上。

- 会话启动：自愈/自动升级/老项目迁移/活跃清单哨兵（指路 /regress-resume）
- 编辑时：先读后改 + 文件指纹 + 边界拦截（AI 是第一现场，人看到的只是行为变好）
- 失败/风险/纠正：自动入考古地层，跨会话可考古
- 断点续作：`/regress-resume` 一句话重建现场
- 机器级经验：finish 代谢缝自动落机器事实卡（v1.31，见下节）

## 哨兵巡检一条命令（v1.98：探针机器位）

```bash
python3 scripts/health_probe.py <工作区根>
```

巡检二 8+2 条探针一条跑完，逐条 ✓/❌（退出码+stderr 尾行），任一崩/超时/
零输出→整体非零。只治「崩与漏的可见性」；数字语义解读仍归哨兵（退出码≠
业务异常）。两活体根治：run26 漏跑 v2.12 探针（软惯例）、features 崩两日
无面叫红（崩失察）。

## 批评臂（v1.97：裁决矩阵 A 位——独立批评家 pass）

一致性偏见的结构解：批作者与批验证者同模型同时点，恰在最需拒绝时放行——批评臂
引入**跨模型独立批评家**（本地 DeepSeek 直连；不可达降级 fresh subagent，降级
打标分段统计不等同视之）。

```bash
python3 scripts/critic_pass.py --assemble <manifest.md> [--report <批报告>]
python3 scripts/critic_pass.py --run <ferry> [--canary]   # canary=埋已知缺陷种子测发现率
python3 scripts/critic_pass.py --rebuttal '{"p1_0": "逐条回应"}'
```

- 摆渡包=工件（清单全文+HEAD diff+提交主题+报告原文），禁引作者自评叙事
- 输出 P1 缺陷断言（附代码行证据）/P2 疑点/P3 提问；**advisory 零拦截**——
  升格=两轮试点人裁（发现率 vs 0158a98b 人审基线+假阳性重提率，journal
  critic_findings/critic_rebuttal 事件采集，mode 字段分段 normal/degraded）
- 与深查节互补：自问（反问三）vs 他者问——不互代
- **canary 自指极限（v1.97.2 文告）**：自修批的 HEAD diff 本身展示种子的增删行
  ——去标签在自修批结构性失效（run2 方法论发现）。canary 发现率测量**只对
  非自修批有效**；历史批审计用 --rev-range 组装后跑 canary 即可
- **历史批审计**：--rev-range A..B 组装任意历史批 ferry（diff 取指定区间）

## 清洁环境矩阵（v1.96.1：本地自造"外部环境"）

外部评审"干净环境红 48"类指控，本地即可自造环境提前逮住：

```bash
bash scripts/clean_env_check.sh        # venv 从零装 requirements-dev 跑全套件
```

- 何时跑：发布前/哨兵节奏（成本 ~4 分钟），不进每次门禁
- 首跑战果（2026-09-24）：**逮住 fallback 解析器与 PyYAML 的三处行为分歧**
  （行内注释/键行尾注释/嵌套映射压平）——零依赖运行路径上的真 bug，宿主
  装 yaml 时全绿所以从未暴露；外加 install.sh 宣称"11 个命令"实况 16 的
  漂移（宣称 lint 首跑逮住）
- 宣称一致性 lint（tests/test_claims_lint.py）随套件常驻：数字宣称
  （N 个 skill/命令）与实况对账、悬空目录引用、requirements 完整性
- 诚实边界：单机单 Python 版本=单点非矩阵；locale/内核差异不在覆盖面；
  pypi 不可达时脚本红属环境问题非产品问题（输出有区分提示）

## 跳过语义（v1.95：跳过不算通过——外部评审实证洞）

"1 passed, 1 skipped" 不是全过：skipped 的用例既没证明也没证伪。

- **分母含 skipped**（pytest 对齐 jest 既有语义）：套件计数 N/N 的分母=全部执行的
  用例——行尾计数宣称会自然对不上（"；1/1" vs 实测 1/2，既有反谎报闸拦）
- **M/L done 盖章拦截**：skipped>0 时盖章被拦（done_with_skips）。放行三路：
  修掉 skip / config `test_runner.allow_skips: true`（xfail 型项目显式承认，
  开着即负债）/ S 档·quick 豁免（与验收入环同构）
- **边界**：xfailed/xpassed/deselected **不进分母**——xfailed=代码里已承认的已知
  问题，deselected=显式筛除，语义与"没跑"不同；skip 密集仓一开即红是特性不是
  bug（逼出显式裁决），滥用 allow_skips 放水的面进观察位
- jest/vitest：skipped/todo/pending/disabled 计入 skipped 字段（分母本就含）

## 纠正闭环（v1.94：correction-as-incident，0158a98b 标本推动）

用户纠正此前"只埋不挖"（化石入地层后无人消费——标本会话顾问零调用）。本层
把它补成 PagerDuty 式完整生命周期：

| PD 态 | 我们的形态 | 载体 |
|---|---|---|
| Triggered | 纠正语式自动埋 user_correction 化石 | prompt_intercept（已有） |
| Acknowledged | 一行批量确认（带 upto 游标=只清已展示的） | `journal.py . ack-corrections '{"how":"…","upto":"…"}'` |
| Resolved | 【错误方向+修正+理由】append decisions.md | Stop 提醒第二段 |
| Escalation | pending>0 时 Stop 提醒（高水位窗，非 10 分钟墙钟）+ 提交侧 record-only 留痕 | reflection_check 节 9 / 门禁 2.9 |

- `how` 语义：advisor=已对质顾问 / self=自行判断（须标注未获第二意见）/
  not_correction=判定非纠正（FP 出口——叙事性"不对"实测会误埋）
- 硬约束语式（一定/必须/不许…+方向词）另埋 `user_constraint` 化石 → Stop
  侧提醒红线落盘（授权/门槛类约束不能只活在对话里）。v2.8.34（批237）起两条
  写入纪律：**同会话同文本只记一次**（定时任务每轮提交同一份 prompt，此前每轮
  一条——全机 1765 条里 678 条是三条模板的重复；只去重、不改写已落的条目，
  会话号取不到时不做去重）；约束与纠正的**摘录里 IPv4 换成占位**（这些 prompt
  常带生产机地址，而地层随仓库走；失败签名、命令头一类化石不动）
- digest 纳入纠正聚类：同主题纠正跨会话 ≥2 次 = 规律候选（/regress-learn 消费）
- 重任务检测（发布/开源/公网类）+ 无活跃清单 → 一行 M 档建议（f77a+0158a98b
  两标本=钩子在场清单缺席，M/L 纪律全空转）
- phase-1 全不拦截；升格为门禁拦截=两轮野外数据后人裁（disposition 率/pending
  FP 率观察位）。逃生：`RG_CORRECTION_LOOP=off` 或 config correction_loop.enabled=false

## 产品+架构层（v1.35：治"跑通即终点"）

对话式开发的产品功能深度/广度瑕疵有四个结构性根因：计划从单一视角推导
（无角色枚举/无伴侣功能/无竞品对照）、首版即终版（无 DoD 状态完备性）、
AI 看不见渲染结果（代码审查发现不了空态尴尬）、架构盲区（无连接点地图、
选型理由随对话蒸发）。四个机制对四因：

| 机制 | 挂点 | 机器强制 |
|------|------|---------|
| 广度矩阵（角色×任务+伴侣10项+竞品，每行配验证路径） | plan 4.9 → 清单「广度矩阵」节 | 卡片行 + 伴侣留空=没想过 |
| DoD 状态完备性（空/错/载真渲染看过） | plan 脆弱点 kind=product → verify | **open 挡提交**（搭脆弱点既有强制） |
| DoD 自检+弹性打磨 | finish 步骤 2.5 | 缺口三选一（修/挂牌/进卡片），不许蒸发 |
| 模块卡片（完成度/能力/依赖/契约/缺口/验证路径） | init 生成 → finish 回写 | 验证路径走不通的卡=过期卡 |
| ADR（context/options/decision/红线） | plan 4.10 → `.regress/adr/` | 红线=grep 类 verify 进 arch 脆弱点 |

知识层配套（装机 Skill，流程层仍以上表为准）：brainstorming/writing-plans/
TDD/systematic-debugging/verification-before-completion/executing-plans
（superpowers 六件）、frontend-design（Anthropic）、office-hours（YC）、
ui-ux-pro-max。

## 全貌+对齐层（v1.40：理解是强制产物，对标 spec-first）

行业对标（Kiro/spec-kit）：spec-first 的本质是理解本身成为强制产物。我们的
等价实现是机器位，不是仪式位（病例：028 新增桥脚本而模块卡片 8 天未回写、
两批跳过 finish 卡片步骤，无机器拦——纪律对狗food实践者本人都会漏）：

| 机制 | 挂点 | 机器强制 |
|------|------|---------|
| scan 三行（入口/测试/动的哪张卡） | plan 步骤 4 清单 frontmatter | **M/L 缺任一行门禁拦**（规则A，空值/占位不算） |
| understood_intent 三件（复述/边界/判据） | 同上 | M/L 缺件拦——复述=行业对齐标配 restatement |
| 卡片新鲜度 scan_check（fresh/stale/absent） | plan 步骤 2a | stale 强制重扫受影响卡；absent M/L 先建卡 |
| 结构变更同步卡片（ADR 事件，tests/docs/md 豁免） | 提交门禁 | **全档含 S/quick**：staged 有结构性增删/改名而卡片未随同 → 拦（规则B）；纯脚手架 scan.card_sync: false 显式豁免；无卡片项目警示不拦 |
| EARS-lite 验收行（When…则…验：命令） | 模板验收标准节 | M/L 用；验命令复用脆弱点 verify 惯例 |
| rollback 能力断言（v1.41） | 清单 frontmatter 一行 | **全档必填**；触及迁移/schema/破坏性 SQL（触发表）时"git revert"默认失效须真答案 |
| self_review 触发表键（v1.41） | finish 步骤 1.5 → 清单 | 键按触发激活（计划外=actual_changes 非空；调试残留=diff 命中模式且非 tests/）；不适用=键不出现，「无」=查过没有——堵空转根源 |

分工逻辑：**S 档豁免的是全貌仪式（规则A），不豁免结构纪律（规则B/rollback）**——
新增/删除/改名文件本就不是"轻量内部改动"。对齐层的歧义检测/假设账本/广度
矩阵不动（已是强项）；本层补的是它们的原材料新鲜度——看不全就对不准。
收官原则（v1.41，顾问）：字段不可验又无后果必空转——**硬化接引信（rollback
默认在逃逸面失效），不接解释（self_review 不触发不填）**；校准看机器代理
（revert 实际率/计划外对上 F3 率），不看填无比例；恒零键删除不措辞。

## 宣称纪律层（v1.88.1：宣称的强度被证据的强度封顶——better-harness 深研借抄）

治"叙事先行"：报告里的效果动词不许跑到证据前面。速览（唯一属主：
[claim-discipline.md](claim-discipline.md)）：

1. **计数≠行为**：遥测计数只 bound 范围不证明效果；引用计数做有效性宣称必须
   降格为线索并点名待补证据。
2. **负面宣称清单**：每份批报告/巡检报告末尾必含「本证据不支持的宣称」一节，
   **至少一条**（空节=纸面化，连续两批空节升机械位——预审裁决）。
3. **宣称-证据对齐**：效果动词须能指回已证活以上证据；证据七态词汇
   （已配置/已接线/已证活/已证效/缺/未观测/不适用）见 claim-discipline.md 映射表。
4. **证据环境梯级**（v1.108 批160）：「已证效」级宣称须点名梯级 R0–R3
   （本机套件/清洁环境/双跑发货门/陌生宿主+人感官），跨梯级外推与
   「计数≠行为」同族——见 claim-discipline.md 环境梯级节。

判断合并两条（多源候选/巡检发现/子代理产出）：**保留优先**——四要素
（目标+后果+属主+修复路径）全同才合并，丢弃留由，绝不为整洁砍真候选；
**冻结先于叙事**——判断冻结后才写叙事，叙事不许反哺判断。

## 供应链层（v1.42：门禁只验测试不够，还要验安全）

业界用三个真实 CVE 论证 hook 治理必要性（Endor Labs）——本层补密钥与依赖两面：

| 机制 | 机器强制 |
|------|---------|
| secret_scan（gitleaks-lite 零依赖） | 扫 staged **新增行**（历史密钥是全仓审计工具的职责）：高精度模式（AKIA/ghp_/私钥块/xox/AIza/sk-）不豁免任何路径——真密钥漏在测试里也是漏；通用 key=value 对 tests/ 与 *.md 豁免；命中 → **拦**（bypass 唯一出口）；文档示例串内置允许表 |
| 依赖审计（best-effort） | 锁文件 staged 才触发 `npm audit --json --package-lock-only`（解析漏洞计数只认 high/critical，不信 exit code——顾问修正）；**infra fail-open**（工具缺/超时/网络败 → warn+留痕），**findings fail-closed**（高危才拦）；非 npm 锁 v1 提示人工审计 |
| 降级 | `supply_chain.secrets/deps=false`（沿用 strict 降级先例）；`supply_chain.allowlist` 项目级追加 |
| 项目级 channels 信任（v1.66/1.67/1.68） | 项目 channels 仅机器侧信任表（`~/.zcode/regress-trusted-projects.json`）内项目可用，未受信回退机器级通道+stderr 提示；**授信=人工编辑该表**（`notify.py trust` 只读视图）；**信任解析零环境变量影响（v1.68）**——表路径经 passwd 数据库派生（HOME 间接层同封），RG_TRUST_PROJECT_CHANNELS/RG_TRUSTED_PROJECTS 缝已删（git commit 前缀注入即旁路，测试迁 monkeypatch 模块属性）；**内容钉（v1.72）**：边车 `regress-trusted-projects.fpr.json` 快照受信项目 notify 块——敏感面（channels/wecom 凭据/外发名单）变更即拒回退，人工出口=刷新信任表时间戳；非敏感变更 TOFU 重钉；部署自举=边车缺失首跑钉现状；共残差=agent 直接写表文件（transcript 可见，人侧定期 diff） |
| 钩子入口 env 白名单（v1.69） | launcher.js 构造洁净子进程环境：白名单只透传系统基础（PATH/HOME/LANG/TZ/TMPDIR）+代理+宿主契约五变量（SESSION/PROJECT_DIR/ZCODE_HOME/PLUGIN_ROOT）——`RG_*`/`WECOM_*`/`GIT_*` 注入在入口层失效（宿主 env 的信任/git 读数干扰整族封死；直接 CLI 调用不受影响，其信任面由 v1.68 表制管） |
| wecom 凭据字段门+基域钉住（v1.70） | 项目级 `wecom.corpid/secret/api_base_allowlist` 覆盖须项目受信，否则回退机器级+提示（克隆仓库携假凭据把通知发往自己企微的洞；`agentid/touser/事件开关`不受限=绑机器凭据的合法覆盖）；`WECOM_API_BASE` 仅许本机桩（测试）或机器配置 allowlist，恶域钉回官方域——凭据 POST 外泄面 |

## 测试运行器：显式声明与自动探测（v2.8.28，批231）

门禁「自己跑测试」的前提是认得出这个项目的测试。认不出时的旧表现：拦截
消息把「手动置 done」列为出路——真实项目据此把「先置 done 再提交」写成了
正式流程（工作区根 done 693 份仅 7 份门禁盖章、放行 595 次真跑测试 0 次）。
现行三层：

1. **显式声明（最优先，确定性）**：项目 `.regress/config.json`

   ```json
   "test_runner": {"cmd": "pnpm test", "cwd": "device-access-platform"}
   ```

   `cmd` 经 shell 执行；`cwd` 相对项目根（`.regress` 所在目录），可省。
   runner 记作 `custom`，缺省预算 900 秒（`test_runner.timeout` 可调，须小于
   门禁钩子超时）。命令输出含 node:test 汇总行时取计数；否则只按退出码判，
   事件里标 `exit-only`——0/0 放行仍是放行，但看得见它没解析出用例级结果。
2. **自动探测（兜底）**：项目根 → 一层子目录里的候选子项目。认
   jest / vitest（依赖）、`test` 脚本（npm-test）、pytest、maven、gradle、go；
   候选子项目按测试现场的强度择优，并列才按目录序：有 `tests/` 目录 >
   顶层有测试文件（Python 测试文件名、`*.test.*` / `*.spec.*`）> 仅对
   npm-test 做有界下钻才发现的（colocated 测试散在子目录；深度 6、条目
   6000，跳过 node_modules 等依赖与产物目录）。jest / vitest / pytest 等
   维持旧的保守规则、不下钻；旧规则认得出的现场恒胜过靠下钻才发现的——
   旧规则本有归属的工作区行为不变。自动探测仍是兜底：多子包工作区只落到
   其中一个，全覆盖靠显式 `cmd`。
3. **计数口径（node:test）**：TAP（`# tests N`）与 spec（`ℹ tests N`）两种
   reporter 都认，汇总行可带 pnpm 递归跑各包时的前缀（`包名 test: # pass 67`）；
   `pnpm test` 串联多段 `node --test` 时逐段求和；`todo` 计入
   skipped（跑了但不算验证）；退出码非零一律判失败（测试之后的步骤挂了）。

**门禁是否在验东西**：`history.py .regress stamp`（`/regress-stats` 首行）给
两个口径——done 里门禁盖章的占比、放行里真跑测试的占比（live 与归档全窗口）。

**探测试跑的代价**：自动探测认出的子项目如果是重型的（装依赖、构建），每次
提交都付这笔时间——探测只认「有 test 脚本」，量不了它多重。嫌慢就显式声明
一条快的，或调 `test_runner.timeout`。

**探测变宽的行为变化**：此前因「无运行器」被拦、靠置 done 过日子的项目，
现在可能在提交时真跑起测试并失败——把静默放行变成真拦，正确，但不是门禁
坏了；出路见拦截消息（显式声明 / quick 模式）。

## 增量测试档（v1.105.0 批156：快反馈位非验证完备位）

门禁跑测试恒全量的快节奏代价（首次提交改一文件也跑全套）在此档缓解——
**opt-in**：config `test_runner.incremental: true` + 可选 `test_map` 别名表：

```json
"test_runner": {
  "incremental": true,
  "test_map": {"hooks/scripts/read_before_edit_guard.py":
               "tests/test_read_before_edit.py"}
}
```

**策略=all-or-nothing 同名映射（顾问裁维持保守）**：每个 staged 文件映射
`tests/test_<stem>.py` 或 test_map 别名；测试文件自身 staged 直接入集；
**全部可映射才跑子集，任一无映射或命中共享夹具（conftest/pytest.ini/
pyproject/setup.cfg/package.json）即全量**——不混合子集与全量（混合的漏测
组合面不可推理；漏测是正确性问题，触发率是收益问题）。

**三条诚实防线**：①增量子集结果缓存条目带 scope=incremental，lookup 永不
回放（子集计数不冒充全量）；②行尾 N/N 硬对账豁免+note 留痕（事件可查）；
③commit_passed 事件带 incremental/subset（SLO 可观察增量使用率）。

**定性**：增量=快反馈位非验证完备位——全量兜底=项目 CI/哨兵轮（建议
incremental 开启的项目配 CI 全量位）。触发率观察位：事件增量占比 <20% 且
scope 隔离稳两轮后，才议混合策略（顾问替代方案门槛）。

## 周期校准位（v1.106.0 批157：同名映射盲区的统计兜底）

同名映射的已知盲区：改共享模块时，依赖它的非同名测试不跑（批156 自 declared）。
根治位是覆盖率映射（testmon，观察位未满前不引入），本位先补统计兜底——
**Microsoft TIA 生产铁律「周期性全量」同款**：config
`test_runner.full_every_n_commits: N`（int ≥2 生效，缺省/0/1=关），
每第 N 次增量机会放弃子集跑全量（stderr「校准位」一行 + 事件
note=full_calibration）。

**计数语义**：机会数=commit_passed 里 `incremental=true ∪ note=
full_calibration` 的 **base_head 去重**计数（amend/同树重试的重复事件
不去重会让校准被无限推迟——顾问抓漏修复）。被拦提交不写事件 → 重试仍是
校准。归档轮转计数变小 → 校准偏早触发=保守向可接受。校准跑全量 → 行尾
计数对账走常规路径（不豁免）。仅在 incremental 开启时生效。

## 纯文档跳全套（v2.8.51 批254：领航治理提交不再前台等 7～15 分钟）

**默认生效**：暂存文件**全部**命中 `test_runner.doc_only_paths` 的提交不跑测试
运行器，只做静态检查（`--precheck` 同样秒回）。病例（通途 2026-12-04 复测）：
领航每回治理文档提交都触发全套，并入后 16 次前台 `git commit` 共 5～14 分钟/次。

- 范围默认窄：`docs/治理/**`、`docs/fitness/**`、`docs/计划/**`、
  `.regress/manifests/**`、`device-access-platform/docs/fitness/**`、
  `device-access-platform/.regress/manifests/**`、`AGENTS.md`；被测试读取的文档
  面（如 `docs/验收`）不在内。`test_runner.doc_only_paths` 可覆盖（置空＝关闭）。
- **不确定就全跑**：任一文件不在范围、删除/重命名/符号链接/子模块/冲突态、
  merge/rebase/cherry-pick/revert 进行态、暂存为空、git 报错——都照跑全套。
- `test_runner.doc_only_mode`：`skip`（默认）｜`observe`（只留痕照跑，回退位）。
- 诚实面：commit_passed 事件 `cached="doc_only"`＋note `doc_only_skip`；行尾
  计数不对账（note `count_note_doc_only`）；清单盖章 `test_result` 写
  「纯文档提交未跑全套」而不是 0/0。预检提示行尾计数沿用最近一次全量实测数。
- 仍照跑的：held-out 束（只看 hooks/ scripts/ 暂存）、验收入环留痕、全部静态检查。

## 并行测试档（v1.106.0 批157：16 核闲置跑 118s 串行的对症药）

**opt-in**：config `test_runner.parallel` —— `true` = `-n auto`；正整数 =
指定 worker 数（容器 cgroup 下 cpu_count 虚高的显式覆写位）。pytest 分支
专用（jest/vitest 观察需求再议）；pytest-xdist 未装 → 串行回退 + stderr
安装提示（优化位不拦提交）。生效时命令追加 `-n <N> --dist loadfile`
（顾问护栏：文件不拆 worker——序敏感面最小化+worker 内缓存局部性），
commit_passed 事件带 `parallel` 字段（auto/workers:N/unavailable）。

**已知边界**：①xdist 改变执行模型，本套件有 order-dependency 前科——
发货门=串行+并行双跑全绿（一次性，脆弱点 parallel_xdist_isolation 锁定）；
②xdist 下失败明细行（stdout FAILED 行）格式未钉——失败时 failures 列表
可能退化为 (unknown)（不影响 pass 判定与 junitxml 计数）；③收益实测为本
仓双跑计时数（社区典型压缩 50-80% 是推断，不是承诺）；④
test_read_before_edit.py 曾是裸 `-n auto` 下的互踩重灾区（25 用例共用
会话键 test-unit 打同一状态文件，每轮失败用例不同、串行全绿，2026-10-29
实证）——批159（v1.107.1）起按用例独立会话键隔离+teardown 整删状态
文件，该文件裸并行不再红；loadfile 护栏照旧保留（其余序敏感文件仍
依赖）；guard 的同会话并发鲁棒性转由
test_concurrent_same_session_no_lost_update 显式锁定（不再靠并行档的
意外串味获得覆盖）。

## 待决积压老化报告（v1.106.0 批157：stale 降级人裁的前置观察位）

`python3 lib/notify.py backlog`（只读，不代裁）：未决笔数/最老天数/五档
年龄桶（0-3/3-7/7-14/14-30/>30 天）/按类型/按项目/超 30 天候选清单。
行业 stale-action 模式（打标降级→自动结案留痕）的决策材料——**降不降级、
怎么降由人裁**（已裁事件全部有用的数据说明队列有真值，不能静默清仓）；
TTL 方向性结论：行业主流是「过期=作废/降级」而非「过期=通过」。

## 多宿主适配层（v1.107.0 批158：AGENT-HOOKS-0.1 interceptor）

`hooks/scripts/lib/agent_hooks_adapter.py` 把提交门禁暴露为 AGENT-HOOKS-0.1
interceptor（零 SDK 依赖，鸭子类型 intercept(context)->Verdict）——面向
ZCode 之外的七个框架宿主（LangGraph/CrewAI/Claude Agent SDK 等）。能力
子集=仅 pre_tool_call 提交门禁；三档路径（反转白名单：不确定一律放慢让
门禁自判）；fail-closed 双层（拦截器自身 deny + 宿主 §6.3 兜底）；evidence
不存原始命令（隐私律）。ZCode 宿主勿装（与原生钩子链双重门禁）。能力声明
与安装片段：docs/AGENT-HOOKS.md。

## 影响面层（v1.101.0 批148：跨端变更从口头约定变机器位）

标本：tongtu-anquan-ai-workspace——AGENTS 写明「破坏性变更三端同窗口」「契约只扩不缩」
但全是人读条款；快节奏下跨三 App+共享包的提交视作普通变更零风险信号。本层把影响面
评审钉进门禁。**通用产品口径**：零硬编码路径，阶梯默认（显式配置=强制，自动推导=仅
警示，都无=惰性）。

**config 语法**（项目 `.regress/config.json`）：

```json
"blast_radius": {
  "high_impact": ["packages/contracts/**", "packages/database/**"],
  "units": ["apps/*", "packages/*"]
}
```

两键皆可选但至少一项非空才激活强制；glob 语义与清单 `boundary.include` 同源
（`dir/**`=目录自身+任意深度，`apps/*`=首段展开）。`units` 显式给出时优先于
工作区文件自动推导。

**阶梯默认**：

| 场景 | 行为 |
|------|------|
| 显式配置 + staged 触碰高影响路径 或 横跨≥2单元 | **强制四查**（下表 reason 拦） |
| 无配置 + 检出 monorepo 工作区文件（pnpm-workspace.yaml/lerna.json 等）且跨≥2单元 | 仅警示（commit_warned note=blast_radius_hint + stderr 指路配置）——零配置不强迫 |
| 都没有 | 完全惰性（既有行为逐位一致） |

强制四查（任一不过即拦，顺序如此）：

| reason | 含义 | 解法 |
|--------|------|------|
| blast_radius_no_manifest | 触发影响面但无活跃清单 | /regress-plan 建 M 档清单 |
| blast_radius_tier_floor | 清单 tier=S 低于影响面地板 M | 升档或拆分提交 |
| blast_radius_scope_missing | 清单缺 impact_scope 声明 | frontmatter 补 `impact_scope: [单元...]` |
| blast_radius_scope_mismatch | 声明未覆盖检出单元 | 补声明或拆分提交（声明面 ⊇ 触碰面） |

附带机制：高影响路径出现 staged **删除** → commit_warned note=blast_radius_deletion
（「只扩不缩」契约的提示位，记不拦）；四查全过 → note=blast_radius_passed（units 入
history，trace 可见）。

**与既有面的交互**：bypass 窗口=可逃（人裁阀+审计+reflection 还债提醒，同规则 A/B
语义——tongtu 标本 6 连 bypass 证明激进拦截催生逃生常态化，强制面只对显式 opt-in
开放）；配置节类型异常 → 惰性跳过+stderr 注记；工作区解析失败=降级无触发（安全侧
漏检，不是误拦）。**自动推导边界**：pnpm-workspace.yaml 手撕 packages 段、lerna.json
读 packages 键；turbo/nx 无列表键产出空=无触发；嵌套 monorepo（工作区文件在子目录）
靠 staged 首段目录探测（dap 标本形态）。**决策标注**：自动推导选仅警示=顾问不可用
降级自行决策（2026-10-24，化石在批148 清单），升格为拦须两轮野外数据人裁。

## SLO 记分牌（v1.101.1 批149：L9 骨架·步一——进化的目标函数）

`history.py <项目>/.regress slo` 五指标一屏（health_probe 探针 history.slo，哨兵
巡检二自动携带）：**逃逸率**（带外+bypass/全部提交，批147 source 分桶语义）｜
**误报率**（pending.stats——机器级全项目混合，勿按单项目解读）｜**裁决积压**
（待决笔数+最老年龄；积压=晋升回路饿死的前兆）｜**拦截复发**（同 reason ≥2 次
的中位相邻间隔——间隔拉长=规则生效的代理）｜**规则召回**（干净解决占比）。

定位：评测驱动运维的在线监控轨——规则/上下文的进化（批150 晋升管线）以这些
指标为目标函数；缺数据显示「缺」不炸。**边界**：五指标与"项目交付质量"的因果
链未验证，复发间隔/召回占比是行业同款代理而非金标准；SLO 异常→假设卡的机器
提案（提出侧自动化）等本板经 ≥1 轮哨兵实跑且至少一项指标有分辨力后再立项。

## 规则晋升管线（v1.102.0 批150：L9 骨架·步二——知识变更的渐进交付）

规律账本条目的 curation 生命周期：**shadow →（case 证据卡）→ promote 人裁
curated｜sweep 饿死 retired（留档可复活）**。新录默认影子——照常参与召回/
注入/计 fires（行为零变化），差别全在策展簿记；curated 永不自动退役。

| 动词 | 语义 |
|------|------|
| `case [--top N]` | shadow 证据卡：hits/occurrences/服役天数 + history 召回开火联查 + 建议三态（hits≥3=晋升[与 health 固化候选同源阈值]/超 TTL 且 hits<2=退役/hold） |
| `sweep` | 饿死退役（幂等留档；TTL=config `rules_ledger.shadow_ttl_days` 默认 60——低频项目调大） |
| `promote --sig` | 人裁盖章（shadow→curated；retired→curated=复活；evidence 自动捕获） |

与门禁侧的关系：**代码/配置变更**走清单门禁+重放实验（既有）；**知识/规则
变更**走本管线——两者合起来=规则变更的影子→量测→晋升渐进交付（生产共识：
Braintrust/Arize 金丝雀语义 + ACE 进化 playbook）。设计立场（材料包 A 病理
根治）：**度量自动（fires/开火联查机器做），人只守晋升**——回路里人的注意
力只花在盖章这一处。注入面影子条目带 🔬 前缀（prompt_intercept 规律行 +
门禁召回段），消费方可辨知识的新旧成色。

## 产物 schema 契约（v2.0.0 批162：考古承诺的机器位）

三族产物（journal/history/pending）写入口带 `schema_version: 1`（对账锚）；
读侧宽容惯例不变（坏行跳过/缺字段默认）——**考古夹具**
（tests/fixtures/archaeology/，真实地层取样脱敏）钉死「当前读者读得起
历史格式」，格式变更时 bump 版本号并补新形态夹具。因果链：清单带
`run:` 字段（自迭代 run/哨兵派单时盖一行）→ 转写/journal/门禁事件带
`run_id`；查询面 `history.py .regress trace <run-id>`（跨执行体一屏看全）。
span 树可视化=观察位不做（OTel 思想借字段不借 SDK）。

## 工程外围层（v2.1.0 批163：新鲜环境证明 + 静态检查 + 发布 tag）

三件外围补课（成熟度体检裁定的欠账；核心治理机制零改动）：

- **CI（.github/workflows/ci.yml）**：publish.py 全树镜像自动把 workflow 带上
  公网仓，每次 API push 触发——新鲜 runner 跑 ruff + mypy + pytest 串行。
  Python 钉 3.10（install.sh 契约下限——证明的是承诺）；串行是官方口径
  （xdist 不进依赖）。本地绿不再是发布的唯一证据。
- **静态检查（pyproject.toml）**：ruff E/F/W + line-length 120（中文注释不
  虚增行宽），存量清零首跑即抓到两条真 F821（cochange_rules CLI 分支
  os 未导入、test_history 死行）；E402 全局忽略=「sys.path 引导后置导入」
  装载惯例；facts.py E501 豁免=内嵌 frontmatter 串折行即改产物。mypy
  非严格起步（零注解存量不回扫），能力降级模式（try-import-fallback）
  的三个误报错误码按模块定向关闭。validate.sh 挂两检（本机未装提示跳过，
  CI 是硬执法点）。
- **发布 tag 双写（publish.py）**：等值校验通过后本地 HEAD 打轻量 tag +
  公网 API 建 refs/tags/v{version}。版本取 plugin.json（权威源——commit
  主题常引用多个历史版本，解析有歧义）；幂等（已存在跳过）；失败不
  fail 发布（书签不是门禁）。远端历史每次发布压一个 commit，历史版本
  无远端对象——旧版只补本地考古 tag（v2.0.0@4b8fe40），远端 tag 从
  v2.1.0 起前向。

- **平台支持矩阵（README 双语同步声明）**：批191 起 Linux=CI 实证 +
  Windows 10+=CI 实证（ubuntu/windows × 3.10/3.12 四腿 matrix；钩子链
  全走 node launcher 路由/安装器 Python 原生化/cp936 根治；真机 Windows
  验收待补——CI windows-latest 为替代证据，post_install_check 供真机
  自检）；macOS=预期兼容未实证（Unix 专属面仅 fcntl/pwd）。
- **覆盖率基线（2026-10-30 首测：总 59%，7830 语句）**：观察位非门槛。
  读数须知：本套件大量用例走 **subprocess 执行**（进程隔离是 hermetic
  绿的设计基础），进程内 coverage 看不见——pre_commit_guard 18%/
  read_before_edit 10% 是**测量伪影**（显示值远小于真实实测面），勿按
  此排补课。真值区：lib/ 模块（lease 89%/pending 91%/session_relay 93%/
  manifest_fields 100%/test_cache 87%）；低覆盖工具面（check_docs 35%/
  publish 46%）为可接受区。数字的用法=防回归趋势线+新增代码可见性，
  不作绝对质量宣称。

- **守卫自愈（v2.3.0 批165）**：提交门禁纳入 `boundary.include` 通配——
  与 Edit 面边界守卫同一匹配语义（复用 boundary_guard.path_matches 单一
  来源防复制漂移；导入缺席降级精确集，fail-safe 不破坏提交主路径）。
  此前分叉曾逼机械清理批逐条枚举 35 测试文件入册（163 活体）。写目标
  提取器对 pip/pip3/`python -m pip` install 前缀整组跳过（包名非写目标
  +「2>」幻影根修——动词捕获组在 2>&1 的 & 处截断），coreutils install
  保留捕获（反向用例钉死防过宽）。

## 机器事实卡（v1.32：跨项目地层，三层结构）

机器级经验（服务器拓扑/通道/环境坑/跨项目工具坑）不属于任何项目——沉在单项目地层里
别的项目借不到，人类被迫人肉跨会话转述（病例：企微通知任务跨会话交接）。

三层结构（形状由构造保证，不靠纪律维持——调研定稿见 REGRESS-2026-017）：

1. **路由层**：skill 描述常驻上下文，pushy 措辞对抗欠触发（平台官方指导）
2. **索引层**：SKILL.md 触发时加载——只有用法两行+日期倒序索引（recency 一眼可扫），
   `facts.py record` 每次落账后机械重建
3. **本体层**：`references/<域>.md` 按需整文件读，同键重录刷新日期+最新表述为准

三条纪律（涉机器事务时）：

1. **先查卡**：服务器/网络通道/本机环境与工具坑 → 读事实卡索引再动手
2. **否定式断言有保质期**：「没有 X 权限/X 不可用」超过一天，引用前必须复查
   （病例：另一会话已部署 ssh 直连，本会话还揣着几小时前的"无权"前提继续推理）
3. **接手跨会话任务先读 journal 尾部**：落账即交接，人不当传输层

铁律：**事实带日期（=最后验证为真）、只当线索不当结论**——可信但过期的事实带权威性
撒谎（病例：/opt 旧端口文件误导排查）。卡的生死判据在 /regress-stats：长期零新增=死重，
摘掉 finish 分支即退场（机制也要代谢）。

## 会话分层与执行基底（v2.7.4：super-agent 采用工程沉淀）

三条纪律（速览；PR 评审协议唯一属主=[pr-auto-review.md](pr-auto-review.md)）：

1. **影子优先宪法**：一切新增自主能力（自动化/新评审判据/自动合并类）
   先影子（observe/shadow）跑 N≥2 轮、双向校准（该放的放+该拦的拦）才
   转正。双先例：super-agent observe 模式验收（S1 拒外泄/S3 拒歧义）、
   PR 评审影子两轮（轮1 正确放行/轮2 正确升级）。
2. **会话分层**：Router 暖会话只留索引卡与指针（账本引用），Worker 冷
   会话带任务卡（清单=天然任务卡）用后即弃。上下文当缓存管：可重推导
   的一律 Spill 到账本，只 Inline 热事实（病例：单暖会话装一切=上下文
   债务，摘要压缩有损）。
3. **执行基底决策律**：任务形状选基底——可单 PR 化的异步活=工单
   （super-agent）；需跨任务语境的设计活=暖会话；并行研究=子代理；
   账本一律照记（账本让执行器可替换——框架会换，decisions.md 不会）。

## 降级

- `.regress/config.json` → `"strict": false`：门禁降级为仅警告
- `"boundary_enforced": false`：关闭边界守卫
- `/regress-bypass <分钟> [原因]`：限时赦免窗 + 审计（不可赦名单：执行阀=物理
  不可逆、先读后改=防盲改）；窗口台账见下
- `"read_before_edit_ratio": 0`：关闭先读后改门禁（降级留痕）
- `"execution_valve": false` / `REGRESS_VALVE=off`：关闭执行阀（留痕；环境变量
  只对直跑 CLI 生效，见下）

**RG_\* 环境开关的到达面（批138 文档修正）**：经 `launcher.js` 注册的钩子在
洁净环境跑（v1.69 白名单）——你 shell 里的 `RG_*`/`WECOM_*`/`GIT_*` **到不了**
那些钩子（防注入设计）。环境开关只对直跑 CLI 生效；要影响钩子行为用
config 开关或 `/regress-bypass`。

### 执行阀令牌账本（v2.8.32，批235）

令牌 `REGRESS_CONFIRM=YES` 是模型自己敲的——阀防误操作不防对抗，这本身
不奇怪。此前奇怪的是用了多少、用在哪、有多少其实不必带，没有任何一本账
记得。现在每一次凭令牌放行都留三样东西：

- **入账**：journal 的 `valve_token_used` 化石——`labels`（去掉令牌重跑检测，
  解锁了哪些灾难级类别）、`habitual`（带了令牌但一个类别都没命中）、命令头
  120 字符、会话号。
- **回执**：PreToolUse 的 `additionalContext` 当场送达主会话。需要令牌时点名
  类别；不需要时明说「本次并不需要——回归契约第 6 条：禁止习惯性携带」。
  放在动作当场而不是轮末，因为提醒级的 Stop 检查在 ZCode 下到不了模型。
- **汇总**：`journal.py <项目> valve` 给出合计、必要与习惯性携带、按类别、
  前三会话；`/regress-stats` 第 13 步。

令牌只在**命令词位置**才算：命令开头，或分隔符、`then`、`env`、另一条赋值
之后，且不在引号内。此前是命令串里出现令牌字样即全放——提交信息、echo、
文档里提到令牌也算携带，整条命令连同里面的真危险命令一起跳过检测。真机
40 种真实使用形态全部在命令词位置（回放核对），收紧不影响任何现有流程。

放行语义没有变：带令牌的命令照常放行。入账与回执里的任何异常都被吞掉
——阀的钩子条目带 `onError:"deny"`，异常外泄等于全机的 Bash 被拦。
令牌由谁授予（限时、限范围、一次性）是另一个问题：无人值守的定时会话
依赖令牌，收紧策略前先让这本账跑出数据。

### 工作树级不可逆命令与终端授权（v2.8.41，批244）

阀此前只认磁盘级与强推类的灾难。2026-11-24 实测：「git reset --hard」「git clean -fdx」
「git stash drop」「curl 地址 | sh」四条的判定全是放行——最常发生的不可逆不是格式化磁盘，
是把没提交的活弄丢。

**按仓库状态决定要不要令牌**（`execution_valve.py` 的 `WT_*`）：干净的仓库里 reset --hard
无物可丢，拦它只是仪式；有东西可丢才拦，与「rm -rf 项目内放行」对称。

| 类别 | 条件 | 命令 |
|---|---|---|
| 无条件 | 不看状态 | `git stash drop/clear`；curl 或 wget 管道进 shell |
| 有未提交改动 | 已跟踪文件有改动（含暂存） | `git reset --hard`；整树的 `git checkout .` / `git checkout -- .` / `git restore .` |
| 有未跟踪文件 | git status 里有未跟踪行 | `git clean` 带 f（演练 -n / --dry-run 不算） |

状态查不了（不是 git 仓、git 损坏、超时）= 状态未知：新增类别按要令牌处理，拦截说明里写明
查不了；既有类别不依赖这次探测。探测独立 try，任何失败都不抛——阀的钩子带 deny，抛出去等于
全机 Bash 被拦。单文件的 checkout 与 restore、stash 的存取、`git branch -D`（合并过的删了无损失，
未合并的要判祖先关系）本批不拦，记为观察位。阀看的是会话项目目录，命令里先 cd 到别处再 reset 的
查的是原目录的状态。

**终端一次性授权**（评审 P1-1 余项）：令牌是自报的——模型自己敲 `REGRESS_CONFIRM=YES` 就能过，
「令牌必须由意图方亲手敲入」这句话没有机器对应物。授权给人一条比「自己敲令牌」更省事的路，并且
带出处：

```bash
python3 <插件路径>/hooks/scripts/execution_valve.py grant '<命令全文>'
```

登记命令全文的指纹、绑定当时 git 的顶层目录、30 分钟有效、单次，落 `valve_grant` 化石；阀遇到
全文相同、同一仓库、未用未过期的命令时核销放行，落 `valve_token_used`（`granted_by=human_terminal`）
并当场回执。

**只能从终端来**（顾问预审的方向性否决）：原设想是在对话里说「授权执行 某命令」——入口事件分不清
人敲的、定时任务模板、粘贴内容，「整句独占」只是格式巧合不是机制。改成两道机制：登记要求标准输入
或输出至少一个是终端（代理的 Bash 工具不满足）；代理经 Bash 工具运行授权命令时阀直接拒绝，令牌也
解不开。授权只认全文、只认同一个仓库；带 cd、管道、命令串接、命令替换的不接受。两道都是提高门槛，
不是密码学意义上的保证——能伪造终端或改了文件名就绕得过，那时落账里的出处会假。

**写目标动词只在命令词位置才算**（`boundary_guard._verb_is_command_word`，评审 P1-7）：
「docker rm 容器名」「npm rm 包名」「git rm --cached 路径」是别人的子命令，不是在写项目里的
同名文件（真实项目 T 为此立过「先清理后收尾」的顺序规则）。命令词位置 = 段首、分隔符之后、命令替换
与反引号之内、sudo/env/time/xargs/find -exec/eval 这类包装词及其选项与环境赋值之后。判法是把动词
之前的文本按分隔符切开取最后一段，从右往左剥掉包装词、选项、赋值；剥空了就是命令词位置。

### 赦免窗台账（v2.8.33，批236）

bypass 是正当的逃生口；此前它只是一行手改的 config（`bypass_until`），没有
开窗记录、原因、还账状态，读侧只有一个净计数，轮末提醒「bypass.log 有行」
永不消账。现在：

- **脚本开窗**：`/regress-bypass` 走 `lib/bypass.py open`，`bypass_until` 键
  不变（边界守卫、派发口、门禁照旧读它），旁写 `bypass_window` /
  `bypass_reason` / `bypass_session`；history 落 `bypass_opened`——窗口号、
  时长、原因（可空）、会话、当时的活跃清单、开窗前 30 分钟本会话被拦几次
  （「冷开」在源头算准）。锁内读改写：两个会话同时开窗，后到的看得到先到的。
- **状态读时重放**（`history.bypass_windows`，live 加归档按时间）：`open`
  未到期 / `unused` 到期没用过 / `unpaid` 用过且到期、其后没有过门禁的提交
  也没人确认 / `repaid` 其后同会话有一次门禁放行（via=gate，**代理指标**——
  那次放行的测试跑在含这些改动的树上，不等于改动被验证过）或显式 `repay`
  （via=manual）。两种还账分开计，不合并。开窗时会话号未知的窗口退回
  项目级推导并标注。手改 config 的窗没有记录，其 `bypass_used` 单列。
- **门禁**：`bypass_used` 带窗口号；到期清理改为锁内重读——此前读在本轮
  开头、写在锁里，两头之间别的会话刚开的新窗会被覆盖掉。
- **看哪里**：`bypass.py <项目> status`、`history.py .regress bypass`、
  `/regress-stats` 第 14 步；已到期未还账的窗口在轮末被点名。

bypass 是项目级的：A 开窗，同项目 B 的提交同样被赦免。台账把窗口归于开窗人。

### fail-closed 语义（v1.99，批135）拦截器（边界/读门禁/执行阀/提交门禁/launcher）崩溃、载荷形态破坏（非 dict/
畸形 JSON）一律 **exit 2 拦截**——这是设计不是故障：宿主钩子语义「非 2=放行」，
静默 fail-open 是看不见的治理退化（宿主契约漂移必须响亮失败）。拦截消息必带
逃生路径；赦免判定（bypass 窗口/config 关闭项）独立于载荷解析——守卫坏了不
等于连 bypass 都救不回来。观测/增强钩子（risk/fail watch、self_heal、桥）崩溃
则干净跳过（exit 0 + stderr 一行）。已知残余：模块级 import 崩溃（PYTHONPATH
投毒）先于兜底层——注册命令 `python3 -E` 封 env 面 + health_probe 钩子探针兜
可见性。

**宿主层 fail-closed（v2.8.26，批228）**：脚本内的 exit 2 兜不到「钩子进程被
宿主超时杀掉 / 起不来」——ZCode 运行时只在钩子条目 `onError:"deny"` 且事件为
PreToolUse 时才把这判为拦，缺省放行。安装轨（`install.py`）与插件轨
（`hooks/hooks.json`）的提交门禁、边界守卫、执行阀条目均已带 `onError:"deny"`，
安装后自检第五查对账；先读后改条目不带（质量闸：超时放行的代价是一次盲改，
硬拦的代价是整个会话不能编辑）。观测/增强类钩子超时仍放行（设计语义）。

- **超时预算**：轻量守卫 30 秒（实测中位 50–60ms、p95 约 115ms）；提交门禁
  钩子 960 秒，须大于项目 `test_runner.timeout`（Maven/Gradle 缺省 900 秒）。
  调项目的测试预算时同步核对这一不等式——钩子超时罩不住测试预算时，提交会
  被硬拦而不是被放行。
- **生效面**：运行中的会话沿用启动时的钩子配置，重装后新会话生效。
- **被拦自救**：工具调用报 `PreToolUse hook failed and its onError is "deny"`
  时，看当日 `~/.zcode/cli/log/` 的 `hook.run.failed` 找原因；临时放行=把
  `~/.zcode/cli/config.json` 里该条目的 `onError` 改回 `allow`，事后改回。

### 装机来源追踪（v2.8.30，批233）

钩子脚本每次从磁盘重新执行——装进运行副本的就是全机会话立刻在跑的代码。
往运行副本里装东西的路有三条，此前都不问「装的是哪个提交」：

- **手动装机**（`install.py`）：直接拷工作树文件。现在真机装机前先查源码树的
  装机面（`hooks/`、`templates/`、`commands/`、两份手册文档、`plugin.json`）
  有没有未提交改动（已暂存也算）——有就拒装并逐个列出，**一个文件都不拷**。
  先提交（门禁会跑测试）再装；确知自己在装什么用 `python install.py
  --allow-dirty`，脏文件落进 `.source` 戳留痕。沙箱装机（设了
  `REGRESS_ZCODE_HOME`）不拦只落戳——开发期的狗粮本就跑在未提交的工作树上。
  装机面之外的改动（README、评审文档）不进运行副本，不构成拒装理由。
- **版本戳**（`.source`）：除版本号外记 `source_commit`、`source_dirty`、
  `source_dirty_files`；安装后自检在版本面之后给一行来源提示（脏来源 ⚠️，
  不计红——自检跑在装机之后，红只会误导）。
- **会话启动自愈**（`self_heal`）：源码版本号更高时从工作树全量覆盖已装副本
  ——版本号一改就触发，多会话环境下等于把开发中的工作树直接上线。现在装机面
  不干净就不升级，把「先提交后重启会话，或手动 `--allow-dirty` 装机」注入会话
  上下文。

三条路共用 `lib/provenance.py`。非 git 树、git 不可用、探测超时一律按「来源
未知、不脏」处理——来源追踪是增强，不许它把装机和自愈搞停。另：`python
install.py --help` 现在只打印用法（此前参数被静默忽略，`install.sh --help`
会直接跑一次完整安装）；未知参数报错退出。

### Stop 续行（v2.8.27，批230）

Stop 钩子的九项检查此前在 ZCode 下到不了模型，有两个独立的原因：

- **项目目录不上溯**：直接拿宿主给的目录拼 `.regress`，会话开在嵌套子仓时
  （本仓的狗粮布局、每日哨兵的工作目录）被判「未接入」，返回空。现在与
  提交门禁同源，向上找含 `.regress` 的目录。
- **输出形态不被送达**：ZCode 只在 Stop 钩子请求续行时才把文本送入下一轮
  （退出码 2，stderr 即续行原因；每轮最多 3 次），否则本轮直接结束。

现在的分级：

| 级别 | 检查 | 行为 |
|---|---|---|
| 续行级 | 未处置的用户纠正、急性失败风暴 | 退出码 2，续行文本进 stderr，模型再跑一轮 |
| 提醒级 | 方向漂移、bypass 提醒、读改比、pre-mortem、高风险未过审、打转检测、意图复述、决策落盘 | 维持退出码 0 加 additionalContext |

提醒级在 ZCode 下仍不进入下一轮（dsh 适配层对 reflection 的 stdout 也不读）——
这是已知残余，升级为续行还是改走推送，待两轮野外数据再议。

**配额**（两宿主一视同仁——dsh 没有「每轮最多 3 次」的宿主上限，对退出码 2
走 steer）：同一事由 10 分钟冷却、每会话最多 2 次；每会话每小时总计 6 次；
宿主已标明本轮是续行态时不再续。纠正类另受提醒侧既有的「同类 20 分钟冷却」
叠加，实际每会话 20 分钟内至多续行一次。状态落项目 `.regress/tmp/`；状态
写不进就不续行（无配额的续行是死循环）。

**生效面**：脚本每次都从已装副本重新执行，重装后对**所有会话**立即生效，
含运行中的会话与无人值守的定时任务。每次续行化石 `stop_continue` 入地层。

**关闭**：`.regress/config.json` 设 `"stop_continue": {"enabled": false}`，或
环境变量 `RG_STOP_CONTINUE=off`。

### 子代理派发口（v2.8.29，批232）

**宿主事实**：ZCode 不对子代理（Agent 工具）的工具调用触发任何钩子。2026-11-23
实证：运行时里钩子入口依赖执行上下文的 hookRunner，子代理运行时没有；当日日志
18 个子代理会话（前台与后台皆有）有工具调用、零钩子运行；官方文档《ZCode Hooks
实现现状》把 SubagentStart / SubagentStop 列为 P1 功能缺口。

**钩子覆盖矩阵**（如实声明——知道自己看不见什么）：

| 执行通道 | 钩子是否触发 | 治理落点 |
|---|---|---|
| 主会话的 Bash / Edit / Write | 是 | 边界守卫、执行阀、提交门禁、先读后改 |
| 主会话派发子代理的那一次调用（Agent / Task） | 是（派发口） | agent_dispatch_guard：注入纪律与边界、入账、可选硬拒绝 |
| 子代理内部的工具调用 | **否** | 无机器兜底——靠注入的纪律 + 主会话集成态核对 |
| 定时任务的创建 / 修改 / 删除（CronCreate / CronUpdate / CronDelete） | 是（PostToolUse，只入账） | risk_watch 落 `cron_change`：标题、cron 表达式、定时任务号、prompt 长度与指纹——不落全文（带生产机地址，地层随仓库走）、不拦 |
| Bash / Edit / Write 与定时任务之外的工具（MCP、node_repl、会话类） | 否（未注册） | 未治理 |
| 终端 / IDE / dsh worker 的提交 | 否 | git 观测钩子只记不拦（带外提交） |

定时任务这条只记「变了」，不记「变成什么」：prompt 指针变了就是模板改了，
全文在宿主自己的表里。判「这条输入是人还是定时任务」不做——要读宿主内部库
并靠文本比对，耦合脆弱，留给人裁。

**派发口做什么**（`hooks/scripts/agent_dispatch_guard.py`，matcher `Agent|Task`）：

1. **注入**：以 `updatedInput` 在子代理 prompt 头部加派发纪律——不提交、不再
   派发、不做不可逆命令、文件边界（列活跃清单的归属与边界文件）、越界即停；
   原 prompt 逐字保留在尾部，头部总长封顶。
2. **入账**：每次派发落 `agent_dispatch` 化石（类型、是否后台、活跃清单数）。
3. **可选硬拒绝**：`agent_dispatch.deny_general_in_planning: true` 时，本会话
   有待批准或受阻清单则拒绝 general-purpose 派发（其余类型照放）。缺省关——
   派发时无从得知子代理会碰哪些文件，一刀切会误伤多会话项目里的所有人。
4. **review-54 自动附探针审法**（批252）：`subagent_type` 为 `review-54`
   （提交前独立审查）时，在注入末尾追加一段审法——先真实数据演练、再逐条
   不变量探针、再对抗六类、最后才读差异，回报带探针清单；
   `agent_dispatch.inject_review_probes: false` 关（缺省开）。其余类型的
   注入文本逐字节不变。

**劝导层的诚实边界**：纪律没有机器兜底，子代理仍可能提交、仍可能越界。能兜住
的是集成态——主会话提交时门禁查越界文件；轮末提醒（提醒级，不续行）提示核对
子代理的提交。

**开关与生效面**：`agent_dispatch.enabled: false` 关注入；bypass 有效期内不
注入。注册面变更不热加载——重装后新会话起生效。守卫自身异常不拦派发（劝导层：
它挂了的后果是「没注入」，不是全机派发受阻）。

**宿主侧建议（非交付物）**：给实施类子代理定义（`.zcode/agents/*.md`）收窄
`tools`（去掉 Bash 或限只读工具），让「不提交」从劝导变成能力面事实。

### 信号账本（v2.8.35，批238）

规则只进不出、提示常响没人知道，共同的病因是没有读数。这一层只做读数，不动任何
拦截行为——动作归衰减律，另批。

- **登记表**（`lib/gate_registry.py`）：提交门禁每条拦截原因登记类别（safety 永不
  休眠 / form / hygiene，后两类退役期 180 天）、拦什么、逃生口、标本；入口钩子的每条
  提醒登记识别串。契约测试双向对账——代码里的原因必须在表里，表里的每条必须还活在
  代码里。`history.py .regress gates` 现打成表。标本一栏按拦截话术转写，未逐条回溯到
  原始病例：够用来找逃生口，不够当考古引用。
- **提示计数账本**（`.regress/signal-ledger.json`）：入口钩子每条输入记一行——输入数与
  各提示的命中/展示次数。按天存、留近 90 天、按输入长短分层（长输入多为定时任务模板，
  不分层会把基率摊薄）。只存数不存文本。钩子先输出提示再记账，取锁超时即丢弃这一次。
- **读数动词**：`history.py signals` 出逐门禁开火数、基率、首末次、零火与退役候选，外加
  逐提示命中率；`friction` 出每单首次放行前的拦截次数、零拦截首过率与三类拦截占比。
  门禁侧数据直接取自既有 history 事件，不另记账。读侧动词同时接受项目根与 .regress 目录。
- **出生五问**：新门禁在原有四问之外还要答退役条件（PHILOSOPHY §10）。
- **基率分母**只数门禁自己发的事件（放行、拦截、警示）；提交观测、纠正提醒一类旁路
  事件不是「门禁评估了一次提交」。

2026-11-24 自仓基线：285 次拦截里形式 173、卫生 46、实质 66；零拦截首过率 53%；
18 种拦截原因开过火、9 种零火。

### 衰减律（v2.8.36，批239）

读数有了，动作跟上。衰减律回答两个问题：一条规则多久不开火算该退场，一条提示
多久响一次算噪声。两个答案都必须可逆——休眠的规则一响就醒，静音的提示一不常响
就恢复。总开关 `signals.decay: "off"` 一关，两样都不判定，行为回到衰减律出现之前。

**门禁休眠**（`lib/gate_dormancy.py`）：四条同时成立才休眠——登记类别是 form 或
hygiene（safety 永不休眠）；不在 `signals.never_sleep` 里；本项目全窗口零火且门禁评估
的观测窗不短于该类别的退役期（180 天）；最近一次唤醒已过去 90 天。判定挂在门禁的
汇合点上（36 处拦截全走 `record` 再 `emit_block`），不改任何规则的判定条件。
模式 `signals.gate_dormancy`：

- `shadow`（默认）：照拦，只在拦截事件上带 `dormant_shadow` 标记。先看有多少次拦截
  本该放行再决定开不开——顾问预审裁的默认值：180 天零火只说明「没触发过」，不是
  「可以放行」的证据；无人值守的 worker 会得到一次免费通过。
- `on`：休眠规则对一次提交放行——记 `commit_warned` 与 `gate_woken`、打一行警示、发
  一条推送。放行的只是这一条规则，门禁从这一点继续往下走，测试与脆弱点复验照常。
  那一次违规就是唤醒，之后至少 90 天不再睡。

**入口提示静音**（`lib/signal_ledger.py` 的 `decay_step`）：没被钉住的提示，近 30 天在
短输入上命中率的 Wilson 置信下界到 50% 且样本满 100 条，就不再返回给会话，落
`signal_demoted`；上限落到 40% 以下恢复，落 `signal_revived`。上下限分开是滞回。静音
不等于不计数——被静音的提示照常记命中，否则永远等不到回落。样本不足、或落在上下限
之间的滞回带里，维持现状。`scout_escalate`、`correction`、`heavy_task` 永不静音
（`signals.always_show` 只能加钉）。模式 `signals.hint_decay`：`on`（默认）/`shadow`。

**入口误报用前馈根治**：模糊词、计划性、变更三类提示只看用户自己那句话（600 字以上
的输入只看头尾），分析类请求（提炼、总结、评估、反思……且没有硬改动动词）与可行性
提问不发。静音是安全网，不是主修法。

**纠正探针收窄**：`correction_unreviewed` 只看本会话欠的纠正，且未处置集合自上次留痕后
没变就不再留痕。标本：真实项目 T 根 1030 条事件、占提交 61%——同一条老纠正每次提交
重记一遍。全项目的未处置仍有 Stop 侧提醒与哨兵在看。

阈值与默认值都在 `signals` 节：`high` 0.5 / `low` 0.4 / `min_samples` 100 / `days` 30 /
`awake_days` 90。两个阈值是按极小样本的观察定的，账本攒够数据后该校准。

### 传感器标定（v2.8.37，批240）

门禁越硬，系统精度越取决于传感器。两个读数回答两个此前没人回答的问题——门禁在这个
项目里有没有在验东西；这些测试能不能变红。

**回路闭合**（`history.py .regress loophealth`）：只看最近 20 次放行，数其中真跑过测试的
次数（runner 不是 none，或命中测试缓存）。不低于 80% 闭合、不高于 20% 开路、之间是部分；
放行不足 5 次是「样本不足，不下结论」——不等于开路。没跑的按 note 分桶，下一步做什么
就看这一栏。盖章率答「历史上有没有空转」，它答「现在有没有在验」。回路开路的项目开会话时，
启动自检把事实放在项目经验摘要的首行（内容不变不重复注入）。标本：真实项目 T 根 594 次
零测试放行，一个多月没人发现。80 与 20 两条线是定的不是测出来的，它们不拦任何东西。

**红证配对**（`lib/redproof.py`，显式调用的标定工具，不在任何钩子路径上）：对近期动过
测试的提交，A 组是改动前的代码加该提交的测试文件，B 组是提交本身加同样的测试文件
（只在本组有红时跑，作对照）。新增测试函数逐条配对：

| 类别 | 含义 | 进不进红证率 |
|---|---|---|
| red | A 红 B 绿——真的能红，逐条验证过 | 进（分子） |
| green_at_base | 两组都绿——不变式或空测试 | 进（分母），再用探针筛嫌疑 |
| module_red | A 组整个文件导入失败——单条断言的敏感性没验证到 | 不进，计入「结构性不可配对」 |
| both_fail | 两组都红——环境因素 | 不进 |
| not_collected | 没跑到 | 不进，计入「结构性不可配对」 |

红证率 = red ÷ (red + green_at_base)。它与「结构性不可配对占比」必须一起读：测试与
实现写在同一个提交里时后者必然偏高，把前者的分母做小。2026-11-24 自仓首次正式标定
（15 个提交、196 条新增测试）：红证率 88%，结构性不可配对 55%，改动前也绿 11 条。

**空测试探针**：恒绿的空测试在配对里落进 green_at_base，会被当成噪声滤掉——所以对
它们再看两眼：函数体里没有任何断言（`green_no_assert`），或用 hasattr 守卫着调被测对象
（`green_guarded`）。只是嫌疑，不是判决。自仓首跑就标出了
`test_history_and_pending_survive_bad_bytes`——它已被本批改成直接调真实读函数。

**隔离**：旧代码上的测试会做旧代码做过的事（批229 标本：适配器端到端用例每跑一次向手机
发真实推送）。A 组必须在无网络的用户命名空间里跑（`unshare -rn`）并给假 HOME，机器不支持
就拒绝运行；`--no-isolation` 只放开 B 组。

**测试文件的判据**：测试目录下的文件都算；目录外的 `test_*.py` 还要看内容里真有
`def test_`——本仓的 `hooks/scripts/lib/test_runner.py` 是生产模块，名字以 test_ 开头，
首版把它当成测试文件铺进旧代码，批231 的 19 条红证里 16 条被误判成「改动前也绿」。

**不做门禁**：自仓红证率健康，默认门禁只会增加仪式。接入时跑一次（`/regress-init`
步骤 6），出现情形时抽查（`/regress-verify` 的周期抽查一节）。修复写在 tests/ 目录里的
提交会让 A 组也绿，工具分不清，只能靠人看单子。非 pytest 项目在 `test_runner.redproof_cmd`
里配带 `{files}` 与 `{out}` 占位的逐文件命令，否则如实报不可测。

### AI 续作友好度·实测（v2.8.46，批249）

静态清单测的是「有没有」——AGENTS.md 在不在、CI 配没配；摩擦来自「怎么长」。标本
（2026-11-30 只读取证）：一个真实租户仓入口文档三层、活范本、守卫测试、CI 俱全，行业清单
逐项过关，近 5 天仍开 37 个 bypass 窗，理由约六成是共享产物上的并行协调；归档期 464 次
拦截实质类为 0，头号是 `no_test_runner` 156 次。这些全是门禁已经记下的事，只是没人归类。
本读数把它们归类，不出总分、不拦任何东西。

`history.py .regress aifriendly [天数]`（默认 30 天；`/regress-stats` 第 21 项），全部由
既有记录派生，不新增采集：

| 类 | 读什么 | 数据来自 |
|---|---|---|
| S1 验证回路 | `no_test_runner` 的开火与静默、走窗提交占比、实质类拦截占比、回路闭合 | history 事件 |
| S2 协调热点 | 窗口内被 ≥3 张清单声明的文件、跨会话冲突次数 | 清单的 planned_changes |
| S3 治理错配 | bypass 窗口理由分桶（同文去重）、`compound_stage_commit` 次数；批251 起加边界守卫的拦截与豁免计数 | bypass_opened 的理由；journal 的 `boundary_blocked`/`boundary_exempt` |
| S4 知识层预算 | decisions.md / 各层 AGENTS.md / 清单的体量；入口文档的悬空指针 | 文件体量 |
| S5 可读预算 | 窗口内被声明的手写源码里 ≥1000 行的 | 清单声明的文件 |

**阳性对照是这份读数的核心计分**：每种拦截原因末次开火之后门禁又评估了多少次。评估
≥20 次且末次开火距今 ≥3 天记「已静默」，否则列入「仍复发」——那是要路由去物化的
（PHILOSOPHY §14：第三次复发的规律不写成第四段文字）。只看末次开火之后，不看窗口口径：
修复落在窗口内时（`no_test_runner` 10-23 至 11-23 开火 156 次，其后 311 次评估零开火），
窗口口径会把它误报成仍在开火。首次真实运行的两仓读数：租户仓 T 已静默 12 种、仍复发
5 种（`compound_stage_commit` 95 次、`finish_missing` 74 次、`cross_session_clash` 16 次）；
自仓已静默 16 种（含批243 提交信息机器拼装后不再开火的 `message_*` 两个原因）、仍复发
2 种。

**几条派生纪律**（每一条都是首次真实运行时被数据纠正的）：清单路径只去一对前导 `./`
——`.regress/…` 的前导点要留着；热点键用解析后的真实路径，同一个文件在「相对项目根」
与「相对子仓」两种写法下按唯一路径后缀并成一个，两个包里的同名文件不替人猜；可读预算
只看手写源码——第三方目录、压缩文件、`.d.ts`、二进制都不算（标本：vendor 下的 wasm
包装脚本 9068 行挤掉了十个真热点）；入口文档的悬空指针先按 `.regress/` 找、再按项目根找。

**读法**：「已静默」只说明近若干次评估没再因它被拦，不等于这类问题消失——样本量看
「其后 N 次评估」；bypass 理由分桶是关键词启发式（oracle 类脆弱点），只排序不下结论；
窗口内门禁评估不足 10 次时 S1 只说「样本不足，不下结论」。末行恒印「未测量 ≠ 良好」：
测试回路耗时、入口文档内容质量、代码健康、跨项目可比性本读数都不测。读数只是入口，
每一类的「↳ 路由」指向该去的物化位；设计时前馈与物化阶梯是后续批次，以这份读数在
两个仓上的结果为立项前提。

**边界**：不做静态清单打分、总分与徽章；不加门禁、不加每轮注入的引导文案；不代写项目根
的 AGENTS.md；不做代码结构审计（特性图已否决）。被否方案与重评触发器记在治理层
decisions.md 的 2026-11-30 条目。

### 设计时前馈与物化阶梯（v2.8.47，批250）

批249 让摩擦可见；这一层把读数送回两个时刻——agent 做设计的那一刻，与沉淀的那一刻。
全是「读数→建议」：不写项目代码、不加门禁、不加每轮注入的引导文案。

- **设计前馈**（`history.py .regress aifriendly --from-manifest <清单>`；`/regress-plan` 4.5 在
  规律召回之后同位置再跑一次）：只列与本单相关的——改动面命中的协调热点与大文件、仍复发
  且累计 ≥3 次的拦截原因、相关的假设失效、≥3 次的 bypass 理由桶。「相关」三档：出自本单
  清单 > 文本点到本单的文件 > 出自声明过同一文件的清单；热点文件不参与判相关（人人都碰的
  文件不携带相关性——标本：首版按「同文件」判，每张清单都声明版本文件与 README，两个仓
  各报 11 条，多数不相关）。假设失效的原文按原文搜各级 AGENTS.md、模块卡、ADR 与热点
  `.md`（项目实际在用的账本），改写过的不算命中：未见于 ≠ 没物化。
- **协调取舍**（`/regress-plan` 4.8 与清单模板）：改动面命中协调热点时，设计取舍下再答
  一行——继续加行式登记，还是改为分区式登记（每特性一文件、glob 发现）；新增的序号类
  产物默认时间戳加随机命名。是设计提问，门禁不查这一行在不在。
- **升格候选**（`history.py .regress escalate`；`/regress-learn` 与 `/regress-finish` 步骤 4）：
  仍复发且累计够多的拦截原因（默认 ≥5 次，并发类 ≥3）、≥3 次的理由桶、被 ≥10 张清单
  声明的热点，各带一句建议路由——写得成机器的写机器（前馈），写不成的改形，两样都给
  不出的归人看。候选逐行列出、写明待人批；本读数不写项目代码（PHILOSOPHY §14 新加的
  一档）。
- **入口文档位**（`/regress-init` 步骤 5）：项目根既无 AGENTS.md 也无 CLAUDE.md 时附一份
  建议稿，只打印不代写。

首次真实运行（2026-11-30，只读）：租户仓 T 的一张清单经前馈报出 `migrate.test.mjs` 被 102
张清单声明、1737 行，外加出自这张清单自己的一条假设失效（「先 initialize 后 migrate」在
空库上不成立）；`escalate` 在该仓列出 18 条候选（`compound_stage_commit` 95 次、
`finish_missing` 74 次、`cross_session_clash` 16 次、共享冲突桶 17、让号桶 6、收口后桶 7），
在自仓列出 11 条——其中 `message_no_count_claim` 的第 8 次开火是批249 提交时我自己踩的。

**不在这批里的**：生命周期错配（收口后被拦、人类临时令无单可依——占该仓 bypass 窗的
27.5%）修起来要改边界守卫在 done 之后的行为、要开轻量立单通道，是门禁行为变更，另出
计划卡；这批只把它列成候选。

### 单之外的时刻：实测与修正（v2.8.48，批251）

批250 记的 27.5% 是低估。逐条读真仓 T 的 44 条窗口理由原文、按根因重分：留存取证
5–7 个、残留清单（PR 已并入但清单没收口，挡住他人）3 个、done 之后返修 2–4 个、无单被锁
与人类临时令 3–4 个——合计约 17 个（约 40%）。关键词桶把「残留清单…账本…收口遗漏」
分进了共享冲突，把「清单已 done 后返修」也分进了共享冲突，「并入取并集」这种协调窗反被
「并入」分进了收口后。桶只是粗筛：批251 加了「残留清单」「done 后返修」两桶排在共享冲突
之前，「并入」移出收口后。这条已记为批249 的假设失效（was→reality→evidence）。

同一次取证的三个事实，是上面「单之外的时刻」一节的依据：守卫的放行条件是
「无边界信息**且**没配禁改区」，配了禁改区的项目一旦没有活跃清单就全部落到兜底（夹具
复现：写 `src/new.ts` 被拦，报错里的清单名单是空的）；往 /tmp 写草稿的五种 Bash 形态全拦；
守卫拦截时只打印、不入地层。**计分（物化后复发）**：真仓 T 此后「合并后留存取证」类
理由的走窗应不再出现，取而代之的是 `boundary_exempt` 行；≥20 次评估且 ≥3 天后仍出现，
记假设失效。

### 人的输入通道（v2.8.38，批241）

人在这套系统里只有六个输入通道：批准与否决、直接改产物、紧急 bypass、对话里纠正、对推送
做裁决、感官终验。2026-11-24 实测后两个从未真正被用过——76 天推送 1718 次、人工裁决 40 条、
未决 797 条、感官读数 0 条。原因不是人懒：账清不完，回话没人接。能 sensed 但不能 actuate 的
输入通道是装饰。本节把两个通道接通，并把不可能清完的账变成一份抽样清单。

**裁决请求分层**（`notify.py` 的 `_verdict_asked`）：每条决策推送照常入台账，但只对一部分
请求裁决——实质与安全类的拦截、批准、受阻、收尾、感官照旧请求；形式与卫生类的拦截按比率
抽样（`notify.verdict_sample_rate`，默认两成），抽中与否由「项目 + 指纹」的哈希决定，
可复现。没被请求的记录标记 `requested: false`，推送正文不带「回有用/误报」。

**抽样不制造盲区**（顾问预审的方向性修正）：形式与卫生类恰是误报高发区，只静默不给出路，
误报率就成了选择偏差的产物。三件事配套：
- **事后申诉**：人带号回「有用/误报/忽略」，那条记录无论有没有被请求都回流，计入误报率；
- **盲区哨兵**：`notify.py stats` 列出未请求量、申诉量、过期量；未请求满 20 条而申诉为零时
  提示盲区；
- **审计动词**：`pending.py audit --k 5` 按周为种子从未请求的记录里随机挑几条给人看。

**回复词回流**（入口钩子，只认整句）：「有用」「误报」「忽略」，号在前在后都认（`误报 #12`）。
带号结那一条；不带号只结本项目最近一条被请求的，且必须还在 30 分钟内——隔久了再回一个词，
人心里想的可能是另一条，此时提示带号并列出最近三条。句中的词（「这个提示很有用」）不是裁决。

**过期是第四种结局**：`pending.py expire` 把被请求超过 30 天没人裁的记为 `expired`，不进有用
也不进误报——没人裁不等于有用，也不等于误报。旧口径的存量没有请求标记，不带
`--include-legacy` 不动（要不要批量结掉是人裁）。

**误报率带区间**：Wilson 95% 区间与样本量一起给。40 条裁决 0 误报，上界约 7%——不给区间会被
读成「零」。未请求的、过期的、机器自动回流的（清单过门禁按 ref 结掉的）都不进分子分母。

**感官终验入口**：「V3 通过」「V3 不通过」落带 `result` 的 `human_check` 化石，回执告诉
会话下一步该不该把脆弱点标 locked。门禁核验感官化石要求 `result` 是 `pass`——此前只看化石
在不在，人回「不通过」同样能过门禁；缺结果字段的行也不默认通过。

**临行只认枚举内的无异议**：`plan_approve --provisional` 要求预审化石的 verdict 是
`no_objection`；`objection`、`unavailable`、自由文本一律拒。此前只看化石在不在——136 条
预审化石的 verdict 是自由文本，数不出否决了几次。读数侧把自由文本旧行归为未分类，不崩。

**一处顺藤摸出来的既有泄漏（批241 实施中发现）**：held-out 验收门的九个场景项目（h1…h9）
是假项目，它们触发的「提交被拦」却是真推送。场景运行器此前原样继承环境——单测里有夹具
兜着，但提交门禁是在钩子的洁净环境里调用它的，那里没有任何隔离变量：每提交一次触及
hooks 的变更，就向真实企业微信推 7 条、往真实待决台账写 7 条（发送台账累计 746 条）。
修在运行器自己身上（`_scenario_env` 强制 `RG_NO_NOTIFY` 与临时台账路径）：谁调用都隔离。
存量里 34 条没有清单号的一直挂在未决里，读数把它们单列为测试垃圾（判据窄：本机就有一个
真实项目目录叫 h3，它的拦截标题带 REGRESS- 清单号，不许误伤）；批量结掉是显式命令
`pending.py purge`，不自动跑。

**存量读数（2026-11-24，新口径首读）**：台账共 1780 条；人工裁决 33 条（有用 32 / 误报 0 /
忽略 1），误报率 0%，95% 区间 0–10.4%；旧口径的存量未决 744 条，全是没人裁决的拦截推送，
主体来自无人值守会话所在的真实项目（通途 225、safe-system 95、device-access-platform 74）。
按新口径它们不再请求裁决，要不要批量过期由人跑 `pending.py expire --include-legacy` 决定。

### 准入回执与冷字段（v2.8.39，批242）

冷字段的通病是靠善意填写、没人读。2026-11-24 自仓实测：assumptions 97.5% 为空、
ambiguities_resolved 98% 为空、假设账本只有 4 份有行。入口钩子每次都在检测模糊词，AI 的
自决却从不写进清单——人扫卡片时看不到 AI 替自己做了什么。

**准入回执**（`plan_approve`，批准与临行都走，只报不拦）：

- **AI 替人做的决定**：取自清单 `ambiguities_resolved`，逐条列歧义点、AI 的选择、依据
  （最多五条）。键不在清单里写「未记录」，键在而列表为空才写「零自决」——98% 为空的
  字段一律读成「没有歧义」，冷字段的病就被读数掩盖了。临行推送带上自决项，进否决窗。
- **本项目填写率**：自决项、假设、脆弱点三项的覆盖率。趋势比单次读数容易被感知。
- **缺件点名**：M/L 档判据缺（验：命令）、全貌三行缺行、开发边界为空。判定沿用门禁与批准
  推送已在用的同一提取函数（`manifest_parser.ears_extract`）——同一套判据从提交时前移到
  批准时，返工从小时级降到秒级。不拦：硬拦会把预授权的无人值守流程卡死在批准这一步，
  门禁在提交时已经兜底。
- **规律召回**：按清单的改动面召回地层规律（`rules_ledger.match --from-manifest`），列出
  并建议挂牌为脆弱点。召回是建议不是保证——文件改了名就召不回。

每次回执落一条 `entry_report` 化石（自决项数、是否未记录、点名的缺件、规律命中数）。
`history.py fields` 读出它的消费闭环：回执点名之后，同一清单还有没有被门禁以同类原因拦下
——有，说明回执当时没被消费。只报不拦的东西最大的风险是没人读，这个读数回答的就是这个。

**字段衰变报告**（`history.py .regress fields`）：清单的每个 frontmatter 字段与模板里定义过
的小节，覆盖率（填了的 ÷ 全部清单）。键在值为空不算填；正文只有模板占位或一个「无」字
不算写了。低于一成标冷。正文只列模板定义过的小节，自由小节只给总数。
2026-11-24 自仓首读（207 份）：验收标准 90%、深查节 29%、需求理解 10%，广度矩阵、
架构影响、假设账本、环境准备、报错自救等模板小节全部在一成以下；ADR 0 份有内容。
**只出读数**：从模板里删字段是不可逆的方向性决定，等报告在多个项目上跑过再裁。

### 形式补写与诊断（v2.8.40，批243）

形式摩擦之所以是摩擦，是因为用了反馈去做前馈本来能做掉的事。2026-11-24 自仓实测：285 次拦截
里形式与卫生类 231 次，其中提交信息三条规则（缺清单号、计数不符、缺计数）与复合暂存共 131 次——
清单号与测试计数都是机器手里现成的数据。

**提交信息机器生成**（`history.py .regress commitmsg`）：按进行中的清单（多份时优先盖着本会话戳的）
拼一条可用的提交信息：清单号、需求首句（过脱敏、压单行）、改动点数。测试缓存里有本树的通过结果
（`lookup` 自带时效）时行尾带实测计数并注明取自哪个时刻的缓存；没有就不编数字，注明待门禁实测
后补。不自动提交，不改写人写的提交信息。

**失败摘录**（`fail_watch` + `lib/redact.py`）：`tool_fail` 化石带一段错误摘录——压单行、留头部
200 字符。此前只记「哪个工具、哪个文件」：163 条失败里 121 条是 Edit 失败、最大单一目标是清单文件
自己，至今归不了因。脱敏从严：提到凭据（口令、令牌、密钥、带参数的地址一类）的失败文本整条不进
地层，只记「丢弃过」这个事实；其余把内网地址、带参数的地址、像密钥的长串换成占位。
**未证**：ZCode 的失败载荷里到底带不带错误文本、是什么形态，宿主日志不记录这个事件，本机无法
核实——钩子里那道 dsh 契约的自筛（只认「[exit code: N]」或「Error:」开头）对 ZCode 载荷是否
误丢真实失败，要等一份真实载荷样本。

**kind 的形态契约**（`journal.py`）：小写字母开头、只含小写字母数字下划线、2 到 48 字符；不合规
拒绝写入并退出码 2，stderr 回显合规示例（真实项目的地层里出现过把「--help」和整句话当 kind 的行）。
形态合规但不在已登记核心种类里的照常写入、带 `kind_unregistered` 标记、命令行顺口提一句——
不做全量白名单：每个新批都要改注册表，那种注册表必然漂移。`journal.py <目录> kinds` 列出分布，
野生的单列。按批复核时决定收编还是改名；一个月新增超过五种就该收紧成软白名单。

**修 bug 不带测试的软提示**（门禁第 5 节，不拦）：进行中的清单需求文本写着修复、bug、缺陷、根治，
而未过滤的暂存清单里没有任何测试文件时，打一行提示并留痕 `bugfix_without_test`。不拦的理由
（第 3 批预审的顾问建议）：测试与实现写在同一个提交里时红证配不上对，硬拦会让豁免泛滥——先提示。
注意判断用的是未过滤的暂存清单：门禁内部的暂存清单会滤掉测试文件，拿它判断「带没带测试」
永远是否（本批的用例抓到的）。

### 计划链接与派发交接（v2.8.42，批245）

清单是工单级合同（自仓中位数四到五个文件），档位 S、M、L 是轻重不是粒度——清单之间
是平的。母计划在它上面一层。

**父链接**（清单的 `parent` 字段，可选）：母计划的引用（路径或标识）。`history.py .regress
planboard` 按它汇总每份母计划下的清单数与各状态的数量，没有父链接的如实计为独立清单，
不塞进任何母计划。不强制——七成清单是独立小批，强制填只会逼人写一个假的父引用。
母计划本身不在产物层时（比如留在编辑器的计划缓存里），引用会漂移，本读数不管它。
不做冲突预检：同页面冲突的预检要读母计划的页面清单，真实项目靠串行与事后冲突引擎。

**派发口注入验收小头**（`agent_dispatch_guard.acceptance_header`）：子代理内部不过任何
钩子，它手里唯一能自证的东西就是验收行。注入的是边界不是任务（顾问预审：派发口的任务
说明最容易变成新的噪声源）——清单范围与边界清单同口径（祖先链上各 `.regress` 根取并集），
只注入与任务说明提到的文件相关的那份清单（带行号的引用、目录通配都算提到）；任务说明
没提文件且只有一份进行中清单时才注入它；其余只列清单号一行。每份清单至多三条验收行，
没勾的在前（欠着的才是子代理该对齐的），去重，行太长截中段（判据留头、验证命令留尾），
整段封顶 1200 字符，并写明「验收行是边界不是任务目标，与任务说明冲突时以清单为准」。
他会话的清单不注入；一条能用的判据都没有时不出空壳标题。

**回路清单**（`docs/loops.md`，一页，不建图）：控制论书目里真正有用的是「把每个闭环
列出来，问它是负反馈还是正反馈，正反馈的饱和在哪」这一条习惯。十三行里第 10 行
「规则增生」是唯一的正反馈，也是饱和最弱的一条——读数有了（信号账本、字段衰变报告），
自动退役没有（法归人类）。第 4 行「派发口」是开环：子代理收到什么就做什么。

### 门禁的视力（v2.8.43，批246）

提交门禁要答的第一个问题是「这次提交改了哪些文件」。嵌套布局（治理数据 `.regress` 在工作区根、
代码是一级子仓）下，门禁此前只靠活跃清单声明的文件路径去认子仓；清单写带仓前缀的路径
（`regress-guard/x`）时一个子仓都认不出，暂存清单恒为空——越界检查、跨会话冲突、修 bug 提示
全对着空集判（探针实证：清单外的文件可被悄悄提交）。批246 起：

- **提交所在仓恒相关**。提交在哪个仓发生是事实：从钩子载荷的工作目录取 git 顶层（`tool_input.cwd`
  → 顶层 `cwd` → 进程工作目录，再按命令里提交之前的 `cd` 段改写）；它不同于项目目录自己的仓、
  且位于项目目录之下时，其暂存文件并入暂存清单。声明锚定照旧，别的子仓的陈旧暂存仍不混入。
- **声明路径按提交所在仓归一**。带这个仓前缀的声明在比对时去掉前缀（`regress-guard/x` 按 `x` 计），
  用于归因计分、越界检查、跨会话冲突与边界通配匹配；别的仓的前缀不给记功。两种写法（子仓相对、
  带仓前缀）都认，模板推荐的写法不变。
- **分两步放开**（顾问预审）。越界检查、跨会话冲突、修 bug 提示立即生效。held-out 束的触发条件
  与增量测试映射看的也是暂存清单，两者在这个布局下从未自动生效过；对「此前认不出的仓」先只影子
  记录（`vision_shadow` 留痕说明本来会做什么，行为不变），`.regress/config.json` 的
  `gate_vision` 节写 `enforce: true` 放开后才真做；增量映射收项目目录相对路径（测试在那里跑）。
- 提交通过记录里多了 `commit_repo` 字段：这次提交看见了哪个仓。

**清单的 YAML 写坏了**。PyYAML 报错后解析器此前静默退到手写兜底，字段可能被截坏而门禁照常采信
（批245 的复验命令）。装了 PyYAML 的机器上，活跃清单的语法错误由门禁阻断并报出行列
（`manifest_yaml_invalid`）；已收尾的旧清单不管，他会话的清单只警告；批准与临行时的准入回执
先点到。没装 PyYAML 的机器没有参照解析器：兜底遇到归类不了的行只警告。

**手写兜底解析器是零依赖环境里唯一的解析器**（211 份真实清单实测）：此前不认折行——续行整行
丢弃，折行写的复验命令被截坏 94 条；值首尾的引号字符一律剥掉；流式映射读成垃圾，声明文件全丢。
批246 起并回续行（列表项的键在短横之后那一列）、去引号只在同种引号包住整个值时做（单引号串里的
`''` 是一个引号）、支持流式映射与块标量、归类不了的行报出来。仍是子集：列表项里再嵌列表的缩进
变体、日期类的类型差异没有对齐。

**零依赖路径的「写」**（v2.8.45，批248）。第一次挡掉 PyYAML 跑全量才看见：兜底的回写给所有字符串加
双引号且不转义——值里带一个双引号就写出非法 YAML（211 份真实清单里 66 份回写后 PyYAML 读不回去），嵌套映射
写成 Python 的 repr。门禁在零依赖机器上每次给清单盖章都走它，叠加上一批「活跃清单语法错误即拦」，等于
零依赖机器盖过章的清单换台机器就提交不了。现在回写是递归的块风格，形态对齐 PyYAML 的缺省写法；标量只在
必要时加引号，拿不准一律加（多一对引号只影响 diff，读成另一种类型才是错）；需要引号且不含控制字符时用
单引号，含控制字符时双引号转义，读写对称；空列表、空映射、空串显式写。列表项里的键下再挂集合写行内
形态——读的一侧不认那种缩进变体，回写必须自己读得回来。裁判测量：205 份清单回写后 PyYAML 读回全部等值
（旧写法 66 份非法、5 份走样），10895 个字符串值的裸写判定逐个过。读的一侧同时认任意键上的流式集合
（此前只有 tests_required 认方括号——影响面检查把声明的单元读成字符串而误拦）；带引号的仍是字符串，
211 份清单里 3 处那样写的语义不变。

**零依赖全量检查**：`python3 scripts/zero_dep_check.py`。临时目录里放 sitecustomize 让导入 yaml 报
「模块不存在」，经 PYTHONPATH 传给测试进程和它起的钩子子进程；先探一下是不是真挡住了，没挡住退出 2
（否则跑的还是装着 PyYAML 的那条路，读数是假的）。CI 各腿都装着 PyYAML，这条路径只有这个脚本在跑。

写清单的两条纪律：纯量的续行要比它的键缩进得更深（与键齐平不是合法 YAML）；写完看一眼准入回执
有没有点到语法错误。

### 深查节规约（v1.93.0/121，M/L 档）

清单验收标准之后加「## 深查节」：三反问各一行实答（验证位错位/判据外推/心虚
探测）。门禁 6.5b 在 M/L done 时查**结构在场**（三问+非占位答）——质量留纪律，
照抄问题原文不算答。这是把用户的「深入审查，是否还有遗漏」提前替用户说：
对账查询之外强制跑一次覆盖查询。

## 提交归因收紧（v2.8.53 批256：done 清单的收尾提交凭信息借号过检）

**根因**。归因兜底链的最后一步曾是「第一个非 planning 清单」：done 清单不在
活跃集，它的收尾提交在场时打分无胜者，兜底落到 blocked 邻居——一个挂起任务
冻结全仓提交（2026-12-10 环境安装仓实证：006 的交付被归到 blocked 的 005）。

**新顺序**。证据（打分）→ 信息清单号（仅限 done 清单的收尾提交）→ provisional
→ 第一个非 planning/blocked → planning → 全是 blocked 时给指引起拦。planning
仍是最后的锚（原行为）；blocked 永不当兜底锚——打分胜者是 blocked 时仍按证据
归它（S12/S17 钉住）。

**信息借号的四条采信条件**（`_message_ref_done`，全中才认）：

1. 编号对应一份真实清单，status=done，且不在活跃候选里——活跃的已由打分裁决
   过，信息不能翻案；
2. 暂存的实现文件（去掉 `.regress/**` 与通用件）全部在该清单声明内——夹带一个
   没声明的文件就不认；
3. 该清单自己的文件在本次暂存里——收尾提交带着清单走；清单收尾之后的改动
   不算，得重开清单或立新清单；
4. 只在「打分无胜者」或「打分胜者是 blocked」时才轮到它——证据永远优先，
   blocked 不该挡住合法的 done 交付。

多份清单都命中时按文件名序先到先判；先碰到的那份不是 done 或不被采信，整个
不采信（保守）。未采信的原因以 warning 打到 stderr，并记 `note` 事件
（`message_ref_rejected`／`attribution_by_message_ref`）入地层可查。

**全是 blocked 的拦截**（`attribution_no_anchor`，safety 组）。候选全是 blocked
（等人类）或信息里的清单号未被采信时，提交被指引性拦截，三条出路：①本提交是
某个已完成清单的收尾提交——信息写它的清单号、只暂存它声明的实现文件、并把它
自己的清单文件一并暂存；②清单收尾之后又改了东西——先重开那份清单
（`plan_approve.py 清单路径 --reopen`）或立新清单；③blocked 清单在等人类——
解阻或收尾后，再提交它自己的文件。

**编号认法**（与提交信息早查一致）：全 ID（`REGRESS-2026-256`、
`REGRESS-261209-858d97c5`）或括号缩写（`（256）`、`（858d97c5）`），新旧编号都
认。千份级清单目录先按 `id:` 行精确命中预筛（编号对不上的清单不解析）再解析
——通途 1436 份实测：全量解析 2.15 秒、预筛 0.02 秒。

**限制与口径**。清单与代码不在同一个仓的嵌套布局（治理层在父目录）下，done
清单的收尾提交不能借号——清单文件不在提交所在的仓里，条件③无从满足，直接走
出路 2 或 3。同一 id 出现在两份清单文件里时按文件名序先到先判，全 ID 也分不开
（复审实测：同缩写清单的全 ID 完全相同）。借号放行不重复盖章：归因清单已是
done 时 `update_frontmatter` 不再重写它（记 `done_not_restamped`），清单文件
保持提交时的样子——但 v1.95.0 的 skip 闸对借号归因同样生效（返修2）。
