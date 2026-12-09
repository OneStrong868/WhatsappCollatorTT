# Antigravity WhatsApp Bridge

Connect Google Antigravity (`agy` CLI) to your mobile phone via **WhatsApp** using the official **Meta WhatsApp Business Cloud API** or **Twilio WhatsApp**.

## Features

- **Persistent conversations**: Maps each WhatsApp phone number to an `agy` `conversation_id` in `sessions.json` so follow-up messages continue the same thread.
- **Slash commands from WhatsApp**:
  - `/new` or `/reset` — Start a fresh Antigravity conversation
  - `/status` — View active conversation ID, mode, model, and working directory
  - `/mode <auto|accept-edits|plan>` — Change execution mode
  - `/help` — Show available commands
- **Security**:
  - `ALLOWED_SENDERS` allowlist restricts who can run Antigravity on your machine.
  - Verifies `X-Hub-Signature-256` (Meta) and `X-Twilio-Signature` (Twilio) when configured.
- **Automatic chunking**: Splits long responses into WhatsApp-safe message chunks.

---

## 1. Setup

### Portable Setup on a New Machine (Recommended)
- **Windows:** Run `.\setup_windows.ps1` (if blocked by execution policy: `powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1`)
- **Linux:** Run `chmod +x setup_linux.sh && ./setup_linux.sh`

Both scripts check **Python 3.10+** and **`agy` CLI**, offer to install missing prerequisites, rebuild `.venv` from `requirements.txt`, initialize `.env`, check `whatsapp_local.sqlite3`, and let you **skip (`S`)** any step.

### Manual Setup
1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Edit `.env` and set **`ALLOWED_SENDERS`** to your phone number with country code (digits only, e.g. `15551234567`).
3. Make sure `agy` is authenticated on this PC (`agy` in a terminal).

---

## 2. Choose Your WhatsApp Provider

### Option A: Meta WhatsApp Business Cloud API (Free Tier)

1. Go to [Meta for Developers](https://developers.facebook.com/) and create an App -> **Other** -> **Business** -> add **WhatsApp**.
2. In **WhatsApp -> API Setup**, copy:
   - **Temporary (or Permanent) Access Token** -> `META_ACCESS_TOKEN`
   - **Phone number ID** -> `META_PHONE_NUMBER_ID`
   - Add your personal phone number under **To** (test recipient) and verify it via WhatsApp.
3. Set `WHATSAPP_PROVIDER=meta` and `META_VERIFY_TOKEN=antigravity_verify_token` in `.env` (optionally set `META_APP_SECRET` from **App Settings -> Basic**).
4. Start the local server (step 3) and expose it with a tunnel (step 4).
5. In **WhatsApp -> Configuration -> Webhook**:
   - **Callback URL**: `https://<your-tunnel-domain>/webhook`
   - **Verify token**: `antigravity_verify_token`
   - Subscribe to the **`messages`** webhook field.

### Option B: Twilio WhatsApp Sandbox (Fastest to Test)

1. Create a free account at [Twilio](https://www.twilio.com/) and open **Messaging -> Try it out -> Send a WhatsApp message**.
2. Send the join code from your phone's WhatsApp to Twilio's sandbox number (`+1 415 523 8886`).
3. In `.env`, set:
   - `WHATSAPP_PROVIDER=twilio`
   - `TWILIO_ACCOUNT_SID=...`
   - `TWILIO_AUTH_TOKEN=...`
   - `TWILIO_WHATSAPP_FROM=whatsapp:+14155238886`
4. Start the local server and expose it with a tunnel.
5. In **Sandbox settings**, set **"When a message comes in"** to:
   `https://<your-tunnel-domain>/twilio/webhook` (HTTP POST).

### Option C: 100% Local via Linked Devices (QR Code, No Meta/Twilio/Tunnel)

Connects directly to your personal WhatsApp account using `neonize` (like WhatsApp Web).

1. Run the local bridge:
   ```powershell
   .\.venv\Scripts\python.exe local_whatsapp.py
   ```
2. On first run, scan the QR code printed in your terminal using **WhatsApp -> Settings -> Linked Devices -> Link a Device**.
3. Open your **"Message Yourself"** chat in WhatsApp on your phone and send a message (e.g., `/help` or any prompt for Antigravity).
4. Session credentials are saved locally in `whatsapp_local.sqlite3` so you won't need to re-scan on restart.

> **Note:** Uses the unofficial WhatsApp Web protocol (`neonize`), which is great for personal/local use but carries WhatsApp's standard Linked Devices ToS caveats.

### Option D: Group List Manager & Auto-Collator (`group_collator.py`)

Watches specific lists of WhatsApp groups and automatically triggers actions when new messages arrive (e.g., forwarding/collating them into one destination chat).

1. Run the collator:
   ```powershell
   .\.venv\Scripts\python.exe group_collator.py
   ```
2. **First-run wizard** (also available via `--setup` or `--manage`):
   - Lists all joined groups **one at a time** so you can create new lists or add them to existing saved lists in `collator_config.json`.
   - Lets you choose from all trigger actions (`forward`, `digest`, `agy_reply`, `react_emoji`, `log_file`).
   - Lets you pick receivers from **existing previous chats** (self-chat, groups, contacts) and/or **manually enter phone numbers or JIDs**.

## 3. Run the Web Control Panel & Webhook Server

Start the unified FastAPI server using the `.venv` launcher:
- **Windows:** Double-click `start_server.bat` or run `.\start_server.bat`
- **Linux/macOS:** Run `./start_server.sh`
- **Manual:**
  ```powershell
  .\.venv\Scripts\python.exe server.py
  ```

### Run Automatically on Windows Boot / Startup
Run `install_windows_startup.bat` to register a Windows Task Scheduler job (`WhatsAppCollatorServer`) that launches `start_server.bat` automatically:
- **Standard (double-click):** Registers the server to start automatically when you log on to Windows (no Administrator privileges required).
- **Pre-login boot:** Right-click `install_windows_startup.bat` -> **Run as administrator** to register it as an `AtStartup` task running at Windows boot before logon.
- **Uninstall:** Run `.\install_windows_startup.bat uninstall` in a terminal to remove the scheduled task.

Open **`http://127.0.0.1:8000`** in your browser to access the full **Web Control Panel**:
- **Connection & Bridge**: Connect local WhatsApp via live QR code, toggle the Local Antigravity Bridge, and monitor Meta/Twilio webhooks & live activity.
- **Group Lists & Collator**: Step through joined groups one at a time, manage lists, and attach trigger rules (`forward`, `digest`, `agy_reply`, `react_emoji`, `log_file`) with existing-chat or manual receiver selection.
- **Backup Group URLs**: Export all admin group `https://chat.whatsapp.com/...` invite links and download `group_links.txt`.
- **Settings & Console**: Edit `.env`, manage `sessions.json`, test `agy` prompts, and stream server logs.
- **Top-Right `README` Button**: Opens this guide inside the web app.

---

## 4. Server Deployment (Nginx / Apache 2.4)

1. Copy the project to your server (e.g. `/opt/antigravity-whatsapp`) and create `.venv` (`pip install -r requirements.txt`).
2. Set `WEB_ADMIN_TOKEN` in `.env` (or configure HTTP Basic Auth in Nginx/Apache) and bind Uvicorn to `127.0.0.1:8000`.
3. Install the systemd service from `deploy/antigravity-whatsapp.service`.
4. Use `deploy/nginx.conf` (with `proxy_buffering off` for `/api/events` SSE) or `deploy/apache.conf` (with `flushpackets=on`), then enable HTTPS via Certbot.

---

## 5. Expose Locally with a Tunnel (for Meta/Twilio Webhooks)

Install either [Cloudflare Tunnel (`cloudflared`)](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) or [ngrok](https://ngrok.com/):

```powershell
# Using Cloudflare Quick Tunnel (no account required):
cloudflared tunnel --url http://localhost:8000

# OR using ngrok:
ngrok http 8000
```

Use the generated `https://...` URL as your webhook Callback URL in Meta or Twilio.
