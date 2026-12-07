#!/bin/bash
set -e
exec bash "$(cd "$(dirname "$0")" && pwd)/app/一键测试启动器/启动测试.command" "$@"
