pipeline {
    agent {
        label 'master'
    }

    options {
        // 串行化构建：三项套件共享同一被测通道，并发构建会互相污染缓存命中与工具调用判定
        disableConcurrentBuilds()
    }

    parameters {
        // ---------------- 测试套件勾选（对应 启动测试.bat 菜单 1/2/3；默认全部勾选 = 菜单 4 一键全部） ----------------
        booleanParam(name: 'RUN_KIMI', defaultValue: true, description: '套件1 · Kimi K3.1 专项能力测试（15 节点：推理强度 / 结构化 / Partial / 工具 / 原生多模态）')
        booleanParam(name: 'RUN_PCC', defaultValue: true, description: '套件2 · 协议兼容与缓存测试（10 节点：Messages & Responses 兼容 / 流式与非流式缓存 / 工具选择边界）')
        booleanParam(name: 'RUN_CACHE_TTL', defaultValue: true, description: '套件3 · 缓存 TTL 短时测试（9 节点：5m·1h 写读与非法校验）')
        booleanParam(name: 'RUN_TTL_LIFETIME', defaultValue: false, description: '套件3扩展 · 真实 5m/1h 存活·过期·续期验证（真实等待窗口，全档约 70+ 分钟，按需开启）')
        choice(name: 'TTL_LIFETIME_TTLS', choices: ['5m,1h', '5m'], description: '真实 TTL 验证档位：5m,1h=完整验证；5m=快速验证（仅 5 分钟窗口）')

        // ---------------- 被测通道 ----------------
        string(name: 'CHANNEL', defaultValue: 'dc_kimi-k3.1', description: '通道键（config/channels.yaml 中预置的九章云极通道；如需测其他通道请先在配置文件中添加）')
        string(name: 'BASE_URL', defaultValue: 'http://10.220.75.84:19090', description: 'API 根地址（默认=预置通道地址；修改即覆盖，经构建级通道文件生效）')
        password(name: 'API_KEY', defaultValue: '', description: '必填：API Key（仓库 config/channels.yaml 不含密钥，每次构建传入；经构建级通道文件生效，不入 git/归档）')
        string(name: 'MODEL_ID', defaultValue: 'kimi-k3.1', description: '模型名（默认=预置通道模型 kimi-k3.1；修改即覆盖）')

        // ---------------- 通用 ----------------
        string(name: 'TESTER', defaultValue: 'liwt', description: '测试人员名称（用于构建目录分层与邮件展示）')
        string(name: 'DESCRIPTION', defaultValue: '', description: '被测服务的描述信息（仅用于邮件展示）')
        text(name: 'RECIPIENTS', defaultValue: 'liwt@zetyun.com', description: '测试报告邮件接收者（逗号分隔）')
        string(name: 'WORK_DIR', defaultValue: '/dingofs/data2/userdata/liwt/maas-image/kimi-shenkong-test', description: '远程测试机上的仓库目录，请不要改动')
    }

    environment {
        SSH_CREDENTIALS = 'HOST_SSH_KEY'
        REMOTE_HOST = '10.201.132.50'
        REMOTE_USER = 'root'
        // 报告输出分层：builds/<tester>/<build号>/（tester 名做文件系统安全化）——每次构建完全独立
        BUILD_OUTPUT_DIR = "builds/${params.TESTER.replaceAll('[^A-Za-z0-9._-]', '_')}/${BUILD_NUMBER}"
    }

    stages {
        stage('打印测试参数') {
            steps {
                script {
                    if (!params.RUN_KIMI && !params.RUN_PCC && !params.RUN_CACHE_TTL && !params.RUN_TTL_LIFETIME) {
                        error("参数错误：至少勾选一个测试套件（RUN_KIMI / RUN_PCC / RUN_CACHE_TTL / RUN_TTL_LIFETIME）")
                    }
                    println("========================================")
                    println("=== 深空数能 Kimi K3.1 专项与协议缓存测试参数 ===")
                    println("========================================")
                    println("套件1 K3.1专项能力测试:   ${params.RUN_KIMI}")
                    println("套件2 协议兼容与缓存测试: ${params.RUN_PCC}")
                    println("套件3 缓存TTL短时测试:    ${params.RUN_CACHE_TTL}")
                    println("套件3扩展 真实TTL验证:    ${params.RUN_TTL_LIFETIME}（档位: ${params.TTL_LIFETIME_TTLS}）")
                    println("通道:                     ${params.CHANNEL}")
                    println("被测地址:                 ${params.BASE_URL ?: '(使用 config/channels.yaml 预置)'}")
                    println("模型:                     ${params.MODEL_ID ?: '(使用预置通道模型)'}")
                    println("API Key:                  ${params.API_KEY ? '(已填写，经构建级通道文件生效)' : '(未填写 — 仓库配置不含密钥，预检将失败)'}")
                    println("测试人员:                 ${params.TESTER}")
                    println("服务描述:                 ${params.DESCRIPTION ?: '(无)'}")
                    println("邮件接收者:               ${params.RECIPIENTS}")
                    println("工作目录:                 ${params.WORK_DIR}")
                    println("构建输出目录:             ${BUILD_OUTPUT_DIR}")
                    println("构建编号:                 #${BUILD_NUMBER}")
                    println("========================================")
                }
            }
        }

        stage('环境检查（代码同步/依赖/离线自检）') {
            steps {
                sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                    script {
                        try {
                            sh """
ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} << 'ENDSSH'
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
set -e
cd ${params.WORK_DIR}
echo "工作目录: \$(pwd)"
mkdir -p ${BUILD_OUTPUT_DIR}

echo "=== 清理残留测试进程（仅限本仓库 ${params.WORK_DIR}）==="
# 唯一性筛选：进程名匹配后，必须再核对进程工作目录(/proc/<pid>/cwd)属于
# 本仓库 WORK_DIR，避免误杀其他仓库同名脚本进程
kill_repo_residual() {
    FOUND=""
    for PID in \$(pgrep -f "kimi\\.py|pcc\\.py|cache_ttl\\.py|ttl_lifetime\\.py|launcher\\.py" 2>/dev/null | grep -vE "jenkins|durable|@tmp" || true); do
        PCWD=\$(readlink "/proc/\${PID}/cwd" 2>/dev/null || true)
        case "\${PCWD}" in
            ${params.WORK_DIR}|${params.WORK_DIR}/*)
                FOUND="\${FOUND} \${PID}"
                ;;
            *)
                [ -n "\${PCWD}" ] && echo "跳过非本仓库进程: pid=\${PID} cwd=\${PCWD}"
                ;;
        esac
    done
    if [ -n "\${FOUND}" ]; then
        echo "本仓库残留进程:\${FOUND}"
        echo "\${FOUND}" | xargs -r kill "\$1" 2>/dev/null || true
        return 0
    fi
    return 1
}
if kill_repo_residual -TERM; then
    sleep 3
    if kill_repo_residual -KILL; then
        sleep 1
    fi
    echo "残留进程清理完成"
else
    echo "未发现本仓库残留进程"
fi

echo "=== 同步代码 ==="
BEFORE=\$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
echo "同步前代码: \${BEFORE}"
if git pull --ff-only; then
    SYNC_STATUS="ok"
else
    SYNC_STATUS="failed"
    echo "警告: git pull 失败，本次将使用旧代码继续测试（结果按旧代码口径）"
fi
AFTER=\$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
echo "同步后代码: \${AFTER} (git pull: \${SYNC_STATUS})"
{
    echo "githash=\${AFTER}"
    echo "gitbefore=\${BEFORE}"
    echo "gitsync=\${SYNC_STATUS}"
} > ${BUILD_OUTPUT_DIR}/code_version.properties

echo "=== 检查并创建虚拟环境 ==="
if [ ! -d ".venv" ]; then
    echo "虚拟环境不存在，创建虚拟环境..."
    if command -v uv >/dev/null 2>&1; then
        uv venv
    else
        python3 -m venv .venv
    fi
fi
# shellcheck disable=SC1091
source .venv/bin/activate
if command -v uv >/dev/null 2>&1; then
    uv pip install -r requirements.txt
else
    pip install -q -r requirements.txt
fi

echo "=== 环境检查完成（离线自检移至预检阶段，在构建级通道文件生成后执行）==="
ENDSSH"""
                        } catch (Exception e) {
                            env.ENV_CHECK_FAILED = 'true'
                            currentBuild.result = 'UNSTABLE'
                            println("=== 环境检查失败（代码同步/依赖），后续测试阶段将跳过 ===")
                        }
                    }
                }
            }
        }

        stage('预检（通道配置 · 离线自检 · 连通性）') {
            when {
                expression { env.ENV_CHECK_FAILED != 'true' }
            }
            steps {
                sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                    script {
                        def apiKey = params.API_KEY?.toString()?.trim() ?: ''
                        def baseUrl = params.BASE_URL?.toString()?.trim() ?: ''
                        def modelId = params.MODEL_ID?.toString()?.trim() ?: ''
                        def hasOverride = (baseUrl || apiKey || modelId) ? '1' : '0'
                        try {
                            sh """
ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} << 'ENDSSH'
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
set -o pipefail
cd ${params.WORK_DIR}
OUT="${BUILD_OUTPUT_DIR}"
mkdir -p "\$OUT"
if [ "${hasOverride}" = "1" ]; then
    echo "=== 生成构建级通道文件（BENCH_CHANNELS_FILE 原生覆盖机制，密钥仅存于本构建目录）==="
    .venv/bin/python scripts/preflight_check.py --channel ${params.CHANNEL} --base-url "${baseUrl}" --api-key "${apiKey}" --model-id "${modelId}" --write-channels "\$PWD/\$OUT/channels.yaml" --dry-run
    export BENCH_CHANNELS_FILE="\$PWD/\$OUT/channels.yaml"
else
    echo "=== 未填覆盖参数，使用 config/channels.yaml 预置通道（仓库配置不含密钥时将在此步报错）==="
fi
echo "=== 框架离线自检（原生 --self-check，经 BENCH_CHANNELS_FILE 读取构建级密钥，不发网络请求）==="
.venv/bin/python app/一键测试启动器/launcher.py --self-check --channel ${params.CHANNEL}
echo "=== API 连通性预检 ==="
.venv/bin/python scripts/preflight_check.py --channel ${params.CHANNEL}
echo "=== 预检全部通过 ==="
ENDSSH"""
                        } catch (Exception e) {
                            env.CONNECTIVITY_FAILED = 'true'
                            currentBuild.result = 'UNSTABLE'
                            println("=== 预检失败（通道配置/离线自检/连通性），后续测试阶段将跳过 ===")
                        }
                    }
                }
            }
        }

        stage('运行Kimi K3.1专项能力测试') {
            when {
                expression { env.ENV_CHECK_FAILED != 'true' && env.CONNECTIVITY_FAILED != 'true' && params.RUN_KIMI }
            }
            steps {
                sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                    catchError(buildResult: 'UNSTABLE', stageResult: 'FAILURE') {
                        sh """
ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} << 'ENDSSH'
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
set -e
cd ${params.WORK_DIR}
OUT="${BUILD_OUTPUT_DIR}"
if [ -f "\$PWD/\$OUT/channels.yaml" ]; then
    export BENCH_CHANNELS_FILE="\$PWD/\$OUT/channels.yaml"
fi
export CHANNEL="${params.CHANNEL}"
export OUT_BASE="\$PWD/\$OUT"
export PROPS_FILE="\$PWD/\$OUT/suite_results.properties"
mkdir -p "\$OUT_BASE"
bash scripts/run_suites.sh kimi
ENDSSH"""
                    }
                }
            }
        }

        stage('运行协议兼容与缓存测试') {
            when {
                expression { env.ENV_CHECK_FAILED != 'true' && env.CONNECTIVITY_FAILED != 'true' && params.RUN_PCC }
            }
            steps {
                sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                    catchError(buildResult: 'UNSTABLE', stageResult: 'FAILURE') {
                        sh """
ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} << 'ENDSSH'
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
set -e
cd ${params.WORK_DIR}
OUT="${BUILD_OUTPUT_DIR}"
if [ -f "\$PWD/\$OUT/channels.yaml" ]; then
    export BENCH_CHANNELS_FILE="\$PWD/\$OUT/channels.yaml"
fi
export CHANNEL="${params.CHANNEL}"
export OUT_BASE="\$PWD/\$OUT"
export PROPS_FILE="\$PWD/\$OUT/suite_results.properties"
mkdir -p "\$OUT_BASE"
bash scripts/run_suites.sh pcc
ENDSSH"""
                    }
                }
            }
        }

        stage('运行缓存TTL短时测试') {
            when {
                expression { env.ENV_CHECK_FAILED != 'true' && env.CONNECTIVITY_FAILED != 'true' && params.RUN_CACHE_TTL }
            }
            steps {
                sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                    catchError(buildResult: 'UNSTABLE', stageResult: 'FAILURE') {
                        sh """
ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} << 'ENDSSH'
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
set -e
cd ${params.WORK_DIR}
OUT="${BUILD_OUTPUT_DIR}"
if [ -f "\$PWD/\$OUT/channels.yaml" ]; then
    export BENCH_CHANNELS_FILE="\$PWD/\$OUT/channels.yaml"
fi
export CHANNEL="${params.CHANNEL}"
export OUT_BASE="\$PWD/\$OUT"
export PROPS_FILE="\$PWD/\$OUT/suite_results.properties"
mkdir -p "\$OUT_BASE"
bash scripts/run_suites.sh cache_ttl
ENDSSH"""
                    }
                }
            }
        }

        stage('运行真实TTL存活过期验证') {
            when {
                expression { env.ENV_CHECK_FAILED != 'true' && env.CONNECTIVITY_FAILED != 'true' && params.RUN_TTL_LIFETIME }
            }
            steps {
                sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                    catchError(buildResult: 'UNSTABLE', stageResult: 'FAILURE') {
                        sh """
ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} << 'ENDSSH'
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
set -e
cd ${params.WORK_DIR}
OUT="${BUILD_OUTPUT_DIR}"
if [ -f "\$PWD/\$OUT/channels.yaml" ]; then
    export BENCH_CHANNELS_FILE="\$PWD/\$OUT/channels.yaml"
fi
export CHANNEL="${params.CHANNEL}"
export OUT_BASE="\$PWD/\$OUT"
export PROPS_FILE="\$PWD/\$OUT/suite_results.properties"
export TTL_TTLS="${params.TTL_LIFETIME_TTLS}"
mkdir -p "\$OUT_BASE"
echo "=== 真实 TTL 验证档位: \${TTL_TTLS}（含真实等待窗口，请耐心等待）==="
bash scripts/run_suites.sh ttl_lifetime
ENDSSH"""
                    }
                }
            }
        }

        stage('拉取报告到Jenkins') {
            when {
                expression { env.ENV_CHECK_FAILED != 'true' }
            }
            steps {
                catchError(buildResult: 'UNSTABLE', stageResult: 'FAILURE') {
                    sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                        sh """
mkdir -p reports/${BUILD_NUMBER}
if ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} "[ -d ${params.WORK_DIR}/${BUILD_OUTPUT_DIR} ]"; then
    # 排除 channels.yaml（构建级覆盖文件含 API Key，不进入 Jenkins 归档）
    ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} "tar -czf /tmp/shenkong_${BUILD_NUMBER}.tar.gz --exclude='channels.yaml' -C ${params.WORK_DIR}/${BUILD_OUTPUT_DIR} ."
    scp -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST}:/tmp/shenkong_${BUILD_NUMBER}.tar.gz ./reports/${BUILD_NUMBER}/
    tar -xzf ./reports/${BUILD_NUMBER}/shenkong_${BUILD_NUMBER}.tar.gz -C ./reports/${BUILD_NUMBER}/
    ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} "rm -f /tmp/shenkong_${BUILD_NUMBER}.tar.gz"
    echo "=== 拉取结果 ==="
    ls -la ./reports/${BUILD_NUMBER}/
    # 邮件附件 ASCII 暂存（规避 email-ext 插件中文附件名编码 bug：客户端显示 =UTF-8Q... 字面量无法解码）
    mkdir -p ./reports/${BUILD_NUMBER}/_attachments
    n=0
    find "./reports/${BUILD_NUMBER}" -name '*.html' -not -path '*/_attachments/*' -print | while IFS= read -r f; do
        n=\$((n+1))
        case "\$f" in
            *'Kimi Model Capability Tests'*) base='kimi_k3_1_capability_report' ;;
            *'Protocol Compatibility and Cache Tests'*) base='protocol_cache_tests_report' ;;
            *'Cache TTL Tests'*) base='cache_ttl_tests_report' ;;
            *) base="report_\${n}" ;;
        esac
        k=1
        target="./reports/${BUILD_NUMBER}/_attachments/\${base}.html"
        while [ -e "\$target" ]; do
            k=\$((k+1))
            target="./reports/${BUILD_NUMBER}/_attachments/\${base}_\${k}.html"
        done
        cp "\$f" "\$target"
        echo "附件暂存: \$target"
    done
    echo "=== 邮件附件（ASCII 命名，规避中文附件名乱码）==="
    ls -la ./reports/${BUILD_NUMBER}/_attachments/
else
    echo "警告: 远程输出目录 ${params.WORK_DIR}/${BUILD_OUTPUT_DIR} 不存在，跳过报告拉取"
fi
"""
                    }
                }
            }
        }

        stage('发送邮件') {
            steps {
                catchError(buildResult: 'UNSTABLE', stageResult: 'FAILURE') {
                    script {
                        // 套件结果（scripts/record_suite_result.py 从原生报告元数据提取）
                        def res = [:]
                        def resFile = "reports/${BUILD_NUMBER}/suite_results.properties"
                        if (fileExists(resFile)) {
                            readFile(file: resFile, encoding: 'UTF-8').split('\n').each { line ->
                                def matcher = line.trim() =~ /^([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)=(.*)$/
                                if (matcher.matches()) {
                                    res["${matcher.group(1)}.${matcher.group(2)}"] = matcher.group(3)
                                }
                            }
                        }

                        // 测试代码版本（环境检查阶段写入）
                        def codeVer = [:]
                        def codeVerFile = "reports/${BUILD_NUMBER}/code_version.properties"
                        if (fileExists(codeVerFile)) {
                            readFile(file: codeVerFile, encoding: 'UTF-8').split('\n').each { line ->
                                def m = line.trim() =~ /^([A-Za-z]+)=(.*)$/
                                if (m.matches()) {
                                    codeVer[m.group(1)] = m.group(2)
                                }
                            }
                        }
                        def gitSyncFailed = (codeVer.gitsync == 'failed')

                        def suiteDefs = [
                            [key: 'kimi',         label: 'Kimi K3.1 专项能力测试（15 节点）', selected: params.RUN_KIMI],
                            [key: 'pcc',          label: '协议兼容与缓存测试（10 节点）',      selected: params.RUN_PCC],
                            [key: 'cache_ttl',    label: '缓存 TTL 短时测试（9 节点）',        selected: params.RUN_CACHE_TTL],
                            [key: 'ttl_lifetime', label: "真实 TTL 存活与过期验证（${params.TTL_LIFETIME_TTLS}）", selected: params.RUN_TTL_LIFETIME],
                        ]
                        def rank = ['PASS': 0, 'NC': 1, 'INFO': 1, 'SKIP': 1, 'WARN': 1, 'FAIL': 2, 'ERROR': 2]
                        def rows = ''
                        def skipped = []
                        def worst = -1
                        suiteDefs.each { s ->
                            if (!s.selected) { skipped.add(s.label); return }
                            def st = res["${s.key}.status"] ?: '未执行'
                            def counts = res["${s.key}.counts"] ?: 'N/A'
                            def runName = res["${s.key}.run"] ?: '-'
                            def color = (st == 'PASS') ? '#4CAF50' : ((st == 'FAIL' || st == 'ERROR') ? '#f44336' : '#ff9800')
                            rows += "<tr><td>${s.label}</td><td style='color:${color}; font-weight:bold;'>${st}</td><td>${counts}</td><td>${runName}</td></tr>"
                            def r = rank.containsKey(st) ? rank[st] : 2
                            if (r > worst) { worst = r }
                        }
                        def suiteRowsHtml = rows ? """<h2>测试套件结果</h2>
<table>
    <tr><th>测试套件（原生节点与报告完全不变）</th><th>结果</th><th>节点计数</th><th>本次运行目录</th></tr>
${rows}
</table>""" : '<p>本次构建未执行任何测试套件。</p>'
                        if (skipped) {
                            suiteRowsHtml += "<p>未勾选套件：${skipped.join('；')}</p>"
                        }

                        def envCheckFailed = (env.ENV_CHECK_FAILED == 'true')
                        def connectivityFailed = (env.CONNECTIVITY_FAILED == 'true')
                        def resultLabel = envCheckFailed ? '环境检查未通过'
                            : connectivityFailed ? '预检未通过'
                            : (worst < 0 ? '未执行' : (worst == 0 ? 'PASS' : (worst == 1 ? 'NC' : 'FAIL')))
                        def bannerColor = (resultLabel == 'PASS') ? '#4CAF50' : '#f44336'
                        def modelLabel = res['kimi.model'] ?: res['pcc.model'] ?: res['cache_ttl.model'] ?: params.MODEL_ID ?: '(预置通道)'
                        def endpointLabel = params.BASE_URL ?: '(config/channels.yaml 预置)'

                        def fallbackStyle = "body { font-family: 'Segoe UI', 'Microsoft YaHei', Arial, sans-serif; margin: 0 auto; max-width: 1080px; padding: 20px 32px; color: #1f2937; background: #eef1f6; font-size: 14px; line-height: 1.7; }\ntable { border-collapse: collapse; width: 100%; margin: 14px 0 18px; background: #ffffff; font-size: 13px; border: 1px solid #d8dfeb; }\nth { background: #e3edfc; color: #1e3a8a; font-weight: 600; }\nth, td { border: 1px solid #d8dfeb; padding: 6px 12px; text-align: left; vertical-align: top; }\n.email-footer { margin-top: 24px; padding: 12px 15px; background-color: #f9f9f9; border-radius: 3px; color: #666; font-size: 12px; }"

                        def emailBody = """
<html>
<head>
<meta charset="utf-8">
<style>
${fallbackStyle}
</style>
</head>
<body>
<div style="background-color: ${bannerColor}; color: white; padding: 18px 20px; border-radius: 5px 5px 0 0; margin-bottom: 10px;">
    <h2 style="margin: 0;">深空数能 Kimi K3.1 专项与协议缓存测试报告 - 构建 #${BUILD_NUMBER}</h2>
</div>
${envCheckFailed ? '<div style="background-color: #d32f2f; color: white; padding: 12px 15px; border-radius: 4px; margin-bottom: 12px;"><strong>环境检查未通过</strong>：代码同步/依赖安装/框架离线自检失败，本次构建未执行测试，请检查 WORK_DIR 与构建日志。</div>' : ''}
${connectivityFailed ? '<div style="background-color: #d32f2f; color: white; padding: 12px 15px; border-radius: 4px; margin-bottom: 12px;"><strong>预检未通过（通道配置 / 离线自检 / 连通性）</strong>：本次构建未执行测试，请检查 API_KEY 等构建参数（仓库 config/channels.yaml 不含密钥）或通道配置，详见构建日志。</div>' : ''}
${gitSyncFailed ? "<div style='background-color: #ff9800; color: white; padding: 12px 15px; border-radius: 4px; margin-bottom: 12px;'><strong>git pull 同步失败</strong>：本次测试基于旧代码 ${codeVer.githash} 执行（同步前 ${codeVer.gitbefore}），结果按旧代码口径，请知悉。</div>" : ''}
<h2>Jenkins 构建信息</h2>
<table>
    <tr><th>构建编号</th><td>#${BUILD_NUMBER}</td></tr>
    <tr><th>测试人员</th><td>${params.TESTER}</td></tr>
    <tr><th>通道</th><td>${params.CHANNEL}</td></tr>
    <tr><th>模型名称</th><td>${modelLabel}</td></tr>
    <tr><th>被测地址</th><td>${endpointLabel}</td></tr>
    <tr><th>服务描述</th><td>${params.DESCRIPTION ?: '(无)'}</td></tr>
    <tr><th>测试代码版本</th><td>${codeVer.githash ?: 'N/A'}${codeVer.gitsync ? "（git pull: ${codeVer.gitsync}）" : ''}</td></tr>
    <tr><th>总体结果</th><td style="color: ${bannerColor}; font-weight: bold;">${resultLabel}</td></tr>
    <tr><th>执行时间</th><td>${currentBuild.durationString}</td></tr>
    <tr><th>构建状态</th><td>${currentBuild.currentResult}</td></tr>
</table>
${suiteRowsHtml}
<p>本次构建生成的<strong>原生测试报告（HTML）已作为邮件附件</strong>发送（勾选几项套件即附几份）。附件文件名使用 ASCII 命名以规避部分邮件客户端中文附件名乱码，对应关系：<code>kimi_k3_1_capability_report</code> = K3.1 专项能力测试、<code>protocol_cache_tests_report</code> = 协议兼容与缓存测试、<code>cache_ttl_tests_report</code> = 缓存 TTL 测试（多份时追加 _2/_3 序号）。完整证据（.md / .jsonl / summary.json）已归档至 Jenkins 构建页 Artifacts。</p>
<p>Jenkins 构建地址: <a href="${env.BUILD_URL}">${env.BUILD_URL}</a></p>
<div class="email-footer">此邮件由 Jenkins 自动发送，请勿回复。</div>
</body>
</html>"""

                        // 原生 HTML 报告作为附件（拉取阶段已按套件复制为 ASCII 文件名，规避 email-ext 中文附件名编码 bug）
                        emailext(
                            subject: "[深空数能K3.1测试] ${params.CHANNEL} - 构建 #${BUILD_NUMBER} - ${resultLabel}",
                            body: emailBody,
                            to: "${params.RECIPIENTS}",
                            mimeType: 'text/html',
                            attachmentsPattern: "reports/${BUILD_NUMBER}/_attachments/*.html"
                        )
                    }
                }
            }
        }

        stage('清理旧构建') {
            steps {
                sshagent(credentials: ["${SSH_CREDENTIALS}"]) {
                    sh """
ssh -o StrictHostKeyChecking=no ${REMOTE_USER}@${REMOTE_HOST} << 'ENDSSH'
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
cd ${params.WORK_DIR}/builds/${params.TESTER.replaceAll('[^A-Za-z0-9._-]', '_')} 2>/dev/null || exit 0
# 目录层级 <build号>/：每个测试人员目录内只保留最近 20 个构建
ls -t | tail -n +21 | xargs -r rm -rf
ENDSSH"""
                }
            }
        }
    }

    post {
        always {
            archiveArtifacts artifacts: "reports/${env.BUILD_NUMBER}/**", excludes: "reports/${env.BUILD_NUMBER}/_attachments/**", allowEmptyArchive: true, fingerprint: true
        }
        cleanup {
            cleanWs()
        }
    }
}
