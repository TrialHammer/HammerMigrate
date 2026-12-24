# HammerMigrate

HammerMigrate 为离线模式服务器迁移玩家名和离线 UUID，支持 Paper、BungeeCord 及多容器协同。管理员通过命令安排任务，启动器在游戏进程启动前重新扫描、校验并执行迁移。

## 部署与试运行

按[部署指南](docs/deployment.md)准备独立配置，接入启动脚本并检查各节点版本。先备份文件和数据库，确认所有写入方都能停机。Paper 的 `/hmigrate` 要求 `hammermigrate.admin`，默认授予 OP。

```text
/hmigrate dry-run OldName NewName --premium off
/hmigrate status
/hmigrate progress
```

示例按离线身份迁移，`--premium off` 会清除受支持的正版绑定。分布式预检需重启所有参与节点。核对报告中的范围、冲突和排除项后，再用 `/hmigrate queue OldName NewName --premium off` 安排正式迁移。

| 文档 | 适用场景 |
| --- | --- |
| [迁移操作](docs/migration.md) | 选择正版策略、处理目标账号冲突、恢复和回退 |
| [验证范围](docs/verification.md) | 判断报告是否完整，用副本验证数据 |
| [实现结构](docs/architecture.md) | 扩展存储适配器、追踪队列和事务 |
| [第三方依赖](THIRD_PARTY.md) | 核对随包版本与许可证 |

## 构建与发布

使用 JDK 25、Python 3.11 及以上版本和 Gradle 9.5。`./gradlew test build` 生成 `build/libs/HammerMigrate-1.0.0.jar`，同一文件供 Paper、BungeeCord 和命令行使用。命令行需要 Java 21 及以上版本，游戏进程另须满足平台要求。

| 源码命令 | 作用 |
| --- | --- |
| `./hammermigrate verify` | 清理并构建，执行引擎、命令行、数据库和部署回归 |
| `./hammermigrate package` | 将 JAR、启动器、部署工具、文档和示例打包到 `dist/`，生成摘要 |
