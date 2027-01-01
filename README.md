# AndroidX `mingwX64` 发布工具（`release-tools`）

本分支维护用于构建 `mingwX64` 子制品并生成 `moe.awainatsu.androidx.*` 重定向根模块的发布工具。

## 工作原理

- 只在 Windows 上编译并导出每个库的 `mingwX64` 变体（`*-mingwx64`），不重编 Android / JVM / iOS / macOS / Linux / JS / Wasm。
- 下载 Google Maven 上对应稳定版的官方根 `.module`、`.pom`、metadata `.jar`（及 stub `.aar`）：
  - 所有非 `mingwX64` 平台通过 `available-at` 直接重定向回 Google Maven 官方原版制品；
  - `mingwX64` 变体指向 `moe.awainatsu.androidx.<group>:<artifact>-mingwx64:<version>`；
  - 自动修补根 metadata `.jar` 中的 `META-INF/kotlin-project-structure-metadata.json`，补充 `mingwX64ApiElements` 并改写受管库之间的传递依赖。

## 当前配置版本（见 `modules.json`）

| 库组 | 分支 | 发布坐标前缀 | 版本 |
|---|---|---|---|
| DataStore | `datastore-1.3.0` | `moe.awainatsu.androidx.datastore:*` | `1.3.0` |
| SQLite | `sqlite-2.7.1` | `moe.awainatsu.androidx.sqlite:*` | `2.7.1` |
| Room 3 | `room3-3.0.3` | `moe.awainatsu.androidx.room3:*` | `3.0.3` |

## 本地使用

### 1. 运行脚本单元测试
```powershell
python -B -m unittest discover -s scripts -p "test_*.py" -v
```

### 2. 一键构建、校验并发布到 `mavenLocal`
```powershell
# 发布全部 3 个库组到 ~/.m2/repository（会通过临时 git worktree 切出各版本分支，不改动当前工作区）
python scripts/release.py all-local --androidx-repo D:\Projects\androidx

# 仅发布单个库组（如 sqlite），并顺便跑 mingwX64Test
python scripts/release.py all-local --androidx-repo D:\Projects\androidx --libs sqlite --run-tests
```

### 3. 在消费端工程（如 PodAura）中接入

无需修改 `libs.versions.toml` 中的 `androidx.*` 依赖坐标，只需在 `settings.gradle.kts` 加入 `mavenLocal()`（未来发 Maven Central 后则走 `mavenCentral()`），并在模块 `build.gradle.kts` 或根工程 `subprojects {}` 中添加根模块替换：

```kotlin
val redirectedRoots = mapOf(
    "androidx.datastore:datastore" to "1.3.0",
    "androidx.datastore:datastore-core" to "1.3.0",
    "androidx.datastore:datastore-core-okio" to "1.3.0",
    "androidx.datastore:datastore-preferences" to "1.3.0",
    "androidx.datastore:datastore-preferences-core" to "1.3.0",
    "androidx.sqlite:sqlite" to "2.7.1",
    "androidx.sqlite:sqlite-async" to "2.7.1",
    "androidx.sqlite:sqlite-framework" to "2.7.1",
    "androidx.sqlite:sqlite-bundled" to "2.7.1",
    "androidx.room3:room3-common" to "3.0.3",
    "androidx.room3:room3-runtime" to "3.0.3",
    "androidx.room3:room3-paging" to "3.0.3",
    "androidx.room3:room3-migration" to "3.0.3",
    "androidx.room3:room3-testing" to "3.0.3",
)

configurations.configureEach {
    resolutionStrategy.dependencySubstitution {
        redirectedRoots.forEach { (coord, ver) ->
            substitute(module(coord)).using(module("moe.awainatsu.$coord:$ver"))
        }
    }
}
```

> 仅替换根模块坐标（不会匹配 `-android`/`-jvm`/`-iosarm64` 等平台子模块），因此非 `mingwX64` 平台仍 100% 拉取 Google Maven 官方原版制品，同时保持 `commonMain` 跨平台传递依赖交集一致。

### 4. 运行独立 KMP 消费者验证工程
验证 `mavenLocal` 中发布的 `moe.awainatsu.androidx.*` 在 `commonMain`、`linuxX64`、`jvmTest`（走 Google 官方）和 `mingwX64Test`（走本地 `mingwX64` `.klib`）下均可正常解析、编译和运行：
```powershell
cd consumer
.\gradlew.bat compileCommonMainKotlinMetadata compileKotlinLinuxX64 jvmTest mingwX64Test --console=plain
```

### 5. 未来发布到 Maven Central
```powershell
# 生成签名后的 Central Portal bundle (.zip) 与 release-manifest.json
python scripts/release.py bundle --sign --libs datastore,sqlite,room3

# 上传到 Maven Central Portal
python scripts/release.py upload --libs datastore,sqlite,room3
```
或直接触发 `.github/workflows/publish-androidx-mingw.yml`（`workflow_dispatch`）。
