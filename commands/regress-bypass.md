---
description: 紧急绕过回归卡点（限时窗口 + 开窗记录 + 还账台账），用于 hotfix 等紧急场景
argument-hint: <minutes> [原因]
allowed-tools: Bash, Read
---

# /regress-bypass — 紧急绕过

**仅用于紧急 hotfix 场景。** 开一个限时赦免窗：期间 commit 不被 hook 阻断，
边界守卫同时赦免。窗口有身份、有来历、有下文——为什么开、开了多久、后来
还了没有，都查得到。

## 使用场景

- 生产环境紧急 hotfix
- 测试环境快速验证（非正式提交）
- 演示/原型阶段

## 使用方式

参数 `$1` 是绕过时长（分钟，1–120，默认 10）；其后的文字是原因：

```
/regress-bypass 10 生产热修：支付回调超时
/regress-bypass 30
```

## 执行

用脚本开窗，**不要手改 config.json**——手改的窗没有记录，还账台账里查不到：

```bash
python3 "<插件路径>/hooks/scripts/lib/bypass.py" . open ${1:-10} --reason "${*:2}"
```

已有窗口在生效时脚本会拒绝并报出那扇窗（要延长：先 `close` 再 `open`）。

## 开窗时记下什么

- 窗口号、时长、到期时刻
- 原因（不写就如实记为空——空着比编一个强，比例本身是个读数）
- 开窗的会话与它当时的活跃清单
- 开窗前 30 分钟本会话被门禁拦了几次（一次没拦就开窗 =「冷开」）

## 还账

窗口内的提交没有过门禁。还账有两条路：

1. **让改动过一次门禁**：窗口到期后的下一次提交照常过门禁，台账自动记为
   「门禁代理」还账——那一次放行的测试跑在含这些改动的树上。这只是代理
   指标，不等于改动被验证过。
2. **显式确认**：`bypass.py . repay <窗口号> --note "PR 门禁跑过 / 人工复核"`。

查账与关窗：

```bash
python3 "<插件路径>/hooks/scripts/lib/bypass.py" . status
python3 "<插件路径>/hooks/scripts/lib/bypass.py" . close
```

已到期未还账的窗口会在轮末被点名；`/regress-stats` 有窗口台账一行。

## 与执行阀的分工（v2.8.41，批244）

- `/regress-bypass` 放开的是**提交门禁**（一段时间内的提交不再做回归校验）。
- **执行阀**管的是不可逆命令，bypass 窗口解不开它（`REGRESS_VALVE=off` 是另一个显式开关）。
  阀现在还认工作树级的不可逆：有未提交改动时的 `git reset --hard` 与整树 checkout/restore、
  有未跟踪文件时的 `git clean -f`、任何时刻的 `git stash drop/clear` 与 `curl 地址 | sh`。
- 要放行其中一条：命令前加令牌 `REGRESS_CONFIRM=YES`，或**请人在自己的终端里**为这一条命令登记
  一次性授权（30 分钟、单次、绑定仓库）：

```bash
python3 <插件路径>/hooks/scripts/execution_valve.py grant '<命令全文>'
```

  授权只能从人的终端登记（要求标准输入或输出是终端）；代理经 Bash 工具运行授权命令会被阀
  直接拒绝，带令牌也一样。授权只认全文、只认同一个仓库；带 cd、管道、命令串接的不接受。

## 审计

窗口内每次放行：`.regress/bypass.log` 追加一行 `<时间> | bypass commit by <用户>`；
history 落 `bypass_used`（带窗口号）。

## 到期自动恢复

bypass 到期后，下一次提交尝试时 hook 自动清除 `bypass_until` 与窗口旁键，
恢复严格模式。无需手动关闭（想提前关用 `close`）。

## 安全提示

```
⚠️  bypass 窗口已开（<窗口号>，<到期时刻> 到期）

此期间的 commit 不会做回归校验，但会记入审计日志。
到期后自动恢复严格模式。

还账：让这些改动过一次门禁，或 bypass.py repay <窗口号> --note 显式确认。
```
