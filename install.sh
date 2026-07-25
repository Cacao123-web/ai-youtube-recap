#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
command -v python3 >/dev/null || { echo "Cần Python 3.11+"; exit 1; }
command -v ffmpeg >/dev/null || echo "Cảnh báo: cần cài FFmpeg bằng package manager."
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp -n .env.example .env || true
