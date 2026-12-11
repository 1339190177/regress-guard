# regress-guard

> AI 辅助开发的测试回归卡点 + 反脆弱控制体（四公理架构，版本见 plugin.json）
>
> **先读思想**：[docs/PHILOSOPHY.md](docs/PHILOSOPHY.md)——设计哲学与它们背后的真实教训（条数由机器派生，不手写）。功能会过时，思想不会。

## 安装（三轨）

**官方市场轨（推荐）**：ZCode 插件市场搜索 regress-guard 一键安装
（官方市场收录后可用；市场安装即含全部钩子，无需 install.sh）。

## 安装（另两轨）

**插件轨（推荐，实验路径）**：本仓已是 marketplace 就绪形态（根目录
`marketplace.json` + `hooks/hooks.json` 全 `${ZCODE_PLUGIN_ROOT}` 相对化）。
在 ZCode 设置 → 插件市场添加个人来源 `github:1339190177/regress-guard`，
安装 regress-guard——钩子经宿主运行时合并自动生效，可随插件开关启停与升级
（git pin 自带完整性校验）。自检脚本已适配双轨（版本面：.source 戳或已装 plugin.json 任一形态）。

**开发轨（现行）**：克隆本仓后 `python3 install.py`（Windows：`python install.py`；POSIX 亦可 `bash install.sh`；或对 AI 说 `/regress-install`）
——脚本拷贝钩子到 `~/.zcode/regress-guard-hooks` 并写用户级注册，附带三查自检。
钩子每次调用都从磁盘重读，装进去的就是全机会话立刻在跑的代码——所以装机面
（hooks / templates / commands / 手册两份 / plugin.json）有未提交改动时安装器**拒装并列出文件**：先提交（门禁会跑测试），或 `--allow-dirty` 显式承担；`.source` 记源码提交号与脏文件，会话启动自愈也不从脏源码树自动升级。`python3 install.py --help` 只打印用法。
两轨只取其一，同装会双份钩子。

## 五分钟上手

1. **环境**：ZCode 客户端（hooks/commands 机制）+ Python 3.10+ + Node
   （支持矩阵·批191 声明：**Linux 与 Windows 10+ 为 CI 实证平台**
   （ubuntu/windows × 3.10/3.12 四腿 matrix，见
   `.github/workflows/ci.yml`）；v2.8.0 起钩子链全部经 `node launcher.js`
   路由（零 python3 命令依赖——Windows 只装 python.exe/py.exe）、安装器
   Python 原生化（`python install.py`）、cp936 编码根治；建议 Git for
   Windows（git 本是硬前置，其自带 bash 亦服务清单 verify 命令）；macOS
   预期兼容未实证。运行时零三方依赖；发布物带 git tag（里程碑自 v2.0.0
   起留痕，远端 tag 自 v2.1.0 前向））
2. **安装**：`python3 install.py`（Windows：`python install.py`；POSIX
   亦可 `bash install.sh` 薄委托，或对 AI 说 `/regress-install`）
3. **接入项目**：任意项目里对 AI 说 `/regress-init`
4. **日常**：说需求 → AI 出计划卡片 → 你「批准/修改/取消」→ 开工；
   提交时 hook 自动跑测试拦问题；卡住看项目里的 `.regress/README.md`

- 人类使用手册：[docs/小白指南.md](docs/小白指南.md)——你只需要会说三类话
- 完整工作流：[docs/WORKFLOW.md](docs/WORKFLOW.md)
- 健康检查：`bash validate.sh`（应 5/5）· 单元测试：`python3 -m pytest tests/ -q`（应全绿）· 零依赖路径全量：`python3 scripts/zero_dep_check.py`（应全绿）

## 与 ZCode 原生能力的关系（分层，不重复）

本插件遵循第一原则"不做 ZCode 已有的，只做增强层"——原生能力是战友不是对手：

| ZCode 原生 | 本插件的关系 | 分层逻辑 |
|---|---|---|
| 计划模式（EnterPlanMode） | **互补** | 宿主计划模式管**会话权限**（只读探索，批准后放开工具）；本插件 planning 状态管**产物生命周期**（清单未批准，边界守卫拦编辑、批准落 approved.at、临行进否决窗）。一个绑会话、一个绑清单，可叠加：计划阶段建议在宿主计划模式下探索 |
| 智能体（Agent 工具） | **复用** | /regress-plan 步骤 3 的 A/B/C 并行分析（需求理解/改动点/影响面）就是直接委派宿主智能体 |
| TodoWrite | **分层** | 会话内待办（易失）vs 清单 manifest（跨会话、门禁绑定） |
| hooks 事件系统 | **复用** | 全部强制力（11 个注册）骑在宿主 PreToolUse/PostToolUse/Stop/SessionStart 事件上——"外挂宪法"的字面含义 |
| skills / MCP | **复用** | second-opinion 技能、advisor MCP；verify 报告可接 document-skills，GUI 回归可接 browser-use |

## 可选：第二意见顾问生态

部分注入文本会建议调用 `mcp__advisor__consult`（外部第二意见工具）——这是**可选生态**：

- **未安装顾问**：AI 收到降级提示（自行判断并标注「未获第二意见」），全部核心门禁不受影响
- **一票关闭**：`REGRESS_AUTO_CONSULT=off`
- 设计哲学：顾问有一票否决权、无一票批准权（见 `commands/regress-plan.md` 步骤 5a）——
  意见只注入文本、永不执行

## 误报口径与公开基准

误报口径 **human-only**：拦截是否有用由**人事后裁决**（useful / false_positive /
ignored），AI 无投票权——门禁数字不自己给自己打分，比厂商自报口径严。
本仓测试内容本就公开，[benchmarks/](benchmarks/) 基准集是对既有攻击回放用例的
策展，**非新披露**。方法论、实测数字与引用格式见
[benchmarks/README.md](benchmarks/README.md)。

## 四公理架构（v1.8：基于脆弱性前置的分布式认知控制论）

| 公理 | 机制 | 强制力 |
|------|------|--------|
| **一·脆弱性前置** | 清单 `fragile_points` 挂牌（open/locked/flagged）；verify 命令拿证据；环境指纹 env.lock.json 漂移检测 | open 状态 **hook 阻断提交** |
| **二·认知物质化** | 决策链写 `.regress/decisions.md`；文件指纹（mtime+size）——读后被外部改过禁止盲改 | 指纹不匹配 **hook 阻断修改** |
| **三·考古持久化** | 失败/风险动作/用户纠正自动埋入 `.regress/journal/`（append-only，随 git 入库）；/regress-learn 挖跨会话重复失败 | 自动、无感、不可关闭（REGRESS_JOURNAL=off 除外） |
| **四·建议执行分离** | 执行阀：mkfs/dd if=/force push/DROP/TRUNCATE/chmod -R 777/项目外 rm -rf 需显式令牌；顾问意见只注入文本、永不执行 | 无令牌 **hook 阻断**（令牌 `REGRESS_CONFIRM=YES`） |

一句话：不要指望变聪明，要指望变死板——灰尘对得上（指纹）、失败刻在石头上（地层）、拆弹要输密码（令牌）、未挂牌的脆弱点不许出门（V 门禁）。

## 核心能力

| 能力 | 实现方式 | 什么时候触发 |
|------|---------|------------|
| **commit 门禁** | hook 自跑测试，exit 2 阻断 | git commit 时 |
| **F3 追踪** | git diff 对比清单 | /regress-track |
| **先读后改** | hook 阻断（ratio=2）+ 文件指纹复核 | Edit/Write 时 |
| **pre-mortem** | Stop hook 生成提醒（提醒级——ZCode 下提醒级文本不进入下一轮，见 WORKFLOW「Stop 续行」节） | 改≥3 文件时 |
| **轮末续行** | 未处置的用户纠正、急性失败风暴两类检查以退出码 2 请求宿主让模型再跑一轮；同一事由每会话最多 2 次、间隔 10 分钟；`stop_continue.enabled=false` 可关 | 轮末存在未处置纠正或失败风暴时（v2.8.27；dsh 走 steer） |
| **子代理派发口** | PreToolUse(Agent\|Task) 给每个子代理的 prompt 注入派发纪律与当前活跃清单的边界和归属，逐次入账；可选硬拒绝（缺省关）。子代理内部的工具调用不过任何钩子——注入是劝导，集成态由主会话门禁兜底 | 派发子代理时（v2.8.29；新会话起生效） |
| **自愈+升级** | SessionStart hook | ZCode 启动时 |
| **需求入口检查** | UserPromptSubmit hook | 用户输入时 |
| **提交观测** | git post-commit 钩子（静默/自禁用/monorepo 感知） | 任何来源的提交，含 IDE/终端 |
| **覆盖率信号** | jest --coverage 自动采集 | 每次门禁测试 |
| **经验注入** | 启动时摘要注入（防重复门） | 项目规律变化时 |
| **执行阀** | PreToolUse(Bash) 令牌制；令牌只在命令词位置才算，每次凭令牌放行入账（解锁了哪些类别 / 是否本不必带）并当场回执；工作树级不可逆按仓库状态拦（有未提交改动时的 reset --hard 与整树 checkout、有未跟踪文件时的 clean -f、任何时候的 stash drop 与远程脚本直接执行）；人可在自己的终端为一条命令登记 30 分钟单次授权，代理自授权被拒 | 不可逆命令时 |
| **赦免窗台账** | `/regress-bypass` 走脚本开窗：每个窗口有窗口号、原因、会话、开窗前是否被拦过；还账状态由 history 重放推导（门禁代理与显式确认分开计）；到期未还账的窗口轮末点名 | 紧急绕过时 |
| **定时任务变更入账** | 定时任务的创建 / 修改 / 删除落 `cron_change`（标题、cron 表达式、prompt 长度与指纹，不落全文）；入口的约束化石同会话同文本只记一次，摘录里的地址打码 | 新会话起，调用定时任务工具时 |
| **信号账本** | 提交门禁的每条拦截原因登记类别、拦什么、逃生口与标本（契约测试双向对账）；入口钩子按天记每条提示的命中与展示次数（只存数不存文本，按输入长短分层）；`history.py signals` 出逐门禁基率与零火，`friction` 出每单摩擦 | `/regress-stats` 第 15、16 步 |
| **衰减律** | 读数产生动作且可逆：形式与卫生类门禁规则在本项目 180 天零火可休眠（默认影子模式只标记；开启后放行一次即唤醒并通知）；入口提示在短输入上的命中率置信下界过半则静音、回落自动恢复、期间照常计数；入口三类提示只看用户自己的话，分析与提问类输入不再触发；纠正探针只看本会话且去重 | 默认开启；`signals.decay` 可一键关 |
| **传感器标定** | 回路闭合读数（最近 20 次放行里多少真跑过测试；开路时开会话点名）；红证配对工具（新增测试逐条对比改动前后的代码，旧代码在无网络沙箱里跑；标出两组都绿却无断言的空测试嫌疑） | `/regress-stats` 第 17 步；接入时跑一次、情形出现时抽查 |
| **人的输入通道** | 裁决请求分层（安全类拦截必问、形式与卫生类两成抽样；任何记录可带号事后申诉；未请求多而申诉为零提示盲区，审计动词按周随机抽样）；对话里回「误报 #12」直接回流、回「V3 通过」落感官读数；被请求 30 天未裁记过期（第四种结局）；误报率带 95% 区间；门禁要求感官化石写明通过；临行只认枚举内的无异议 | 默认开启；`notify.verdict_sample_rate` 可调 |
| **准入回执与字段报告** | 批准与临行的回执逐条列出 AI 替人做的决定（未记录与零自决分开）、当场点名判据缺验命令、全貌缺行、边界为空（与门禁同一套判据，只报不拦）、按改动面召回地层规律；`history.py fields` 报每个字段与小节的覆盖率（低于一成标冷）与回执点名后仍被拦的次数 | 批准与临行时；`/regress-stats` 第 19 步 |
| **形式补写与诊断** | `history.py commitmsg` 按进行中的清单与测试缓存拼提交信息（没有实测结果不编数字）；失败事件带脱敏的错误摘录（提到凭据的整条不进地层）；地层事件名必须是标识符形态，野生的带标记并列出分布；修 bug 而暂存里没有测试文件时提示并留痕，不拦 | `/regress-finish` 提交前；失败与写入时自动 |
| **计划链接与派发交接** | 清单可选填 parent（母计划引用）；`history.py planboard` 按母计划汇总清单数与各状态，没有父链接的如实计为独立清单。派发时把任务说明提到的文件所属的进行中清单的验收行（至多三条，写明是边界不是任务目标）注入子代理的任务说明，整段封顶；没有可用判据就不注入。`docs/loops.md` 一页回路清单，逐条标明正负反馈与饱和 | `/regress-stats` 第 20 步；派发子代理时 |
| **门禁的视力** | 嵌套布局下提交所在仓恒并入暂存清单（按钩子载荷的工作目录取 git 顶层，含命令里的 cd 段），清单声明带仓前缀的按提交仓归一后比对——此前带仓前缀写法的清单下暂存清单恒空，清单外文件可被悄悄提交；越界检查、跨会话冲突、修 bug 提示立即生效，held-out 触发与增量映射先影子记录（`gate_vision.enforce` 放开）；活跃清单的 YAML 语法错误由门禁阻断并报行列（已收尾的不管），准入回执先点到；零依赖环境的手写解析器并回折行、不再截坏复验命令 | 提交时；批准与临行时的回执 |
| **守卫 fail-closed（宿主层）** | 提交门禁 / 边界守卫 / 执行阀的钩子条目带 `onError:"deny"`；安装后自检第五查对账 | 钩子超时或起不来时——拦而不放；新会话起生效 |
| **装机来源追踪** | 装机面（hooks / templates / commands / 手册 / plugin.json）有未提交改动时真机装机拒装并列出文件（`--allow-dirty` 显式承担）；`.source` 记源码提交号与脏文件；会话启动自愈不从脏源码树自动升级 | 手动装机与会话启动时 |
| **开发边界守卫** | PreToolUse(Edit/Write) 事前拦截越界编辑；track 回写即扩界 | 活跃清单存在时 |
| **计划审批落产物** | planning 清单边界内拦编辑；plan_approve.py 转写 approved.{at,note} + base_head 漂移检查；人类可直接填 approved.at（产物直通） | /regress-plan 步骤 5 |
| **现场重建** | /regress-resume 从 .regress/ 产物层单侧重建工作现场（不依赖对话） | 断点续作时 |
| **受阻一等状态** | plan_approve.py --block 四问落产物（阻塞/已试/为何不能绕/需要人类什么）；受阻期间边界守卫拦编辑；--unblock 解阻 | 实施卡住时 |
| **假设失效化石** | 推测被实测证伪→追加 was→reality→evidence + journal add assumption_broken | verify 证伪假设时 |
| **假设账本（软引导）** | 排障任务先检验后动手：假设/检验命令/结果/裁决四列落清单正文；第一嫌疑人=自己最近的 diff；失败即证伪不叠层；宣称跟着证据走（不说"根治"只说"缓解待验证"）。病例：REGRESS-005 三轮防御 6+ 轮部署，真凶是自己上一轮的参数 | /regress-plan 步骤 2e · 排障时 |
| **项目禁改区** | config boundary.forbidden 冻结区通配——与任务无关任何状态都拦；逃生口统一 /regress-bypass（赦后记债） | 编辑冻结区时 |
| **赦免权普适化** | bypass_until 与 commit 门禁同源，边界/提交类流程闸统一认；**不可赦名单两条**：执行阀（物理不可逆，逐次令牌）+ 先读后改（防盲改，读文件成本≈10s，赦它省时间只会引雷） | bypass 有效期内 |
| **解析单一来源** | lib/manifest_fields.py 统一 frontmatter 读取与可编辑性判定；validate 架构守卫保证块正则不出 lib | 维护时 |
| **感官证据（AVS）** | sensory 脆弱点问人只收布尔 → human_check 化石；门禁验化石存在性不复跑感官；拓扑新增 oracle 类（测试替身保真度） | 终验/提交时 |
| **顾问预审·临行** | 计划卡片送顾问预审（一票否决权/无一票批准权）；预授权+无异议 → --provisional 临行进否决窗，哨兵标 🚀 | /regress-plan 步骤 5a |
| **活跃清单哨兵** | SessionStart 注入进行中任务（id/status/open 数/受阻 need）→ 指路 /regress-resume | 每次会话启动 |
| **老项目自动迁移** | SessionStart self_heal 检测 .regress/ 缺零号 README → 从模板幂等补写（永不覆盖定制版） | 每次会话启动 |
| **失忆读者层** | 清单正文写给断上下文的读者：实施顺序一步一响（可观察里程碑）+ 环境准备 + 报错自救（rescue 字段） | /regress-plan 步骤 4.7 |
| **考古地层** | 探测器自动 append 到 journal/ | 每次失败/风险/纠正 |
| **代谢链（规律账本）** | finish 收尾必过沉淀位（有料沉淀无料跳过）；规律记账（再检出=命中）；🍂 半年零命中列降级候选提示人工修剪（永不自动删）；🦴 命中≥3 建议经人批准用 skill-creator 固化为宿主 skill——地层是脂肪，规律是肌肉，skill 是骨骼 | /regress-finish · /regress-learn |
| **需求判据层（软引导）** | 验收标准节（判据/证据/状态——"根治/更好"类词必须挂判据，非功能底线需求阶段定型）+ 设计备选卡（没有备选=没想过）；未门禁化——误用病例出现再议 | /regress-plan 4.8 · verify |
| **产品适定性层（软引导）** | 产品上下文卡（用户/价值观人类填，行业惯例顾问 scout 起草，永不删人类段）+ 草图先行（用户可见功能卡片必备「所见」，否决在草图不在实现后）+ design_rejected 学费化石+ 预审第四问必带搜索（scout 不可用则标注，不以无搜索充数） | /regress-plan 2a·5a · learn |

## 多宿主与机器生态（v2.4+）

上表是单会话内的治理链；v2.4 起插件长出第二条腿——**多宿主与机器自治面**
（本节详述中文版定位；英文 README 保持短脸面只列要点）：

| 能力族 | 实现方式 | 自哪个版本 |
|--------|---------|-----------|
| **dsh 双宿主** | DeepSeek dsh 桌面版原生插件轨道（五拦截点：pre/post-execute+session-start+pre-step+turn-stopping）；web/headless/superagent 三 profile；桥兼容 `--mode bridge`（[docs/dsh-support.md](docs/dsh-support.md)） | v2.4.0（批166）起，v2.6.0 默认原生 |
| **PR 机械评审** | pr_gate：90 秒 systemd 兜底扫描+事件驱动，mergeable 三态、冲突自处理引擎（单槽串行+熔断 agent 接力）、同因重评幂等闸、升级评论附判据教学（[docs/pr-auto-review.md](docs/pr-auto-review.md)） | v2.6.x 起，批184/207/214/220 递进 |
| **效果跟踪与服务活性** | effect_track：容器清理/磁盘压力 GC（超阈回收终态无主树，ui-evidence 归档校验）/首过率与新会话摩擦遥测；stuck_watch：卡滞三态+服务活性双信号（lock 目录 mtime OR /proc 精确边界），活→停跃迁一次性告警 | 批208-221 渐进 |
| **会话身份层** | session_relay 会话身份中继（钩子侧盖章/agent 侧读）；my_sids 身份集合=env∪新鲜 relay（双 id 工件根治——长对话续接换平台号而 shell env 停旧号不再自拦）；清单 lease 租约跨会话协作；双清单并存归因引擎（交集评分+全序决胜） | 批211-218 |
| **Windows 对称与编码** | PowerShell 三方言递归删目标判定（与 POSIX rm -rf 对称——外部用户三轮反馈标本）；PYTHONUTF8 进程级+父进程九调用位显式 encoding+AST ratchet 测试（subprocess text 缺 encoding 当场红） | 批195/206 |

## 命令

| 命令 | 作用 |
|------|------|
| `/regress-install` / `uninstall` / `update` | 安装/卸载/升级 |
| `/regress-init` | 初始化项目 .regress/ |
| `/regress-plan` | 需求解析 + 改动清单 |
| `/regress-track` | 发现 F3 + 回写 |
| `/regress-verify` | 跑测试 |
| `/regress-quick` | 快速模式 |
| `/regress-bypass` | 紧急绕过 |
| `/regress-learn` | 分析历史 + 框架规则 → 写入 AGENTS.md |
| `/regress-trace` | 交付链视图（意图→过程→产出） |
| `/regress-resume` | 断点续作：产物层单侧重建现场 |
| `/regress-finish` | 收尾流水线：track→verify→状态推进→报告 |
| `/regress-evolve` | 查社区 → 适配 → 沉淀到知识库 |

## 三种工作密度

| 模式 | 步骤 | 适用 |
|------|------|------|
| full | 说需求→批准卡片→实施→finish→commit（门禁发 done） | 团队/大需求 |
| fast | 改代码→quick→commit | 个人/小改动 |
| bypass | bypass→commit | 紧急 hotfix |

## 配置

`.regress/config.json`：
```json
{"strict": true, "read_before_edit_ratio": 2}
```

门禁认不出项目的测试时（拦截消息会明说），显式声明测试命令——`cwd` 相对项目根，可省：
```json
{"test_runner": {"cmd": "pnpm test", "cwd": "device-access-platform"}}
```

## 安装架构

代码全局装一次（`~/.zcode/`），数据各项目独立（`项目/.regress/`）。

详见 [小白指南](docs/小白指南.md) · [WORKFLOW](docs/WORKFLOW.md)

<!-- generated: reference start · 本区由 scripts/gen_reference.py 生成，勿手改 -->

**实况（由 gen_reference.py 生成，勿手改本区）**

- 命令：16 个 · hook 注册：12 个事件条目 · 测试函数：1520 个

| 命令 | 说明 |
|---|---|
| `/regress-bypass` | 紧急绕过回归卡点（限时窗口 + 开窗记录 + 还账台账），用于 hotfix 等紧急场景 |
| `/regress-characterize` | 特征测试生成：改无测试老代码前先钉住现状行为（golden master——探针真跑取真值，不猜输出） |
| `/regress-evolve` | 遇到难点时查社区经验→适配项目→沉淀为知识库（不再重复查） |
| `/regress-finish` | 收尾流水线：track 回写 → verify 全证据 → 代谢沉淀 → 状态推进 → 汇总报告（一条命令走完收尾，人只出现在决策点） |
| `/regress-init` | 初始化项目的 .regress/ 数据目录（代码已在全局级安装，这里只建数据） |
| `/regress-install` | 一键安装 regress-guard 到用户级（零配置，装一次全局生效） |
| `/regress-learn` | 分析历史+检测框架规则，输出项目洞察，写入 AGENTS.md |
| `/regress-plan` | 需求→解析→消歧→改动清单。AI 先补全上下文再动手（不问能推断的，只问关键分歧） |
| `/regress-quick` | 快速模式——机器判据达标的小改动专用（合并 plan+track 一步到位） |
| `/regress-resume` | 从 .regress/ 产物层单侧重建工作现场（断点续作，不依赖对话历史） |
| `/regress-stats` | 健康报表：门禁拦截/债务/规律命中/僵尸清单/钩子活性一屏读（观测期仪表盘，只读不改） |
| `/regress-trace` | 查看交付链：需求→会话→事件→提交 的可追溯视图（文本版 Inspector） |
| `/regress-track` | 对比 git diff 发现 F3 并直接回写（AI 完成修改后自动执行，不需用户手动触发） |
| `/regress-uninstall` | 卸载 regress-guard（清理用户级配置 + hook + 命令） |
| `/regress-update` | 检查并更新 regress-guard 到最新版（手动触发；SessionStart 也会自动检测） |
| `/regress-verify` | 跑测试预览结果（提交时 hook 也会自动跑；测试失败 AI 应自行修复重跑） |

<!-- generated: reference end -->

## 副作用声明（透明度契约）

- **执行**：全部钩子为本机 Python 3.10+ 进程（无预编译二进制、无混淆源码）
- **写文件**：项目内 `.regress/`（清单/历史/台账/考古地层）与 `~/.zcode/regress-guard-hooks`（安装副本）
- **命令执行**：仅两类——门禁自跑项目测试运行器（pytest/jest/maven/gradle/go 自动探测）；
  通知通道命令（**仅人工授信项目可配**，未受信一律回退机器级，克隆仓库注入面封堵）
- **网络**：默认零外发。可选拦截通知（企业微信自建应用）——凭据须人工授信且 API 域
  钉官方域；无 MCP、无遥测上传、无第三方分析
- **Hook 面**：PreToolUse（提交门禁/边界守卫/执行阀）、PostToolUse（清单回写桥）、
  UserPromptSubmit（治理上下文）、SessionStart（自愈）、Stop（轮末警示）；
  守卫类条目带 `onError:"deny"`（v2.8.26）——钩子超时或起不来时拦而不放，
  运行中的会话沿用启动时的配置，重装后新会话生效
- **常驻定时器（可选组件，v2.6+ 生态）**：PR 评审（pr-gate，90 秒兜底扫描）、
  效果跟踪（effect_track）、服务活性（stuck-watch）、提案扫描（proposal-sweep）
  四个 systemd **用户级**单元——仅在你显式启用对应生态（PR 评审/效果跟踪）时
  安装，全部 `systemctl --user disable --now <单元>` 可停、`~/.config/systemd/user/`
  可查，不碰系统级
- **逃生**：`/regress-bypass N` 分钟级限时赦免（留债审计）；各特性独立 env 开关
