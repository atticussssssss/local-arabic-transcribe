#!/bin/bash
cd "$(dirname "$0")" || exit 1
.venv/bin/python run.py "$@"
code=$?
if [ $code -eq 0 ] && command -v open >/dev/null; then open outputs; fi
if [ -t 0 ]; then read -r -n 1 -p "按任意键关闭"; echo; fi
exit $code
