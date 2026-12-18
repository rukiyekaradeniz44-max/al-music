#!/usr/bin/env bash
set -e

echo "AL MUSIC kuruluyor ve başlatılıyor..."

if ! command -v python3 >/dev/null 2>&1; then
  echo "HATA: python3 bulunamadı. Lütfen Python 3.10+ kurun."
  exit 1
fi

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

source .venv/bin/activate
pip install -r requirements.txt
echo ""
echo "Tarayıcınızda http://localhost:8000 adresini açın."
python3 server.py
