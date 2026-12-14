# Memory Hub · Personal Knowledge Archive

A personal knowledge base that runs on your own machine: `Markdown files are the source of truth, SQLite is a disposable index that can be rebuilt at any time`.
A web UI for humans, a `/v1/*` JSON API for AI agents and other tools.

> Online demo (frontend mock only, no real data): <https://37p98mowbxsdpvwuav7.traesite.cn>

[中文](README.md) | **English**

---

## Features

- **File-first**: one `.md` per note with YAML front matter, editable in any editor; delete the index and rebuild it with one click
- **Hybrid search**: FTS5 full text plus sqlite-vec vectors, fused with RRF; two-character Chinese words and unsegmented sentences both have fallbacks
- **AI ingest**: drop in raw text and get a generated title, summary, category and tags; when the model is unavailable it degrades to local rules and never loses your text
- **Built-in cloud sync**: talks to Jianguoyun or any WebDAV server directly, with two-way reconciliation, no sync client required
- **Consistent across devices**: deletions propagate, conflicts are backed up, a mass remote deletion is refused
- **Access control**: Bearer key, failed-attempt throttling, Host allowlist, CSP, one-click key rotation
- **Zero-build frontend**: a single HTML file with plain CSS/JS, no framework, no bundler; fonts come from Google Fonts and fall back to system fonts when blocked

---

## Quick start

Requires Python **3.10+** (3.11 / 3.12 / 3.13 recommended).

```powershell
git clone <your-repo-url> memory_hub
cd memory_hub

python -m venv .venv
.\.venv\Scripts\Activate.ps1        # macOS / Linux: source .venv/bin/activate
python -m pip install -r requirements.txt

python main.py
```

On startup the terminal prints:

```
==================================================================
  Memory Hub  ->  http://127.0.0.1:8765
  Access key:  mk_xxxxxxxxxxxxxxxxxxxxxxxx
  Written to:  ...\data\API_KEY.txt
  Direct link: http://127.0.0.1:8765/#k=mk_xxxxxxxxxxxxxxxxxxxxxxxx
  For agents:  Authorization: Bearer mk_xxxxxxxxxxxxxxxxxxxxxxxx
==================================================================
```

- Open <http://127.0.0.1:8765> and paste the key
- A link with `#k=<key>` skips the prompt (anything after `#` is never sent to the server)
- The key lives in browser sessionStorage only and disappears when the tab closes
- **Rotating the key**: left panel "⌘ Agent access" → "Rotate key"; the old key stops working immediately and `data/API_KEY.txt` is updated

---

## Project layout

```
memory_hub/
├── main.py                  # entry point: app wiring, middleware, startup reconciliation
├── config.yaml              # runtime config (listen address, port, storage paths)
├── requirements.txt
├── backend/
│   ├── store.py             # file-first note repository (CRUD + reconciliation)
│   ├── notes_fs.py          # Markdown render / parse / atomic write
│   ├── db.py                # SQLite + FTS5 + sqlite-vec index layer
│   ├── sync_engine.py       # WebDAV two-way reconciliation (tombstones / conflicts / delete guards)
│   ├── webdav.py            # minimal WebDAV client
│   ├── settings.py          # config read/write (atomic replace + corruption guard)
│   ├── auth.py              # Bearer verification + failure throttling
│   ├── ai/classifier.py     # OpenAI-compatible / Ollama / local rules
│   ├── embedding.py         # embedding model adapter
│   └── routes/              # notes / search / ingest / settings / admin / cloud
├── frontend/index.html      # single-file frontend (dark archive theme)
├── frontend-demo/           # build output: static interactive demo
├── scripts/
│   ├── build_demo.py        # generates the demo (fetches mocked, logic untouched)
│   └── memhub.ps1           # CLI wrapper: search / read / write / delete
├── skills/
│   └── memory-hub-knowledge/SKILL.md   # self-contained skill for other AI agents
├── deploy/
│   ├── entrypoint.sh                    # generates config.yaml from env vars in containers
│   ├── docker-compose.standalone.yml    # single container (NAS / LAN / local Docker)
│   ├── docker-compose.tunnel.yml        # Cloudflare Tunnel (no inbound ports)
│   ├── systemd/memory-hub.service       # Linux systemd unit
│   ├── macos/com.memoryhub.app.plist    # macOS launchd plist
│   └── windows/                         # Windows scheduled task (install / uninstall)
├── Dockerfile
├── docker-compose.yml       # cloud host: app + Caddy with automatic HTTPS
├── Caddyfile
└── tests/
```

---

## How data is stored

```
data/
├── notes/                     ← source of truth, one Markdown file per note
│   └── 00021-healthy-eating-basics.md
├── memory.db                  ← index (deletable, rebuilt from notes/)
├── settings.json              ← AI / sync config + access key
├── API_KEY.txt                ← current access key (plain text, easy for agents)
├── sync_state.json            ← cloud sync snapshot (etag + content hash)
├── logs/                      ← logs when running without a console (pythonw / autostart), 5 MB rolling
└── backups/                   ← .db snapshots, sync-conflicts/ copies
```

Note file format:

```markdown
---
id: 21
title: Healthy eating basics
category: Health
tags: ["diet", "habits"]
source: ai_ingest
created: 2026-12-12T02:11:03+00:00
updated: 2026-12-12T02:11:03+00:00
summary: Less oil and salt, drink more water.
---

(body)
```

`id` and the filename prefix form the index primary key — do not edit them by hand. Every other field is free to change; the index reconciles on startup.

`.gitignore` excludes `data/`, `docker-data/` and `.env`, so keys never reach the repository.

---

## Connecting an AI model (optional)

Fill it in under "⚙ AI settings" in the web UI; saving takes effect immediately, no restart:

- **Chat model**: any OpenAI-compatible endpoint (DeepSeek / Zhipu / Qwen / SiliconFlow / relays) or a local Ollama, LM Studio
- **Embedding model**: used for semantic search; without it search falls back to keywords
- Every field has a "Test connection" button that surfaces the server's real error
- Stored keys are shown as a masked tail only, never echoed in full

It also works with no model at all: ingest then classifies with local keyword rules.

---

## Cloud sync (WebDAV)

Skip the sync client and talk to Jianguoyun directly:

1. Jianguoyun web UI → account → security → **Add application password** (not your login password)
2. Settings page → "⇅ Data & sync": endpoint `https://dav.jianguoyun.com/dav/`, account, app password, remote folder
3. Unsure about the folder name? Click **"Browse remote"** and pick from the listing
4. "Test connection" → "Save"; choose an interval (5 minutes to daily) if you want automatic sync
5. Unsure what a sync would touch? Click **"Preview"** first: a read-only listing of how many files would be uploaded / downloaded / deleted / conflicted, without touching anything

Sync semantics:

| Situation | Behaviour |
| --- | --- |
| Local added / modified | uploaded to the remote |
| Remote added / modified | downloaded locally |
| Local deleted | deleted remotely (tombstone, never resurrected) |
| Remote deleted | deleted locally (only files that were not modified) |
| Changed on both sides | the newer mtime wins, the other copy goes to `data/backups/sync-conflicts/` |
| Either side is about to delete a file | the content is backed up to `data/backups/sync-deletions/` first; if the backup fails, nothing is deleted |
| A full sync contains deletions | a confirmation dialog appears first; nothing is deleted until you confirm |
| Remote lost more than half of its files at once | deletion propagation refused, guards against a broken remote wiping the archive |
| Remote listing fails | the whole round is abandoned and the local side is left alone (an unreadable remote is never treated as "everything was deleted") |
| `sync_state.json` is corrupted | renamed and kept for inspection; the baseline is rebuilt as a first sync |

You can also skip the built-in sync: put `data/notes/` inside Jianguoyun / OneDrive / Syncthing and point `storage.notes_dir` in `config.yaml` at it — pick one of the two, not both.

---

## Deployment

Same code, pick the install that matches where it runs; only the listen address, Host allowlist and storage paths differ:

| Option | Best for | Exposure | Data location | Entry point |
| --- | --- | --- | --- | --- |
| Run locally | casual use on your own machine | none | `data/` in the project | `python main.py` |
| Autostart | keep it running without launching it manually | none | `data/` in the project | `deploy/windows` `deploy/macos` `deploy/systemd` |
| LAN | phone, tablet, another computer on the same network | internal | `data/` | change `host` and `allowed_hosts` |
| NAS / home server | always-on, data stays with you | internal | host directory mount | `deploy/docker-compose.standalone.yml` |
| Cloud host + domain | reachable from anywhere | public HTTPS | Docker volume | `docker-compose.yml` |
| Cloudflare Tunnel | no public IP, no open ports | public HTTPS, zero inbound ports | host directory mount | `deploy/docker-compose.tunnel.yml` |
| Tailscale | a fixed set of your own devices | private network | your choice | install the client on the host |

**Not recommended**: serverless or static hosting for the backend. It needs a persistent local filesystem for Markdown and SQLite, and function instances have no durable disk; static hosting can only serve the `frontend-demo/` demo.

Choosing: an always-on NAS or mini PC at home → single container; public with a domain → cloud host + Caddy; public without exposing ports → Cloudflare Tunnel; only your own devices → Tailscale.

### Local

`python main.py`, listening on `127.0.0.1` only by default.

### Autostart

| Platform | How |
| --- | --- |
| Windows | `powershell -ExecutionPolicy Bypass -File deploy\windows\install-autostart.ps1` |
| macOS | copy `deploy/macos/com.memoryhub.app.plist` to `~/Library/LaunchAgents/`, fix the project path inside, then `launchctl load` |
| Linux | copy `deploy/systemd/memory-hub.service` to `/etc/systemd/system/`, fix the path, then `systemctl enable --now memory-hub` |

All three run `main.py` with the project's `.venv` Python, so moving the project means updating the path. Windows uses a scheduled task — no admin rights and no nssm required; remove it with `deploy\windows\uninstall-autostart.ps1`.

### LAN

```yaml
# config.yaml
server:
  host: 0.0.0.0
  port: 8765
  allowed_hosts:
    - 127.0.0.1
    - localhost
    - 192.168.1.20      # the IP others will use
```

### Public (your own domain and reverse proxy)

HTTPS is mandatory (the key is a plain Bearer token). The proxy must forward the Host header, and the domain must be listed in `allowed_hosts`.

```yaml
server:
  host: 127.0.0.1
  allowed_hosts: ["127.0.0.1", "localhost", "notes.example.com"]
```

### Cloud host + domain (Docker + Caddy)

```bash
cp .env.example .env      # set MH_DOMAIN=notes.example.com
docker compose up -d --build
docker compose logs app | grep "access key"     # key generated on first start
```

- Only Caddy exposes 80/443; the app container publishes no host port
- Certificates are issued and renewed automatically; data lives in the `mh_data` volume (`/app/data`)
- `deploy/entrypoint.sh` generates `config.yaml` from environment variables, so the image contains no local paths
- Works on amd64 and arm64 (sqlite-vec ships manylinux wheels); do not switch to an Alpine base — there are no musl wheels

Common commands:

```bash
docker compose logs -f app          # logs
docker compose restart app          # restart
docker compose down                 # stop (volume preserved)
```

### NAS / home server (single container)

Synology, QNAP, Raspberry Pi, an old laptop — no Caddy, no domain, one container.

```bash
# from the project root
docker compose -f deploy/docker-compose.standalone.yml up -d --build
```

By default it mounts `data/notes` (notes) and `docker-data` (index / config / key), both inside the project directory. To place them elsewhere, write into `.env`:

```dotenv
MH_NOTES_HOST_DIR=/volume1/docker/memory-hub/notes
MH_DATA_HOST_DIR=/volume1/docker/memory-hub/data
MH_PORT=8765
MH_ALLOWED_HOSTS=127.0.0.1,localhost,192.168.1.20
```

- Synology "Container Manager" can import this compose file directly; on QNAP use "Applications" → create
- Data sits in host directories, so a backup is a folder copy and deleting the container loses nothing
- arm64 (Raspberry Pi, some NAS) has prebuilt wheels; without an embedding model you only get keyword search anyway, and notes are unaffected

### Cloudflare Tunnel (no open inbound ports)

The server opens no inbound port; `cloudflared` dials out and Cloudflare handles certificates.

1. Cloudflare dashboard → Zero Trust → Networks → Tunnels → create a tunnel
2. Add a Public Hostname, e.g. `notes.example.com` → `http://app:8765`
3. Put the token and domain into `.env` at the project root:

```dotenv
CLOUDFLARE_TUNNEL_TOKEN=eyJh...
MH_DOMAIN=notes.example.com
```

4. Start it:

```bash
docker compose -f deploy/docker-compose.tunnel.yml up -d --build
```

The domain must be set in `MH_DOMAIN`: the tunnel forwards the original Host header and a missing entry is rejected by the Host allowlist with a 400.

### Tailscale (your own devices only)

Install the Tailscale client on the host, join your devices to the same tailnet, then use the 100.x address:

```yaml
# config.yaml
server:
  host: 0.0.0.0
  allowed_hosts: ["127.0.0.1", "localhost", "100.101.102.103"]   # output of tailscale ip -4
```

```bash
tailscale ip -4        # prints this machine's 100.x.y.z
```

There is no public entry point at all, so scanners cannot find it; `tailscale serve` adds an HTTPS name if you want one. Install the same client on your phone to open it anywhere.

### Packaging for distribution

**Do not zip the working directory**: `data/settings.json` holds API keys in plain text and `docker-data/` holds the access key and database — packaging them is publishing them.

Package from git, which by definition contains only tracked files:

```bash
git archive --format=zip -o memory-hub-0.4.0.zip HEAD
```

`data/`, `docker-data/`, `.env`, `.venv/` and `__pycache__/` are all untracked, so they never enter the archive.

---

## Static demo

See the UI without starting the backend:

```bash
python scripts/build_demo.py        # writes frontend-demo/index.html
```

How it works: it intercepts every `/v1/*` request at the `window.fetch` layer and returns fake data; not a line of business logic changes. It ships 8 sample notes, skips the key gate, and the export button returns a sample ZIP. The output can be dropped on any static host.

---

## HTTP API

Every endpoint requires:

```http
Authorization: Bearer <the key in data/API_KEY.txt>
```

Twenty failed verifications within 60 seconds trigger throttling (429); a valid key is never throttled.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/v1/health` | health check |
| POST | `/v1/search` | hybrid search (`q` / `top_k` / `category` / `tag`) |
| POST | `/v1/ingest` | raw text → classified note; pass `agent` to tag it and dedupe |
| GET | `/v1/notes` | paginated list, category/tag filters |
| POST | `/v1/notes` | create |
| GET | `/v1/notes/{id}` | detail |
| PUT | `/v1/notes/{id}` | update |
| DELETE | `/v1/notes/{id}` | delete (file + index) |
| GET | `/v1/settings` | read config (keys returned as a masked tail) |
| PUT | `/v1/settings` | update config / rotate the access key, effective immediately |
| POST | `/v1/settings/test` | test model connectivity (never reuses a stored upstream key) |
| POST | `/v1/settings/reindex` | rebuild the vector index in the background |
| GET | `/v1/settings/reindex/status` | reindex progress |
| POST | `/v1/sync/run` | trigger one cloud sync |
| POST | `/v1/sync/preview` | read-only preview: returns how many files would be uploaded / downloaded / deleted / conflicted, plus the list |
| GET | `/v1/sync/status` | sync state and last report |
| POST | `/v1/sync/test` | test WebDAV connectivity (the body may override url / account / folder, empty means use the saved ones) |
| GET | `/v1/sync/browse` | list remote folders |
| GET | `/v1/admin/stats` | note count, index rows, integrity |
| GET | `/v1/admin/export` | export a ZIP |
| POST | `/v1/admin/backup` | write a .db snapshot |
| POST | `/v1/admin/repair` | rebuild the full-text index |
| POST | `/v1/admin/sync` | reconcile files with the index |
| POST | `/v1/admin/rebuild-index` | rebuild everything from Markdown |

Examples:

```bash
curl -X POST http://127.0.0.1:8765/v1/search \
  -H "Authorization: Bearer mk_xxx" \
  -H "Content-Type: application/json" \
  -d '{"q":"retrieval plan","top_k":5}'
```

```python
import json, urllib.request, pathlib

KEY = pathlib.Path("data/API_KEY.txt").read_text(encoding="utf-8").strip()

def call(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        "http://127.0.0.1:8765" + path, data=data,
        headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"},
    )
    return json.loads(urllib.request.urlopen(req, timeout=10).read())

print(call("/v1/search", {"q": "robustness", "top_k": 3}))
```

---

### CLI wrapper

`scripts/memhub.ps1` wraps the endpoints above as commands; it runs on Windows PowerShell 5.1 and PowerShell 7:

```powershell
.\.scripts\memhub.ps1 search -Query "keyword" -TopK 5
.\.scripts\memhub.ps1 get -Id 4
.\.scripts\memhub.ps1 list -Limit 20 -FilterCategory Tech
.\.scripts\memhub.ps1 save -Title "Title" -Category Tech -Tags "a,b" -ContentFile .\note.md
.\.scripts\memhub.ps1 update -Id 4 -ContentFile .\note.md
.\.scripts\memhub.ps1 delete -Id 4 -Force
```

Key lookup order: the `MEMORY_HUB_KEY` environment variable → `%USERPROFILE%\.memory-hub\api-key.txt` → the repository's `data\API_KEY.txt`.
The service address defaults to `http://127.0.0.1:8765`; use `-BaseUrl` or the `MEMORY_HUB_BASE` environment variable for another host.
Deletion requires an explicit `-Force`.

---

## Backup and restore

| Situation | What to do |
| --- | --- |
| Index corrupted / deleted | delete `data/memory.db*` and restart; it rebuilds from `data/notes/` |
| Note file deleted by mistake | put it back into `data/notes/` from the cloud drive / backup / ZIP, then restart or click "Sync files" |
| Return to a snapshot | stop the service, copy `data/backups/*.db` over `data/memory.db` (and delete `-wal` / `-shm`) |
| Move to another computer | carry `data/notes/` (and `data/settings.json`) |
| Docker | `docker run --rm -v memory_hub_mh_data:/d -v $PWD:/out alpine tar czf /out/mh.tgz -C /d .` |

The Docker volume is named `<project-dir>_mh_data` by default; if unsure, run `docker volume ls | grep mh_data`.

The "Export" button in the UI downloads a ZIP of all notes.

---

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Tests use a temporary database and a temporary settings file, so `data/` is never touched.
The `MEMORY_HUB_SETTINGS` environment variable points at a different `settings.json`.

---

## Security notes

- Listens on `127.0.0.1` only by default; for anything public, put it behind HTTPS and configure `allowed_hosts`
- Keys are compared in constant time, failed attempts are throttled, and a valid key is never locked out
- Upstream API keys and WebDAV passwords are never echoed; the UI shows "saved + tail"
- "Test connection" never reuses a stored upstream key, and blocks cloud metadata addresses (169.254.*)
- `/docs` and `/openapi.json` are disabled; CSP / `X-Frame-Options: DENY` / `nosniff` are on by default
- `settings.json` contains plain-text keys; on a shared machine use full-disk encryption (BitLocker / FileVault / LUKS)

---

## FAQ

**Empty on first open?**
That is expected: there are no notes when `data/notes/` is empty.

**Forgot the key?**
Look at `data/API_KEY.txt`; if the file is gone, reset it with "Rotate key" on the settings page.

**Cannot find two-character Chinese words?**
FTS uses the trigram tokenizer, so three characters and up hit the index; two-character words degrade to a full-table LIKE (slower but accurate). Unsegmented sentences have a two-character sliding-window fallback.

**Note count does not match file count?**
Click "Sync files", or restart (reconciliation runs on startup).

**Port already in use?**
Change `server.port` in `config.yaml` and restart.

**Can I tighten the Windows ACL on `data/`?**
Not recommended. Once it is reduced to a single account, tools running as another identity (editors, sync clients, proxies) can no longer read the key or the database. For confidentiality use BitLocker instead.

---

## Known limitations

- Single process (uvicorn with one worker); multiple instances cannot share the same SQLite file; only one process may use a given `data/`, a second one is stopped at startup by `data/.instance.lock`
- Vector search depends on an external embedding service; without one only keyword search runs
- WebDAV sync reconciles whole files, so it is not suited to very large notes edited concurrently
- The `trigram` tokenizer cannot index two-character Chinese words; they degrade to fuzzy matching

---

## License

Released under the [MIT license](LICENSE).