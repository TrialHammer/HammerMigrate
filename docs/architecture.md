# 实现结构

同一 JAR 提供 Paper、BungeeCord 和命令行入口，内含 JDBC、NBT 桥及 Python 迁移引擎。插件命令维护持久队列，启动器在游戏进程启动前执行任务。分布式节点通过共享状态目录协调，每个共享数据库按实例身份与库名分配给一个节点。

## 模块分工

源码中的 `engine/` 位于 `src/main/resources/` 下。启动器按 JAR 摘要提取引擎，各节点应使用同一版本。

| 目录或模块 | 职责 |
| --- | --- |
| `src/main/java/ink/ziip/hammer/migrate` | 平台入口、引擎提取与 Java 桥 |
| `engine/discovery.py`、`configuration.py` | 发现文件、插件与数据库连接 |
| `engine/scanning.py` | 并行文件扫描、进度与 NBT 检查点 |
| `engine/identity.py`、`relational.py` | 识别身份字段并处理已适配的账号合并 |
| `engine/files.py`、`nbt.py`、`database.py` | 解析格式、校验行数据并生成可逆操作 |
| `engine/worker.py`、`distributed.py` | 执行任务、协调启动、取消与恢复 |
| `bin/deploy.py` | 部署、打包、一致性检查和部署回退 |
| `tests/` | 文件、数据库、进程与部署回归 |

## 写入与恢复

每次执行重新发现范围，`manifest.json` 保存当次结果。只有摘要和规则匹配时才复用检查点。扩展字段识别或增加存储格式时，应补充未知引用、合并冲突和回退测试。

引擎先持久化操作意图，再应用文件补丁或提交数据库事务。事务内重新检查身份候选范围、完整行镜像、唯一约束、外键和插件逻辑引用。恢复按逆序使用原始行与逆向补丁，发现后续修改时停止并报告冲突。
