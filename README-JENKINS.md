# Jenkins 集成说明（kimi-shenkong-test）

本仓库 = **深空数能「Kimi K3.1 专项与协议缓存一键测试脚本」交付包原样复制 + Jenkins 触发层**。
框架的测试点、套件、报告格式**一个字节未改**；新增的只有 Jenkins 触发实现（Jenkinsfile + scripts/ 辅助脚本）。

> 框架本身的使用说明见仓库根 `README.md`；本地双击 `启动测试.bat` / `启动测试.command` 的用法完全不变，
> 本地报告仍落在仓库 `reports/` 下，与 Jenkins 构建目录互不影响。
> **注意**：本仓库 `config/channels.yaml` 不含 API 密钥（防泄漏），本地运行前需临时填入密钥；
> Jenkins 构建则通过 `API_KEY` 参数传入，无需改文件。

---

## 1. 仓库布局

| 路径 | 来源 | 说明 |
|---|---|---|
| `app/`、`config/`、`启动测试.bat`、`启动测试.command`、`README.md` | 原样复制 | 框架本体（未做任何修改） |
| `Jenkinsfile` | 新增 | 声明式流水线：参数勾选 → 预检 → 逐套件执行 → 原生报告邮件 |
| `scripts/run_suites.sh` | 新增 | 单套件执行器：与本地启动器 `_run_all_three` 相同的原生 CLI 拼装，退出码透传 |
| `scripts/record_suite_result.py` | 新增 | 复用框架 `app/_report_paths.py` 解析原生报告元数据 → `suite_results.properties`（邮件汇总用） |
| `scripts/preflight_check.py` | 新增 | 复用框架 `app/_shared_channels.py` 的通道解析做连通性预检；可选生成构建级 `channels.yaml` |
| `requirements.txt` | 新增 | `httpx` + `pyyaml`（与套件 requirements 一致，供测试机 venv 使用） |

---

## 2. 套件勾选与 启动测试.bat 菜单的对应关系

| Jenkins 参数（默认） | 菜单项 | 实际执行的原生命令 |
|---|---|---|
| `RUN_KIMI`（✅ 默认勾选） | 1. Kimi K3.1 专项能力测试（15 节点） | `python app/kimi_bench/kimi.py -c config/model_capability_config.yaml --variant kimi-k3.1 --channel <通道> --out-dir <构建目录>/<原生套件报告目录>` |
| `RUN_PCC`（✅ 默认勾选） | 2. 协议兼容与缓存测试（10 节点） | `python app/protocol_cache_bench/pcc.py -c config/protocol_thinking_config.yaml --channel <通道> --out-dir ...` |
| `RUN_CACHE_TTL`（✅ 默认勾选） | 3. 缓存 TTL 短时测试（9 节点） | `python app/protocol_cache_bench/cache_ttl.py -c config/protocol_thinking_config.yaml --channel <通道> --out-dir ...` |
| `RUN_TTL_LIFETIME`（默认不勾选） | 3 的子项：真实 5m/1h 存活·过期·续期验证 | `python app/protocol_cache_bench/ttl_lifetime.py -c ... --ttls <5m,1h 或 5m> --out-dir ...` |

- **默认三项全勾 = 菜单 4「一键顺序运行全部三项测试」**（K3.1 专项 → 协议兼容与缓存 → 短时缓存 TTL）。
- 单项 FAIL 不会阻断后续套件（与本地一键顺序运行语义一致）；全部跑完后以最差结果汇总。
- `RUN_TTL_LIFETIME` 因含真实 5m/1h 等待窗口（全档约 70+ 分钟）默认不勾选，按需开启；
  `TTL_LIFETIME_TTLS=5m` 为快速验证档。

---

## 3. 构建目录（每次构建完全独立）

```
<WORK_DIR>/builds/<测试人员>/<构建编号>/
├── code_version.properties          # git 同步记录（commit 前后）
├── channels.yaml                     # 仅当 BASE_URL/API_KEY/MODEL_ID 填了覆盖才生成（拉取时排除，防密钥泄漏）
├── suite_results.properties          # 各套件结果（邮件汇总表数据源）
├── Kimi Model Capability Tests_Kimi模型专项测试/<原生 run 目录>/{.html,.md,.jsonl}
├── Protocol Compatibility and Cache Tests_协议兼容与缓存测试/<原生 run 目录>/{.html,.md,.jsonl,summary.json,...}
└── Cache TTL Tests_缓存TTL测试/<原生 run 目录>/{...}
```

- 套件经原生 `--out-dir` 参数把报告根重定向到本构建目录；**run 目录命名、报告文件名、报告内容与本地运行完全一致**。
- 每个测试人员目录内自动只保留最近 20 个构建（`清理旧构建` 阶段）。

---

## 4. Jenkins 任务配置步骤

### 4.1 前置条件（与 kimi-serving-test 共用同一套基础设施）

1. **远程测试机**（默认 `10.201.132.50`，root SSH）：已安装 `git`、`python3`（≥3.9）与 `uv`（或 python3-venv）；
   Jenkins master 已配置免密 SSH（凭据 ID `HOST_SSH_KEY`，与 kimi-serving-test 相同）。
2. **测试机初始化仓库**（一次性）：
   ```sh
   # 把本仓库推到团队 git 远端后，在测试机上：
   mkdir -p /dingofs/data2/userdata/liwt/maas-image
   git clone <你的 git 远端地址> /dingofs/data2/userdata/liwt/maas-image/kimi-shenkong-test
   ```
   之后每次构建流水线会自动 `git pull --ff-only` 同步代码。
3. **Jenkins 插件**：`SSH Agent`（sshagent）、`Email Extension`（emailext）——与 kimi-serving-test 一致。

### 4.2 创建任务

1. 新建流水线任务，**Pipeline script from SCM**（或直接粘贴 `Jenkinsfile`）。
2. 构建触发方式：手动 / 定时均可（报告邮件由 `发送邮件` 阶段发出）。
3. 首次构建会显示参数表单：

| 参数 | 默认 | 说明 |
|---|---|---|
| `RUN_KIMI` / `RUN_PCC` / `RUN_CACHE_TTL` | 全部勾选 | 三项套件，默认即「一键全部」 |
| `RUN_TTL_LIFETIME` + `TTL_LIFETIME_TTLS` | 不勾选 / `5m,1h` | 真实 TTL 等待验证（按需） |
| `CHANNEL` | `dc_kimi-k3.1` | 预置的九章云极通道键 |
| `API_KEY` | 空 | **必填**：API Key 不落仓库（`config/channels.yaml` 中为空），每次构建传入；经构建级通道文件（`BENCH_CHANNELS_FILE` 原生机制）生效，拉取报告时排除、不入 git/归档 |
| `BASE_URL` / `MODEL_ID` | `http://10.220.75.84:19090` / `kimi-k3.1` | API 根地址与模型名（默认=预置通道值；修改即覆盖，与 `API_KEY` 一并合并进构建级通道文件） |
| `TESTER` | `liwt` | 测试人员（构建目录分层用） |
| `DESCRIPTION` / `RECIPIENTS` | 空 / `liwt@zetyun.com` | 邮件展示与收件人 |
| `WORK_DIR` | `/dingofs/data2/userdata/liwt/maas-image/kimi-shenkong-test` | 测试机仓库目录 |

### 4.3 流水线阶段

1. **打印测试参数**（校验至少勾选一个套件）
2. **环境检查**：清理本仓库残留进程 → `git pull`（失败不重试，按旧代码继续并记录）→ venv 依赖
3. **预检（通道配置 · 离线自检 · 连通性）**：填写覆盖参数时生成构建级 `channels.yaml`（密钥仅存于本构建目录）→ 框架原生 `--self-check` 离线自检（经 `BENCH_CHANNELS_FILE` 读取构建级密钥）→ 按通道配置发最小 Chat 请求
4. **逐套件执行**（独立 stage，单项失败置 UNSTABLE 但继续后续套件）
5. **拉取报告**：tar（排除 `channels.yaml`）→ scp 回 Jenkins `reports/<构建号>/` → 按套件把 HTML 复制为 **ASCII 文件名**附件暂存目录 `_attachments/`
6. **发送邮件**：正文 = 构建信息 + 套件结果汇总表 + 附件名对照说明；**附件 = 全部原生 HTML 报告**（ASCII 命名，规避 email-ext 中文附件名编码乱码；报告内容与原生完全一致）
7. **清理旧构建** + `archiveArtifacts`（全量 md/jsonl/summary 证据归档）

---

## 5. 退出码与结果语义（框架原生透传）

| 原生退出码 | 含义 | Jenkins 表现 |
|---|---|---|
| 0 | 全部节点通过 | stage 通过 |
| 1 | 存在 FAIL 节点 | stage FAILURE / 构建 UNSTABLE，邮件标红 |
| 2 | 存在 NC（证据不足）或配置错误 | 同上 |
| 130 | 用户中断 | 套件停止 |

邮件汇总表中的套件状态（PASS/FAIL/NC/ERROR 等）直接取自原生报告元数据
（`summary.json` 的 `evidence_status`、JSONL meta 的 `result_counts`），非二次推断。

---

## 6. 首次部署 Checklist

- [ ] 本仓库已推送到团队 git 远端
- [ ] 测试机已 `git clone` 到 `WORK_DIR`（默认 `/dingofs/data2/userdata/liwt/maas-image/kimi-shenkong-test`）
- [ ] 测试机具备 `git` + `python3(≥3.9)` + `uv`（或 venv/pip）
- [ ] Jenkins 凭据 `HOST_SSH_KEY` 可免密登录测试机
- [ ] Jenkins 已装 `SSH Agent` / `Email Extension` 插件
- [ ] 被测通道已在 `config/channels.yaml` 配置（交付包已预置 `dc_kimi-k3.1` 九章云极通道；**密钥不入仓库，构建时经 `API_KEY` 参数传入**）
- [ ] 发起一次构建：默认勾选三项套件 + 填写 `API_KEY`，直接点构建 = 一键三项全部测试
