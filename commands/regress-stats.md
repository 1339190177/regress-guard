---
description: 健康报表：门禁拦截/债务/规律命中/僵尸清单/钩子活性一屏读（观测期仪表盘，只读不改）
allowed-tools: Read, Bash
---

# /regress-stats — 健康报表

一屏读完治理实况。**只读**——本命令不改任何状态，全部数据来自既有产物。
观测期仪表盘（病例：v1.26.1 审计时手工统计部署差异，本命令是那次需求现场的工具化）。

## 执行（既有 CLI，零新采集）

```bash
# 0. 门禁盖章率（批231，首行）：done 里多少是门禁跑过测试后盖的章、放行里
#    多少真跑过测试——自称 done 在这一行一眼可见（真实项目标本：工作区根
#    done 693 份仅 7 份门禁盖章、放行 595 次真跑 0 次）。低=门禁在这个项目
#    没在验东西：看「未跑测试」的分桶定下一步
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress stamp

# 1. 提交观测：通过/绕门禁/覆盖率/技术债
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress summary

# 2. 考古地层：跨会话重复失败（稳定经验候选）
python3 "<插件路径>/hooks/scripts/lib/journal.py" . digest

# 3. 规律账本：固化候选 🦴 / 降级候选 🍂
python3 "<插件路径>/hooks/scripts/lib/rules_ledger.py" . health

# 4. 钩子活性（链外看门狗；P1#14 双路径：用户级装机在 regress-guard-docs，插件模式在插件根）
{ python3 ~/.zcode/regress-guard-docs/check_docs.py 2>/dev/null || python3 "<插件路径>/scripts/check_docs.py"; } 2>&1 | grep -E "config.file.invalid|空 matcher" || echo "钩子链健康"

# 5. 机器事实卡：条数/最老/陈旧（机制存活判据：长期零新增=死重可退场）
python3 "<插件路径>/hooks/scripts/lib/facts.py" health

# 6. 僵尸清单：planning/verifying 搁置 >30 天（哨兵口径）
grep -l "status: planning\|status: verifying" .regress/manifests/*.md 2>/dev/null | while read f; do
  age=$(( ( $(date +%s) - $(stat -c %Y "$f") ) / 86400 ))
  [ $age -gt 30 ] && echo "⏰ $(basename $f) 已搁置 ${age} 天"
done; true

# 7. 推送闭环（v1.34）：送达率/待决未决/误报率与 95% 区间/未请求/过期——告警从广播到可度量可校准
#    （批241：未请求的、过期的、机器自动回流的不进误报率的分母；「⚠️ 盲区」一行出现时跑第 18 步）
python3 "<插件路径>/hooks/scripts/lib/notify.py" stats

# 8. 待决裁决（批241）：人类在对话里回「有用/误报/忽略」可带待决号，入口钩子直接回流；
#    这里只看还在等裁决的（没被抽中请求的不在内）。感官终验回「V3 通过 / V3 不通过」同样入档
python3 "<插件路径>/hooks/scripts/lib/pending.py" list --pending

# 9. 块消息有效性（v1.47 影子采集，GEPA 评分环）：拦截消息即提示词——
# 同清单同原因反复被拦=消息没教会 agent；🚨 无效候选（≥3 且跨会话/跨 7 天，
# 分母恒带）值得改写消息文案；⚠️ repeat 是告警级观察
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress nudge

# 10. 顾问采纳率（v1.49，给裁判装评分器）：adopted+partial 计入采纳；
# 低采纳率=顾问意见不合用，校准咨询姿势（finish 代谢位落 advisor_adoption 事件）
python3 "<插件路径>/hooks/scripts/lib/journal.py" . adoption

# 11. 召回有效性（v1.58，事件序代理·弱证据只排序）：rule_recall 后同清单
# 直接放行=干净解决；间有拦截=带干预解决（单列不加总）；未决。扩召回接线看这里
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress recall

# 12. 拦截热力图（v1.62）：commit_blocked 按 reason 聚合频次——高频原因
# 就是下一个该接召回的拦截点（v1.54 只挂3点，扩点看这里的数据）
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress heatmap

# 13. 令牌账本（批235）：执行阀令牌用了几次、解锁了什么、多少次本不必带
#     ——「禁止习惯性携带」有没有人遵守看这一行
python3 "<插件路径>/hooks/scripts/lib/journal.py" . valve

# 14. bypass 窗口台账（批236）：开了几个窗、几个冷开、几个写了原因、几个
#     到期未还账——代理还账（其后同会话有一次过门禁的提交）与显式确认分开报
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress bypass

# 15. 信号账本（批238/239）：逐门禁开火数与基率、零火与退役候选、休眠与静音状态、逐提示命中率
#     ——「有哪些信号在响、响了多少次」先可见，衰减才有读数（标本：27 条拦截
#     原因里 6 条全机零火、0 条退役；入口提示 4 条需求 4 次触发却拿不出基率）
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress signals

# 16. 每单摩擦（批238）：首次放行前拦截次数分布、零拦截首过率、三类拦截占比
#     ——形式与卫生类占比高说明该做前馈（机器补写），不是继续靠拦
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress friction

# 17. 回路闭合（批240）：最近 20 次放行里多少真跑过测试——盖章率答「历史上有没有
#     空转」，这一行答「现在有没有在验」（标本：真实项目 T 根 594 次零测试放行，
#     一个多月没人发现）。样本不足时不下结论，不等于开路
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress loophealth

# 18. 待决台账的盲区审计与过期清理（批241）：没被抽中请求裁决的记录里随机挑五条给人看
#     （按周为种子，同一周是同一批）；被请求超过 30 天没人裁的记为过期（第四种结局，不进有用
#     也不进误报；旧口径的存量不带 --include-legacy 不动）。抽样只降低打扰不降低盲区——
#     形式与卫生类恰是误报高发区，这一步是给被静默的那部分留的眼睛
python3 "<插件路径>/hooks/scripts/lib/pending.py" audit --k 5
python3 "<插件路径>/hooks/scripts/lib/pending.py" expire
#     读数里「另有 N 条是 held-out 场景泄漏的测试垃圾」：那些不是人欠的账（批241 堵住了
#     泄漏）。要清掉显式跑下面这条——台账只增，批量改写历史记录应当是人点头的动作
python3 "<插件路径>/hooks/scripts/lib/pending.py" purge

# 19. 字段衰变报告（批242）：清单的每个字段与模板小节填了多少，覆盖率低于一成标冷；
#     回执点名缺件之后同一清单仍被门禁以同类原因拦下的次数也在这一行（回执有没有被消费）。
#     只出读数——从模板里删字段是不可逆的决定，等报告在多个项目上跑过再裁
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress fields

# 20. 母计划汇总（批245）：带父链接的清单按母计划归类，各状态的数量；没有父链接的
#     独立清单如实计数。parent 是可选字段——清单是工单级合同，这一步回答
#     「母计划下面有几张单、各走到哪」
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress planboard

# 21. AI 续作友好度·实测（批249）：五类读数——验证回路 / 协调热点（被多张清单同时
#     声明的文件）/ 治理错配（bypass 理由分桶）/ 知识层预算 / 可读预算，加阳性对照
#     （哪些拦截原因修掉之后再没开火、哪些仍复发）。全部由既有记录派生，不出总分、不拦；
#     读数只是入口，每一类的「↳ 路由」指向该去的物化位
python3 "<插件路径>/hooks/scripts/lib/history.py" .regress aifriendly 30
```

## 输出格式

```
📊 regress-guard 健康报表 · <项目名>
  门禁：<n_pass> 过 / <n_outside> 绕行（IDE 直提）/ 债 <debt> 笔
  地层：<n_events> 事件 / 跨会话重复失败 <n_sig> 个签名
  规律：<n_rules> 条（🦴 固化候选 <a> / 🍂 降级候选 <b>）
  事实卡：<n_facts> 条机器事实 / 最老 <age> 天 / 🍂 <n_stale> 条未刷新
  钩子：健康 | ⚠️ <看门狗告警>
  僵尸：<无 | ⏰ 清单×n>
  盖章：门禁盖章 <h>/<done>（<pct>%）｜放行真跑测试 <r>/<n>（<pct>%）｜自称 <self>｜未跑 <unverified>
  令牌：<total> 次（必要 <needed> / 习惯性携带 <habitual>）
  bypass：<windows> 个窗（冷开 <cold>%｜写了原因 <why>%｜到期未还账 <unpaid>）
  信号：门禁评估 <n> 次｜开过火 <f> 种 / 零火 <z> 种｜退役候选 <c> 种｜入口提示短输入命中最高：<hint> <p>%
  摩擦：零拦截首过率 <fp>%｜拦截构成 形式 <f>% / 卫生 <h>% / 实质 <s>%
  回路：闭合 | ⚠️ 开路（最近 <n> 次放行里真跑 <r> 次，没跑的原因：<bucket>）| 样本不足
  母计划：<n> 份清单｜带父链接 <p> 份｜独立清单 <u> 份
  友好：回路 <闭合|开路>｜走窗提交 <a>/<b>｜协调热点 <n> 个｜bypass 理由 <分桶或无窗>｜边界拦截 <n> 次（<类别>）·豁免 <m>｜账本 <KB>｜仍复发 <n> 种拦截
```

## 解读要点

- **盖章率低** → 门禁在这个项目没在验东西。看「未跑测试」的分桶定下一步：
  `no_active_manifest`=提交时没有活跃清单（提交前没走 plan/quick）；
  `quick_no_runner_exempt` 或曾被 no_test_runner 拦=探测不到运行器——接
  `test_runner.cmd`（显式声明测试命令）
- **绕行率持续高** → 门禁采用率问题（IDE/终端直提），不是测试问题——先解决提交习惯
- **债不还** → 赦免权闭环失效的前兆（PHILOSOPHY §11）
- **规律只涨不落** → 该跑 learn 并修剪降级候选（熵增警戒）
- **事实卡长期零新增** → 机制死重，摘掉 finish 的机器级分支即退场（机制也要代谢）
- **形式与卫生类占拦截的大头** → 该做前馈（机器补写），不是继续加拦截；逐条看
  `history.py .regress gates` 的拦什么与逃生口
- **退役候选非空** → 这些规则在本项目零火且观测窗已过退役期；动作归衰减律，
  先看它们在别的项目是否也零火再下结论
- **某条入口提示的命中率接近 100%** → 常响即噪声（基率接近 1 的告警信息量为零），
  该收窄它的触发条件
- **零火不等于没用** → 恒被满足的约束也不开火；分不清「缺陷绝迹」还是「探测器盲」，
  靠攻击回放基准与 held-out 束去激励它
- **门禁休眠非空** → 这些形式或卫生类规则在本项目零火到期。影子模式只是标记；
  想让它们真的不拦第一次，`signals.gate_dormancy: "on"`——无人值守的 worker 会得到
  一次免费通过，开了之后看 `gate_woken` 事件
- **已静音的入口提示** → 常响被判为噪声；命中率回落后自动恢复，不用手动解除
- **带父链接的为零而你正在推进一个多单的大计划** → 这些清单建的时候没填 parent；新建的填上即可。
  独立清单占多数是正常的（清单是工单级合同，多数是独立小批）；汇总不替旧清单猜父引用
- **协调热点非空** → 这些文件被多张清单同时声明，是并行会话的撞车点。人人加行的中央注册表
  改分区式登记（每特性一文件）；序号类产物用时间戳命名，不用递增整数
- **bypass 理由里共享冲突、让号占大头** → 摩擦来自项目的形状，不是 agent 不守规矩——路由到
  设计取舍，不是加拦截
- **bypass 理由里收口后、残留清单、done 后返修、人类临时令占大头** → 清单之外的时刻没有
  机器位（v2.8.48 批251）：留存取证写被忽略目录已不进边界，返修用 `plan_approve --reopen`；
  PR 并入即收口清单是流程位，归项目方
- **边界拦截里「无单」占大头** → 上一单收口后还在改已跟踪文件：返修走 `--reopen`，新任务先
  /regress-plan。窗口内写「无记录」只说明 v2.8.48 之前守卫不入地层，不等于没拦过
- **豁免放行多** → 那些本该又是一个个 bypass 窗（写被忽略的取证目录），已被接住；类别与
  被拦最多的目标看 `history.py .regress aifriendly` 的 S3 段
- **decisions.md 标「读不完」** → 刻录没有派生索引，失忆读者读不完等于没刻：让 /regress-learn
  的规律块与模块卡承担入口
- **「仍复发」里的拦截原因** → 修过或立过规矩还在开火，那是下一次物化的候选（文字 → lint 或
  守卫测试 → 改形）；「已静默」只说明近若干次评估没再因它被拦，样本量看「其后 N 次评估」
- **友好度末行「未测量 ≠ 良好」** → 测试回路耗时、入口文档内容、代码健康本读数都不测，
  别把这份读数当总分
- 全部为零 → 项目刚开始或钩子长期静默——用第 4 项确认链活性
