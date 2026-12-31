# Multi-Tier Egress Provisioning & Operations Guide

This guide covers deploying and hardening the three coordinated egress tiers for `TopJobs`, `XpressJobs`, and `HNB` while keeping the other 21 portals, Discord webhooks, SMTP notifications, and GitHub API calls on direct connections.

> **Security Rule:** Never commit Worker secrets, proxy credentials, VPS IPs, or GitHub Actions runner registration tokens to git.

---

## Tier 1: Hardened Cloudflare Worker Relay (`infra/egress-relay/`)

1. Verify offline tests first:
   ```bash
   node --test infra/egress-relay/tests/worker.test.mjs
   ```
2. Generate a random 256-bit shared key:
   ```bash
   openssl rand -hex 32
   ```
3. Deploy the Worker and store `RELAY_SECRET`:
   ```bash
   cd infra/egress-relay
   npx wrangler login
   npx wrangler secret put RELAY_SECRET
   npx wrangler deploy
   ```
4. Add repository secrets in **GitHub → Settings → Secrets and variables → Actions → Secrets**:
   - `EGRESS_RELAY_URL`: `https://<worker-name>.<subdomain>.workers.dev`
   - `EGRESS_RELAY_SECRET`: exact value entered for `RELAY_SECRET`
5. Pre-flight check before CI:
   ```bash
   EGRESS_RELAY_URL="https://<worker-name>.<subdomain>.workers.dev" \
   EGRESS_RELAY_SECRET="<secret>" \
   ./venv/bin/python scripts/verify_egress.py --mode worker --mask-ip
   ```

---

## Tier 2: Authenticated Regional Non-Azure VPS Proxy (Singapore / India)

Choose a non-Azure VPS in **Singapore** or **India** (e.g., DigitalOcean, Linode/Akamai, Vultr, Hetzner Singapore, Oracle Cloud Singapore/Mumbai). Before installing a proxy, SSH into the VPS and test direct reachability:

```bash
python3 scripts/verify_egress.py --mode direct --mask-ip
```

Proceed only when all 4 targets (`topjobs_sdq`, `topjobs_hns`, `xpress_org`, `xpress_search`) return `PASS` (`HTTP 200`).

### Option A (Recommended): `3proxy` (SOCKS5 + Remote DNS + Domain Allowlist ACL)
1. Install `3proxy` and create a dedicated unprivileged user (`proxyuser`) and strong credentials:
   ```bash
   sudo apt-get update && sudo apt-get install -y 3proxy
   PROXY_PASS=$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 28)
   ```
2. Configure `/etc/3proxy/3proxy.cfg` locked **strictly** to `www.topjobs.lk` and `xpress.jobs` (port `443` only):
   ```text
   nserver 1.1.1.1
   nserver 8.8.8.8
   nscache 65536
   timeouts 1 5 30 60 180 1800 15 60
   auth strong
   users scraper:CL:<PROXY_PASS>

   # Strict destination allowlist — reject everything else
   allow scraper * www.topjobs.lk,xpress.jobs 443
   deny *

   # Bind SOCKS5 on a non-default high port (or Tailscale/WireGuard interface IP)
   socks -p10880 -i0.0.0.0
   ```
3. Harden systemd auto-restart (`/etc/systemd/system/3proxy.service.d/override.conf`):
   ```ini
   [Service]
   Restart=always
   RestartSec=5
   NoNewPrivileges=yes
   PrivateTmp=yes
   ProtectSystem=strict
   ```
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now 3proxy
   ```

### Option B: `tinyproxy` (HTTP CONNECT only) or `dante-server` (SOCKS5)
- **`tinyproxy`**: Set `BasicAuth <user> <strong-pass>`, `FilterDefaultDeny Yes`, `Filter "/etc/tinyproxy/allowlist"` containing `^www\.topjobs\.lk$` and `^xpress\.jobs$`, and `ConnectPort 443`.
- **`dante-server`**: Configure `socksmethod: username`, create a `nologin` Linux user, add `socks pass { from: 0.0.0.0/0 to: www.topjobs.lk port = 443 }` and `socks pass { from: 0.0.0.0/0 to: xpress.jobs port = 443 }`, followed by `socks block { from: 0.0.0.0/0 to: 0.0.0.0/0 }`.

### Firewall & Network Hardening
- Enable UFW default-deny inbound and allow only SSH + the proxy port (or restrict inbound strictly to a WireGuard/Tailscale interface if connecting from a private runner):
  ```bash
  sudo ufw default deny incoming
  sudo ufw default allow outgoing
  sudo ufw allow OpenSSH
  sudo ufw allow 10880/tcp
  sudo ufw enable
  ```
- Enable `fail2ban` and automatic security updates (`unattended-upgrades`).

### Store Proxy Secret & Verify
1. Store `PORTAL_EGRESS_PROXY_URL` in GitHub Secrets using `socks5h://` (ensures DNS resolves on the regional VPS rather than Azure):
   ```text
   socks5h://scraper:<PROXY_PASS>@<vps-ip-or-host>:10880
   ```
2. Verify Worker + VPS proxy side-by-side:
   ```bash
   EGRESS_RELAY_URL="..." EGRESS_RELAY_SECRET="..." PORTAL_EGRESS_PROXY_URL="socks5h://..." \
   ./venv/bin/python scripts/verify_egress.py --mode all --mask-ip
   ```
3. Optional GitHub Actions **Variables** (`Settings → Secrets and variables → Actions → Variables`):
   - `EGRESS_STRATEGY`: `auto` (default: `worker_then_vps`), `vps_then_worker`, `worker_only`, `vps_only`, or `direct`
   - `EGRESS_ROUTED_PORTALS`: `TopJobs,XpressJobs,HNB` (default)

---

## Tier 3: Non-Root Self-Hosted Regional VPS Runner (`[self-hosted, linux, vps-sg]`)

Running the workflow directly on the regional VPS eliminates proxy hops entirely (`egress_mode=self_hosted_vps`) while keeping automatic anti-double-proxy suppression even if Worker/VPS proxy secrets remain stored in GitHub.

### 1. One-Time OS Preparation (as `root` / `sudo`)
```bash
sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip git curl ca-certificates
# Create a dedicated non-root user for the runner
sudo useradd -m -s /bin/bash ghrunner
# Install Playwright Chromium system libraries once as root
sudo -u ghrunner bash -c 'python3 -m venv /tmp/pw-deps && /tmp/pw-deps/bin/pip install playwright'
sudo /tmp/pw-deps/bin/playwright install-deps chromium
sudo rm -rf /tmp/pw-deps
```

### 2. Outbound-Only Firewall Posture
When using the VPS solely as a self-hosted runner (no inbound proxy needed):
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow OpenSSH
sudo ufw enable
```

### 3. Register & Install Non-Root Systemd Service
1. In GitHub: **Settings → Actions → Runners → New self-hosted runner** (Linux x64).
2. As `ghrunner`:
   ```bash
   sudo -iu ghrunner
   mkdir -p ~/actions-runner && cd ~/actions-runner
   # Download & verify the runner tarball from GitHub instructions, then configure with labels:
   ./config.sh --url https://github.com/<owner>/<repo> --token <REGISTRATION_TOKEN> \
     --name vps-sg-scraper --labels vps-sg --unattended
   exit
   ```
3. Install and start as a systemd service running under `ghrunner`:
   ```bash
   cd /home/ghrunner/actions-runner
   sudo ./svc.sh install ghrunner
   sudo ./svc.sh start
   sudo ./svc.sh status
   ```

### 4. Switching Runners & Maintenance Fallback
- **Normal operation on GitHub-hosted (`ubuntu-latest`)**: Leave repo variable `SCRAPER_RUNNER_MODE` unset or set to `github-hosted`.
- **Switch scheduled runs to regional VPS**: Set repo variable `SCRAPER_RUNNER_MODE=self-hosted`.
- **Instant maintenance fallback (zero code changes)**:
  - Set `SCRAPER_RUNNER_MODE=github-hosted` in repo variables, **or**
  - Trigger **Actions → Internship Job Scraper → Run workflow** with `runner_target=github-hosted` (or `self-hosted` for a one-off test).
- Every run still executes `https://ipinfo.io/json` so `run-summary.html` and Discord always verify the live egress ASN/country (regional VPS vs. Azure `AS8075`).
