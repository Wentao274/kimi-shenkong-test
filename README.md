# 深空数能 · Kimi K3.1 专项与协议缓存一键测试脚本

本工具为独立精简交付包，打包以下三项完整测试套件，默认已预置 **九章云极 `kimi-k3.1`（`dc_kimi-k3.1`）** 通道配置，开箱即用：

1. **Kimi K3.1 专项能力测试（15 个节点）**：覆盖 `reasoning_effort` 三档+缺省、流式/非流式最终答案完整性、JSON Mode、严格 Schema、Partial Mode（含关闭思考校验）、`tool_choice` 与工具闭环、动态工具注入、固定采样参数负向边界、多轮推理回传、订单状态更新、停止词、极小预算截断回归、不支持 `thinking` 字段观察，以及离线 Base64 单图/多图/视频原生多模态理解。
2. **协议兼容与缓存测试（10 个节点）**：覆盖 Anthropic Messages 与 OpenAI Responses 协议的基础兼容（非流式/流式）、非流式与流式缓存（固定前缀 + 多轮上下文）、扩展兼容（工具调用/多轮记忆/思考探测），以及 Kimi Messages/Responses 工具选择边界矩阵。
3. **缓存 TTL 测试（9 个短时节点 + 真实 5m/1h 时效验证）**：覆盖 Messages / Responses / Chat 三协议的非流式与流式 5m / 1h 写入回读、非法缓存参数 400 校验，以及真实等待 5m / 1h 窗口的存活、过期淘汰与命中续期验证。

---

## 一键启动

- **macOS**：双击根目录 `启动测试.command`
  （若首次运行提示“无法验证开发者”，请右键该文件 →「打开」，或在终端执行 `xattr -d com.apple.quarantine 启动测试.command`）
- **Windows**：双击根目录 `启动测试.bat`

首次启动会自动通过 `uv`（或本机 Python 3.9+）准备运行环境，仅需极简依赖 **`httpx`** 与 **`pyyaml`**。

---

## 主菜单功能说明

| 菜单项 | 说明 |
|---|---|
| **1. Kimi K3.1 专项能力测试** | 运行全部 15 个节点、自由勾选指定节点，或 `--dry-run` 预览请求体 |
| **2. 协议兼容与缓存测试** | 运行全部 10 个节点（含工具选择边界）、自由勾选指定节点，或 `--dry-run` 预览请求 |
| **3. 缓存 TTL 测试** | 短时 9 节点完整测试 / 指定节点测试 / 真实 5m·1h 存活过期验证（支持仅 5m 快速验证）/ `--dry-run` 预览 |
| **4. 一键顺序运行全部三项测试** | 依次执行「Kimi K3.1 专项（15 节点）→ 协议兼容与缓存（10 节点）→ 缓存 TTL 短时（9 节点）」，各套件独立输出报告并在结束时汇总、一键打开全部 HTML 报告 |
| **5. 测试报告中心** | 统一查看 `reports/` 下全部三项套件生成的报告，支持按套件筛选与一键浏览器打开 HTML 报告 |
| **6. 编辑配置文件** | 一键打开通道配置或测试规则 YAML 文件，修改保存后立即生效 |

---

## 目录结构

| 路径 | 用途 |
|---|---|
| `启动测试.command` / `启动测试.bat` | macOS / Windows 一键启动入口 |
| `config/channels.yaml` | 被测通道配置（已预置九章云极 `dc_kimi-k3.1`） |
| `config/model_capability_config.yaml` | Kimi K3.1 专项能力测试参数与 15 节点判定规则 |
| `config/protocol_thinking_config.yaml` | 协议兼容与缓存（10 节点）及缓存 TTL（9 短时节点 + 真实时效）规则配置 |
| `reports/` | 运行测试后自动生成报告的目录（含 `.html`、`.md`、`.jsonl` 与 `summary.json` 原始证据） |
| `app/` | 测试引擎、离线多模态测试素材与启动器程序（日常无需改动） |

---

## 命令行直接运行（可选）

除了双击交互菜单外，也可在终端直接执行：

```sh
# 0. 离线自检（校验通道、配置、节点与离线多模态素材，不发网络请求）
./启动测试.command --self-check

# 1. 非交互一键顺序运行全部三项测试（K3.1 专项 + 协议兼容与缓存 + 短时 TTL）
./启动测试.command --run-all

# 2. 单独运行 Kimi K3.1 专项能力测试（加 --dry-run 可只预览请求）
python3 app/kimi_bench/kimi.py --variant kimi-k3.1 --channel dc_kimi-k3.1

# 3. 单独运行协议兼容与缓存测试（加 --nodes msg_compat,msg_cache 可指定节点）
python3 app/protocol_cache_bench/pcc.py --channel dc_kimi-k3.1

# 4. 单独运行缓存 TTL 短时测试（9 节点）
python3 app/protocol_cache_bench/cache_ttl.py --channel dc_kimi-k3.1

# 5. 运行真实 TTL 存活与过期验证（可加 --ttls 5m 快速验证，或 --dry-run 预览计划）
python3 app/protocol_cache_bench/ttl_lifetime.py --channel dc_kimi-k3.1
```

> **提示**：如需更换被测地址、API Key 或模型名，直接编辑 `config/channels.yaml` 保存即可，无需改动任何脚本代码。
