# 部署与升级

在能访问各节点数据目录和共享目录的主机上运行部署工具。主机需要 Python 3.11 及以上版本，从源码部署还需要 JDK 25 和 Gradle 9.5。发布包可直接使用随包 JAR。

## 准备配置

将[部署示例](../examples/deployment.json)复制到独立目录，按实际挂载关系修改 `deployment.json`。相对路径以该文件所在目录为准，各节点目录必须预先存在。数据库凭据由插件配置或环境变量提供。

| 字段 | 含义 |
| --- | --- |
| `sharedDirectory`、`containerSharedDirectory` | 主机共享目录及其在各容器内的挂载路径 |
| `servers` | 节点名与各自的数据目录，名称须与启动器一致 |
| `network` | 共享扫描策略，建议保留示例的 `requireCompleteCoverage: true` |
| `runtimeSource` | 可选的完整 Python 运行时来源，适合离线部署 |

## 安装与检查

先检查预演结果，再部署并核对一致性。源码部署会先构建并运行回归，已有验证产物可通过 `--jar` 指定。

```bash
./hammermigrate deploy --profile deployment.json --dry-run
./hammermigrate deploy --profile deployment.json
./hammermigrate check --profile deployment.json
```

工具为每个节点安装 `plugins/HammerMigrate.jar` 和 `start-hammermigrate.sh`，在共享目录的 `HammerMigrate/` 下维护 `network.json`、启动器和运行时。已有状态目录保留原位，新部署默认用 `state/` 保存队列和迁移记录。

部署工具优先复用有效运行时，否则下载并校验 Linux x86_64 的 glibc 和 musl 版本。MySQL 8 使用非 TLS 的 RSA 密码交换时，Python 环境还需提供 `cryptography`。

## 分布式启动

每个节点需有 Bash、符合平台要求的 Java，以及可读写的本服目录和共享目录。首次安装时，将原启动命令作为参数传给节点脚本。在本服数据目录中可这样启动游戏进程。

```bash
bash start-hammermigrate.sh java -jar server.jar --nogui
```

保持标准输入打开，便于启动阶段查询状态或请求取消。节点全部到齐后，启动器检查停服状态、分配共享数据库并等待各节点完成扫描。节点缺席时其余节点会等待，已开始写入的任务须由原参与节点完成恢复后才能变更拓扑。

## 集中启动

若一个进程能访问全部数据，可用 `init` 发现根目录下含 `server.properties` 或 `BungeeCord.jar` 的直属子目录。核对 `networkRoot` 与 `servers`，各 JVM 用 `-Dhammermigrate.config=<配置文件绝对路径>` 指向同一配置。

```bash
java -jar HammerMigrate.jar --config network.json init --root ./network
java -jar HammerMigrate.jar --config network.json run
```

默认 `startup` 为 `external`，执行 `run` 前必须停止所有参与服务和其他数据库写入方，成功后再启动游戏。只有能保证其他服务已停止且迁移先于数据加载时，才使用 `embedded` 模式。

## 更新与回退

部署不会自动重启游戏。工具逐文件原子替换并保存前后摘要，写入失败时自动恢复，遇到人工改动时拒绝覆盖。迁移执行或等待恢复期间暂停部署。

主机进程被强制中断后，用 `./hammermigrate rollback --profile deployment.json --deployment <部署ID>` 恢复部署文件。玩家数据、数据库与队列保持原状，账号回退另见[迁移操作](migration.md)。
