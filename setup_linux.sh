#!/usr/bin/env bash
# Portable setup script for Antigravity WhatsApp Bridge & Web Control Panel (Linux).
# Checks prerequisites (Python 3.10+, venv/pip, agy CLI, .venv, requirements.txt, .env),
# offers to install missing items from the internet, and lets the user skip any step.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

ask_step() {
    local title="$1"
    local prompt="${2:-Proceed with this step?}"
    echo ""
    echo "=== ${title} ==="
    while true; do
        read -r -p "${prompt} [Y]es / [S]kip / [Q]uit (default: Y): " ans
        ans="${ans,,}"
        if [[ -z "$ans" || "$ans" == "y" || "$ans" == "yes" ]]; then
            return 0
        elif [[ "$ans" == "s" || "$ans" == "skip" ]]; then
            echo "  -> Skipped by user."
            return 1
        elif [[ "$ans" == "q" || "$ans" == "quit" ]]; then
            echo "Setup aborted."
            exit 0
        fi
    done
}

install_python_linux() {
    if command -v apt-get >/dev/null 2>&1; then
        sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
    elif command -v dnf >/dev/null 2>&1; then
        sudo dnf install -y python3 python3-pip
    elif command -v pacman >/dev/null 2>&1; then
        sudo pacman -Sy --noconfirm python python-pip
    else
        echo "No supported package manager (apt/dnf/pacman) found. Please install Python 3.10+ manually."
        return 1
    fi
}

echo "Antigravity WhatsApp Bridge - Portable Linux Setup"
echo "Working directory: $(pwd)"

# --- Step 1: Python 3.10+ & venv ---
python_ok=false
if command -v python3 >/dev/null 2>&1; then
    if python3 -c "import sys, venv; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>/dev/null; then
        echo "[OK] $(python3 --version) with venv module found."
        python_ok=true
    else
        echo "[WARN] python3 found, but Python 3.10+ with python3-venv is required."
    fi
fi

if [[ "$python_ok" == false ]]; then
    if ask_step "Step 1: Install Python 3 & venv" "Python 3.10+ (or python3-venv) is missing. Install via system package manager?"; then
        install_python_linux
    fi
fi

# --- Step 2: Antigravity CLI (agy) ---
if command -v agy >/dev/null 2>&1; then
    echo "[OK] agy CLI found at $(command -v agy)"
else
    if ask_step "Step 2: Antigravity CLI (agy)" "agy CLI was not found on PATH. Open/visit https://antigravity.google to install it?"; then
        echo "Please install agy from https://antigravity.google and sign in."
        if command -v xdg-open >/dev/null 2>&1; then
            xdg-open "https://antigravity.google" >/dev/null 2>&1 || true
        fi
        read -r -p "Press Enter after installing agy (or continue without it)..."
    fi
fi

# --- Step 3: Recreate .venv & install requirements ---
need_venv=true
if [[ -x ".venv/bin/python" ]]; then
    if .venv/bin/python -c "import fastapi, neonize, qrcode" 2>/dev/null; then
        echo "[OK] Existing .venv is healthy and dependencies are installed."
        need_venv=false
    fi
fi

if [[ "$need_venv" == true ]]; then
    if ask_step "Step 3: Python Virtual Environment (.venv)" "Create/rebuild .venv and install packages from requirements.txt?"; then
        if [[ -d ".venv" ]]; then
            echo "Removing stale .venv from previous machine..."
            rm -rf ".venv"
        fi
        python3 -m venv .venv
        .venv/bin/python -m pip install --upgrade pip
        .venv/bin/pip install -r requirements.txt
        echo "[OK] Dependencies installed in .venv."
    fi
fi

# --- Step 4: .env configuration ---
if [[ -f ".env" ]]; then
    echo "[OK] .env already exists."
elif [[ -f ".env.example" ]]; then
    if ask_step "Step 4: Environment File (.env)" "Create .env from .env.example?"; then
        cp .env.example .env
        read -r -p "Optional: enter ALLOWED_SENDERS phone (e.g. 15551234567) or press Enter to skip: " allowed
        if [[ -n "$allowed" ]]; then
            sed -i "s/^ALLOWED_SENDERS=.*/ALLOWED_SENDERS=${allowed}/" .env
        fi
        echo "[OK] Created .env."
    fi
fi

# --- Step 5: WhatsApp SQLite database check (populated vs fresh) ---
wa_db="whatsapp_local.sqlite3"
if [[ -f "$wa_db" ]]; then
    db_populated=false
    db_size=$(wc -c < "$wa_db" | tr -d ' ')
    if [[ "$db_size" -gt 0 ]] && command -v python3 >/dev/null 2>&1; then
        if python3 -c "import sqlite3, sys; conn=sqlite3.connect('$wa_db'); tbls=[r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\")]; sys.exit(0 if any(conn.execute(f'SELECT 1 FROM \"{t}\" LIMIT 1').fetchone() is not None for t in tbls) else 1)" 2>/dev/null; then
            db_populated=true
        fi
    elif [[ "$db_size" -gt 0 ]]; then
        db_populated=true
    fi

    if [[ "$db_populated" == true ]]; then
        echo ""
        echo "=== Step 5: Existing WhatsApp Database ==="
        echo "Found populated WhatsApp session database: ${wa_db} (${db_size} bytes)."
        while true; do
            read -r -p "[C]ontinue with existing / [B]ackup & start new / [S]kip (default: C): " db_ans
            db_ans="${db_ans,,}"
            if [[ -z "$db_ans" || "$db_ans" == "c" || "$db_ans" == "continue" ]]; then
                echo "  -> Continuing with existing WhatsApp database."
                break
            elif [[ "$db_ans" == "b" || "$db_ans" == "backup" ]]; then
                stamp=$(date +"%Y%m%d_%H%M%S")
                backup_path="${wa_db}.bak.${stamp}"
                mv "$wa_db" "$backup_path"
                echo "  -> Backed up to ${backup_path}. A fresh database will be created on QR link."
                break
            elif [[ "$db_ans" == "s" || "$db_ans" == "skip" ]]; then
                echo "  -> Skipped by user."
                break
            fi
        done
    else
        echo "[OK] Empty WhatsApp database file present; ready for new QR link."
    fi
fi

# --- Step 6: Launch server ---
if ask_step "Step 6: Start Web Control Panel" "Start server.py on http://127.0.0.1:8000 now?"; then
    if command -v xdg-open >/dev/null 2>&1; then
        (sleep 2 && xdg-open "http://127.0.0.1:8000" >/dev/null 2>&1) &
    fi
    exec .venv/bin/python server.py
else
    echo ""
    echo "Setup complete! Start anytime with: ./.venv/bin/python server.py"
fi
