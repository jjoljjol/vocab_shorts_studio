#!/usr/bin/env bash
# Vocab Shorts Studio — Mac / Linux 원클릭 실행
set -e
cd "$(dirname "$0")"

PY="python3"
command -v python3 >/dev/null 2>&1 || PY="python"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "Python 3가 필요합니다. https://www.python.org/downloads/ 에서 설치해 주세요."
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[1/3] 가상환경을 만듭니다 (.venv)"
  "$PY" -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "[2/3] 필요한 패키지를 설치합니다 (처음 한 번만 오래 걸립니다)"
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

echo "[3/3] 서버를 시작합니다 — 브라우저가 자동으로 열립니다"
exec python server.py --open
