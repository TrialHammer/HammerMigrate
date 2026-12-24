# 迁移操作

先备份所有参与节点和数据库，确定原账号、目标账号及正版绑定策略。分布式模式下只读扫描也会排队，需关闭并重新启动所有参与节点。集中模式下应在网络停服时扫描。

## 预检与排队

```text
/hmigrate dry-run OldName NewName --premium off
/hmigrate status
/hmigrate progress
```

`scan` 与 `dry-run` 都执行只读预检，`--fresh` 强制重新解析 NBT 和区域文件，数据库每次重新查询。审阅当次报告后，用相同参数将 `dry-run` 换为 `queue` 排入正式队列。停止所有写入方并启动参与节点，启动器会重新发现范围、检查锁和端口，再执行迁移。

| 子命令 | 用途与限制 |
| --- | --- |
| `status`、`progress [任务ID]` | 查看队列、错误和进度 |
| `cancel <任务ID>` | 取消未执行任务或已完全恢复的失败任务 |
| `retry <任务ID>` | 为已完全恢复的失败任务建立新任务，重新发现并扫描 |
| `rollback <任务ID>` | 为已完成或待恢复任务安排启动前回退，同一账号按迁移的逆序处理 |

游戏内命令以 `/hmigrate` 开头。命令行使用 `java -jar HammerMigrate.jar --config network.json <子命令>`，集中模式还提供 `discover` 和 `run`。

## 正版身份

`scan`、`dry-run` 和 `queue` 接受 `--premium on` 或 `--premium off`，省略时读取 `premiumDefault`。两种方式都按新用户名计算游戏内离线 UUID。

| 选项 | 处理方式 |
| --- | --- |
| `on` | 查询 Mojang 并精确核对目标名大小写，已有绑定默认须属于同一个正版 UUID。更新支持的 AuthMe 绑定与代理缓存并清除旧会话 |
| `off` | 清除支持记录中的 `premiumUUID`、旧名代理正版缓存和登录会话，保留原密码散列 |

直连 Paper 的正版验证要求 `online-mode=false`、`settings.enablePremium=true`、`Hooks.bungeecord=false` 和 PacketEvents。使用 AuthMeBungee 时还需核对代理的离线 UUID 兼容配置与正版缓存。

经授权转交给另一正版身份时，在 `premiumTransfers` 中明确填写 `old`、`new`、`sourcePremiumUuid` 和 `targetPremiumUuid`，同时指定 `--merge --premium on`。引擎核对原绑定、目标资料和已有归属，完成后移除临时许可。

## 处理目标冲突

目标名或 UUID 已有数据时默认阻止迁移。只有显式指定 `--merge` 才尝试以下合并，未适配冲突仍会阻止执行。

| 数据 | 合并规则 |
| --- | --- |
| 玩家 NBT | 使用旧账号存档，目标存档移入 `plugins/HammerMigrate/retired/<任务ID>/`，物品栏不叠加 |
| 统计、进度、用户名缓存与 AuthMe | 统计与进度保留独有键，同键、缓存和账号冲突优先采用旧值 |
| PlayerPoints | 累加余额，整数溢出时停止 |
| PlayerParticles | 保留组与粒子 UUID 及子表引用，同名目标组改名为 `recovery-target-*` |
| Plan | 保留旧账号内部编号，迁入受支持的会话和时间引用，遇到未知外键停止 |
| LuckPerms | 保留独有节点，权限、上下文和有效期类型相同时采用旧值 |

## 审阅扫描报告

在状态目录查看 `scans/<任务ID>/manifest.json`，正式任务报告位于 `runs/<任务ID>/`。核对 `unresolved`、`errors`、冲突、`skipped` 和 `ignoredScanErrors`。空区域文件会跳过，非空区域解析异常和 SQLite 打开异常可能留下未核验的数据。

| `completion` | 含义 |
| --- | --- |
| `complete` | 结合 `ready=true` 表示已发现范围内完整通过 |
| `with-exclusions` | 存在按策略忽略的异常，仅非严格策略可执行 |
| `blocked` | 范围、约束、身份字段或严格覆盖检查未通过 |

`coverage.accounted` 仅表示发现项都有处理记录，`coverage.complete` 还要求没有遗漏的异常项。示例启用 `requireCompleteCoverage`，省略时默认允许可忽略异常。应对照实际数据源逐项确认扫描边界。

## 扫描配置

引擎检查玩家路径、JSON、YAML、CSV、Properties、TOML、NBT、Anvil 区域与外部区块，以及 SQLite、H2、HyperSQL、MySQL 和 MariaDB。已卸载插件的残留文件仍参与扫描，残留配置不会自动启用对应连接。

| 配置 | 作用 |
| --- | --- |
| `databaseEndpoints`、`embeddedDatabases` | 补充外部连接和嵌入式库参数，凭据可引用 `env:变量名` |
| `discoverRelatedSchemas`、`schemaPatterns` | 控制关联库发现和库名匹配 |
| `ignoredDatabaseEndpoints`、`ignorePaths` | 按主机、端口和库名记录排除原因，按相对路径排除文件或目录。分布式路径以节点名开头 |
| `fieldRules` | 用 `location` 正则完整匹配字段位置，角色可为 `uuid`、`name`、`identity`、`preserve` 或 `unknown` |
| `scanThreads`、`scanMaxPasses` | 每节点文件扫描进程数默认 1，范围 1 至 32。范围变化时默认最多扫描 3 轮 |
| `maxFileMiB` | 单文件上限默认 256 MiB |

## 中断与恢复

分布式启动控制台可直接输入 `help`、`status`、`cancel`、`retry` 或 `rollback`，任务操作需附 ID。控制台还能请求停止运行中的任务，所有节点确认后先恢复已写入的数据。仅在全部启动器停止后，才可用命令行 `cancel <任务ID> --force` 取消中断的分布式只读扫描。

只读扫描失败或 `preflightBlocked=true` 且尚未写入时，报告保留，游戏可继续启动。写入后恢复未完成会阻止启动，需检查 `queue.json` 和任务日志后安排恢复。保留 `plan.json.gz`、`journal.jsonl` 和退役存档，回退遇到后续文件、数据库行或表结构变化时会停止。
