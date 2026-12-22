#!/bin/bash
# Launch Hessenbot (mesh_bot) or utility scripts in the Python virtual environment.

cd "$(dirname "$0")"

if [[ ! -f "config.ini" ]]; then
    cp config.template config.ini
fi

if [[ -d "venv" ]]; then
    source venv/bin/activate
else
    echo "Virtual environment not found — create with: python3 -m venv venv && ./venv/bin/pip install -r requirements.txt"
    exit 1
fi

export REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
export HOME=$(pwd)

if [[ "$1" == mesh* ]]; then
    python3 mesh_bot.py
elif [[ "$1" == add* ]]; then
    python3 script/addFav.py
else
    echo "Usage: ./launch.sh mesh | add"
    echo "  mesh  — start Hessenbot (mesh_bot.py); public stats are the Flask portal ([webAdmin])"
    echo "  add   — run script/addFav.py (favorite nodes)"
    exit 1
fi

deactivate
