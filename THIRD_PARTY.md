# 第三方依赖

HammerMigrate 将以下运行时依赖随 JAR 分发。纯 Python 模块及对应许可证位于 `engine/vendor/`，Java 依赖由 Shadow 合并。

| 依赖 | 版本 | 许可证 |
| --- | --- | --- |
| Gson | 2.11.0 | Apache 2.0 |
| H2 | 2.4.240 | MPL 2.0 / EPL 1.0 |
| HyperSQL | 2.7.4 | BSD |
| lz4-java | 1.8.0 | Apache 2.0 |
| PyMySQL | 1.2.4 | MIT |
| PyYAML | 6.0.3 | MIT |
| tomlkit | 0.15.2 | MIT |

Paper 和 BungeeCord 提供各自的平台 API。升级驱动后，需检查 JDBC 服务注册和 HyperSQL 包重定位，验证方法见[验证范围](docs/verification.md)。
