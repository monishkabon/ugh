# Egress Relay Cloudflare Worker (`infra/egress-relay/`)

Minimal, authenticated, SSRF-hardened HTTP `GET` relay strictly allowlisted to `www.topjobs.lk` and `xpress.jobs`.

## Prerequisites
- Cloudflare account (Free tier supported)
- Node.js 20+ (`npx wrangler`)

## Local Offline Tests
```bash
node --test infra/egress-relay/tests/worker.test.mjs
```

## Deploy & Provision Secrets
1. Authenticate Wrangler:
   ```bash
   cd infra/egress-relay
   npx wrangler login
   ```
2. Generate a strong shared secret (never commit it):
   ```bash
   openssl rand -hex 32
   ```
3. Store `RELAY_SECRET` in Cloudflare Workers:
   ```bash
   npx wrangler secret put RELAY_SECRET
   ```
4. Deploy the Worker:
   ```bash
   npx wrangler deploy
   ```
5. Copy the deployed `https://<worker>.<subdomain>.workers.dev` URL and the secret into GitHub repository secrets:
   - `EGRESS_RELAY_URL` = deployed Worker HTTPS URL
   - `EGRESS_RELAY_SECRET` = exact value set in `RELAY_SECRET`
6. Verify before enabling in CI:
   ```bash
   EGRESS_RELAY_URL="https://<worker>.<subdomain>.workers.dev" \
   EGRESS_RELAY_SECRET="<secret>" \
   ./venv/bin/python scripts/verify_egress.py --mode worker --mask-ip
   ```

## Security Guarantees
- Rejects missing/invalid `X-Relay-Key` with `HTTP 401` before any upstream fetch.
- Rejects non-`GET` methods (`405`), malformed/extra query params (`400`), non-HTTPS schemes, embedded credentials, explicit ports, IP literals, lookalike hosts, and non-allowlisted hosts (`403` with `X-Relay-Error: target_rejected`).
- Re-validates every redirect (`3xx`, max 3 hops) against the exact allowlist without forwarding `X-Relay-Key`.
- Strips `X-Relay-Key`, `Cookie`, `Authorization`, hop-by-hop, and `CF-*`/`X-Forwarded-*` headers before calling upstream.
- Preserves raw upstream bytes (`ArrayBuffer`) and diagnostic headers (`content-type`, `server`, `retry-after`, `cf-ray`) with `X-Relay-Mode: cf-worker`, `X-Relay-Upstream-Status`, and `X-Relay-Elapsed-Ms`.
