#!/usr/bin/env bash
# 深空数能 · Kimi K3.1 专项与协议缓存一键测试套件执行入口（Jenkins 与本地共用）。
#
# 用法：scripts/run_suites.sh <kimi|pcc|cache_ttl|ttl_lifetime>
#
# 必需环境变量：
#   CHANNEL      通道键（config/channels.yaml 或 BENCH_CHANNELS_FILE 指定文件中的键）
#   OUT_BASE     本构建报告根目录（原生套件报告目录将创建在其下，如 builds/<tester>/<build号>）
#   PROPS_FILE   套件结果 properties 追加目标（如 builds/<tester>/<build号>/suite_results.properties）
# 可选环境变量：
#   VARIANT      Kimi 专项变体（默认 kimi-k3.1，与启动器 _run_all_three 一致）
#   TTL_TTLS     ttl_lifetime 真实验证档位（默认 5m,1h；快速验证可设 5m）
#   BENCH_CHANNELS_FILE  构建级通道文件覆盖（框架原生机制，由 Jenkins 预检阶段生成后透传）
#
# 退出码透传原生套件语义：0=全部通过；1=存在未通过(FAIL)；2=NC/配置类；130=用户中断。
set -u

REPO="$(cd "$(dirname "$0")/.." && pwd)"
SUITE="${1:-}"

if [ -d "${REPO}/.venv" ]; then
    # shellcheck disable=SC1091
    source "${REPO}/.venv/bin/activate"
fi
PY="$(command -v python3 || command -v python)"

: "${CHANNEL:?missing CHANNEL}"
: "${OUT_BASE:?missing OUT_BASE}"
: "${PROPS_FILE:?missing PROPS_FILE}"
: "${SUITE:?用法: run_suites.sh <kimi|pcc|cache_ttl|ttl_lifetime>}"

# 与本地双击启动器（app/一键测试启动器/launcher.py _run_all_three）保持相同的编码环境
export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1

KIMI_CFG="${REPO}/config/model_capability_config.yaml"
PCC_CFG="${REPO}/config/protocol_thinking_config.yaml"

# 原生报告套件目录名（app/_report_paths.py REPORT_NAMES），--out-dir 只换根路径，
# run 目录命名 / 文件名 / 报告内容与本地运行完全一致。
case "${SUITE}" in
  kimi)
    LABEL="Kimi K3.1 专项能力测试（15 节点）"
    OUT_DIR="${OUT_BASE}/Kimi Model Capability Tests_Kimi模型专项测试"
    SCRIPT_DIR="${REPO}/app/kimi_bench"
    ARGS=(kimi.py -c "${KIMI_CFG}" --variant "${VARIANT:-kimi-k3.1}" --channel "${CHANNEL}"
          --out-dir "${OUT_DIR}")
    ;;
  pcc)
    LABEL="协议兼容与缓存测试（10 节点）"
    OUT_DIR="${OUT_BASE}/Protocol Compatibility and Cache Tests_协议兼容与缓存测试"
    SCRIPT_DIR="${REPO}/app/protocol_cache_bench"
    ARGS=(pcc.py -c "${PCC_CFG}" --channel "${CHANNEL}" --out-dir "${OUT_DIR}")
    ;;
  cache_ttl)
    LABEL="缓存 TTL 短时测试（9 节点）"
    OUT_DIR="${OUT_BASE}/Cache TTL Tests_缓存TTL测试"
    SCRIPT_DIR="${REPO}/app/protocol_cache_bench"
    ARGS=(cache_ttl.py -c "${PCC_CFG}" --channel "${CHANNEL}" --out-dir "${OUT_DIR}")
    ;;
  ttl_lifetime)
    LABEL="真实 TTL 存活与过期验证（真实等待）"
    OUT_DIR="${OUT_BASE}/Cache TTL Tests_缓存TTL测试"
    SCRIPT_DIR="${REPO}/app/protocol_cache_bench"
    ARGS=(ttl_lifetime.py -c "${PCC_CFG}" --channel "${CHANNEL}"
          --ttls "${TTL_TTLS:-5m,1h}" --out-dir "${OUT_DIR}")
    ;;
  *)
    echo "[run_suites] 未知套件: ${SUITE}（支持 kimi / pcc / cache_ttl / ttl_lifetime）" >&2
    exit 2
    ;;
esac

mkdir -p "${OUT_DIR}"
echo "[run_suites] ${LABEL}"
echo "[run_suites] cd ${SCRIPT_DIR} && ${PY} ${ARGS[*]}"

RC=0
( cd "${SCRIPT_DIR}" && "${PY}" "${ARGS[@]}" ) || RC=$?

# 记录本套件结果（复用框架原生报告元数据解析）；记录失败不影响套件退出码透传
"${PY}" "${REPO}/scripts/record_suite_result.py" "${SUITE}" "${OUT_DIR}" "${RC}" "${PROPS_FILE}" || true

echo "[run_suites] suite=${SUITE} exit_code=${RC}"
exit "${RC}"
