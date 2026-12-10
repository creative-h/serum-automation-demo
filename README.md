# Serum Automation Demo — Stock Management Desktop Automation

Remote desktop automation demo for **Serum** (`serum-automation-demo`). Eliminates manual copy-pasting over RDP by installing a one-time HTTP automation agent on the target desktop (`FOXIN-PC`) and controlling it remotely from your local workstation.

## Architecture

- **`agent/`** (runs once inside the active interactive RDP session on `FOXIN-PC`):
  - `GET /health` — Connectivity check
  - `GET /desktop-info` — Machine, RDP session, `StockManagementSystem.exe`, live menu items, and `SMSDB.accdb` metadata
  - `GET /users` — Extracts all users from `User List` (`dataGridView1`)
  - `GET /users/dropdowns` — Reads valid `cmb_Enabled` and `cmb_Role` options
  - `POST /users` — Creates a new user in `User Master` (`frm_user`), dismisses popups, and verifies the record in `User List`
- **`controller/`** (runs on your local machine with Python stdlib only—no extra packages required):
  - `client.py` — Fetches desktop/app details and triggers remote user creation via `X-API-Key` auth

---

## Step 1: One-Time Setup on Target Desktop (`FOXIN-PC`)

1. Copy the `agent\` folder from this repository to `C:\DesktopAutomationPOC\agent` on `FOXIN-PC` (or clone the repo on `FOXIN-PC`).
2. Open **PowerShell** (as Administrator so the Windows Firewall rule can be added) inside your active RDP session on `FOXIN-PC`:
   ```powershell
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
   cd C:\DesktopAutomationPOC\agent
   .\setup_agent.ps1
   ```
3. Note the **`AGENT_API_KEY`** and **`IPAddress`** printed by `setup_agent.ps1`.
4. Start the agent (keep this PowerShell window open inside the active unlocked RDP session so UI automation can access the GUI):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\start_agent.ps1
   ```

> **Important RDP Note:** UI automation requires an active, unlocked interactive Windows desktop session. Do not run `start_agent.ps1` as a Session 0 Windows Service.

---

## Step 2: Run Remotely from Your Controller Machine

1. Copy `controller\.env.example` to `controller\.env` and fill in the IP address and API key from Step 1:
   ```ini
   AGENT_URL=http://<FOXIN-PC-IP>:8765
   AGENT_API_KEY=<generated-key>
   ```
2. Check connectivity:
   ```powershell
   python controller/client.py health
   ```
3. Fetch **all desktop/application details + user list** into `output\desktop_info.json`, `output\users.json`, and `output\users.csv`:
   ```powershell
   python controller/client.py fetch-all
   ```
4. Trigger **new user creation** on the remote desktop directly from here:
   ```powershell
   python controller/client.py create-user --user-id "testuser4" --user-name "Test User 4" --password "Test@123" --enabled "Y" --role "Normal" --email "test4@example.com"
   ```
