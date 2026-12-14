# Memory Hub · 记忆档案馆

**中文** | [English](README.en.md)

一个跑在自己机器上的个人知识库：**Markdown 文件是真相源，SQLite 只是可随时重建的索引**。
网页给人用，`/v1/*` 接口给 AI 和其他 Agent 用。

> 在线演示（纯前端 mock，不含真实数据）：<https://37p98mowbxsdpvwuav7.traesite.cn>

---

## 特性

- **文件优先**：一篇笔记一个 `.md`，带 YAML front matter，任何编辑器都能改；索引删了能一键重建
- **混合检索**：FTS5 全文 + sqlite-vec 向量，RRF 融合排序；中文两字词、无空格长句都有兜底
- **AI 入库**：丢一段原始文本，自动起标题、写摘要、判分类、打标签；模型不可用时降级本地规则，文本不丢
- **内置云同步**：直接对接坚果云 / 任意 WebDAV，双向对账，不依赖网盘客户端
- **多端一致**：删除会传播、冲突会备份、远端大批消失时拒绝删库
- **访问控制**：Bearer 密钥、失败限流、Host 白名单、CSP，一键更换密钥
- **零构建前端**：单文件 HTML + 原生 CSS/JS，不用框架、不打包；字体走 Google Fonts，加载失败自动退回系统字体

---

## 快速开始

需要 Python **3.10+**（推荐 3.11 / 3.12 / 3.13）。

```powershell
git clone <your-repo-url> memory_hub
cd memory_hub

python -m venv .venv
.\.venv\Scripts\Activate.ps1        # macOS / Linux: source .venv/bin/activate
python -m pip install -r requirements.txt

python main.py
```

启动后终端会打印：

```
==================================================================
  Memory Hub  ->  http://127.0.0.1:8765
  访问密钥: mk_xxxxxxxxxxxxxxxxxxxxxxxx
  已写入:   ...\data\API_KEY.txt
  直接登录: http://127.0.0.1:8765/#k=mk_xxxxxxxxxxxxxxxxxxxxxxxx
  其他 Agent:  Authorization: Bearer mk_xxxxxxxxxxxxxxxxxxxxxxxx
==================================================================
```

- 浏览器打开 <http://127.0.0.1:8765>，粘贴密钥即可
- 带 `#k=密钥` 的链接可免手输（`#` 后的内容不会发送给服务器）
- 密钥只存在浏览器 sessionStorage，关闭标签页即失效
- **更换密钥**：左侧「⌘ Agent 接入」→「更换密钥」，旧密钥立即失效，`data/API_KEY.txt` 同步更新

---

## 项目结构

```
memory_hub/
├── main.py                  # 入口：装配 app、中间件、启动同步线程
├── config.yaml              # 启动配置（监听地址、端口、存储路径）
├── requirements.txt
├── backend/
│   ├── store.py             # 文件优先的笔记仓库（增删改 + 对账）
│   ├── notes_fs.py          # Markdown 渲染 / 解析 / 原子写入
│   ├── db.py                # SQLite + FTS5 + sqlite-vec，索引层
│   ├── sync_engine.py       # WebDAV 双向对账（墓碑 / 冲突 / 删除保护）
│   ├── webdav.py            # 极简 WebDAV 客户端
│   ├── settings.py          # 配置读写（原子替换 + 损坏保护）
│   ├── auth.py              # Bearer 校验 + 失败限流
│   ├── ai/classifier.py     # OpenAI 兼容 / Ollama / 本地规则
│   ├── embedding.py         # 向量模型适配
│   └── routes/              # notes / search / ingest / settings / admin / cloud
├── frontend/index.html      # 单文件前端（深色档案馆主题）
├── frontend-demo/           # 构建产物：静态交互演示版
├── scripts/
│   ├── build_demo.py        # 生成演示版（fetch 层 mock，逻辑不改）
│   └── memhub.ps1           # 命令行封装：检索 / 读写 / 删除
├── skills/
│   └── memory-hub-knowledge/SKILL.md   # 给其他 AI / Agent 的通用技能说明（自包含）
├── deploy/
│   ├── entrypoint.sh                    # 容器启动时按环境变量生成 config.yaml
│   ├── docker-compose.standalone.yml    # 单容器（NAS / 局域网 / 本机 Docker）
│   ├── docker-compose.tunnel.yml        # Cloudflare Tunnel（不开入站端口）
│   ├── systemd/memory-hub.service       # Linux 常驻服务
│   ├── macos/com.memoryhub.app.plist    # macOS launchd
│   └── windows/                         # Windows 计划任务（装机自启 / 卸载）
├── Dockerfile
├── docker-compose.yml       # 云主机：应用 + Caddy 自动 HTTPS
├── Caddyfile
└── tests/
```

---

## 数据怎么存

```
data/
├── notes/                     ← 真相源，一篇一个 Markdown
│   └── 00021-健康饮食的几条建议.md
├── memory.db                  ← 索引（可删，能从 notes/ 重建）
├── settings.json              ← AI / 同步配置 + 访问密钥
├── API_KEY.txt                ← 当前访问密钥（明文，方便 Agent 读取）
├── sync_state.json            ← 云同步快照（etag + 内容哈希）
├── logs/                      ← 无控制台运行时（pythonw / 开机自启）的日志，超 5MB 滚动
└── backups/                   ← .db 快照、sync-conflicts/ 冲突副本
```

笔记文件格式：

```markdown
---
id: 21
title: 健康饮食的几条建议
category: 健康
tags: ["饮食", "习惯"]
source: ai_ingest
created: 2026-12-12T02:11:03+00:00
updated: 2026-12-12T02:11:03+00:00
summary: 少油少盐，多喝水。
---

（正文）
```

`id` 和文件名前缀决定索引主键，不要手改；其余字段随意编辑，启动时会自动对账。

`.gitignore` 已排除 `data/`、`docker-data/`、`.env`，密钥不会进仓库。

---

## 接 AI（可选）

网页左侧「⚙ AI 设置」里填，保存即生效，无需重启：

- **对话模型**：任意 OpenAI 兼容接口（DeepSeek / 智谱 / 通义 / 硅基流动 / 中转站）或本地 Ollama、LM Studio
- **向量模型**：用于语义检索；不启用也能用，只走关键词
- 每项都有「测试连接」，失败会显示服务端返回的真实原因
- 已保存的 Key 只显示尾号，不回显明文

不配模型也能用：入库走本地关键词规则自动分类。

---

## 云端同步（WebDAV）

不装网盘客户端，直接对接坚果云：

1. 坚果云网页 → 账户信息 → 安全选项 → **添加应用密码**（不是登录密码）
2. 设置页「⇅ 数据与同步」填：地址 `https://dav.jianguoyun.com/dav/`、账号、应用密码、远端目录
3. 不确定目录名就点 **「浏览云端」** 直接从远端列表里选
4. 「测试连接」→「保存配置」；需要自动同步就选间隔（5 分钟 ~ 每天）
5. 不确定会动什么就先点 **「预览」**：只读列出本轮将上传 / 下载 / 删除 / 冲突的数量，不碰任何文件

同步语义：

| 场景 | 行为 |
| --- | --- |
| 本地新增 / 修改 | 上传远端 |
| 远端新增 / 修改 | 下载本地 |
| 本地删除 | 删除远端（墓碑机制，不会复活） |
| 远端删除 | 删除本地（未改过的文件才删） |
| 两端都改 | 修改时间新者胜，旧的备份到 `data/backups/sync-conflicts/` |
| 任意一侧要删文件 | 删前先把内容备份到 `data/backups/sync-deletions/`，备份失败就不删 |
| 完整同步前有删除动作 | 先弹确认框，确认后才执行 |
| 远端一次性少一半以上 | 拒绝删除传播，防网盘故障清库 |
| 远端目录读取失败 | 整轮放弃、不动本地（不会把「读不到」当成「全被删了」） |
| `sync_state.json` 损坏 | 改名留档并提示，按首次同步重建基线 |

也可以不用内置同步，把 `data/notes/` 放进坚果云 / OneDrive / Syncthing 目录，改 `config.yaml` 的 `storage.notes_dir` 指过去——两种方式二选一。

---

## 部署

同一套代码，按「跑在哪」选装法，差别只在监听地址、Host 白名单和存储路径：

| 方式 | 适合 | 对外暴露 | 数据位置 | 入口 |
| --- | --- | --- | --- | --- |
| 本机直接跑 | 自己电脑随手用 | 无 | 项目内 `data/` | `python main.py` |
| 开机自启 | 想一直挂着、不想每次手动开 | 无 | 项目内 `data/` | `deploy/windows` `deploy/macos` `deploy/systemd` |
| 局域网 | 手机、平板、另一台电脑同网访问 | 内网 | `data/` | 改 `host` 与 `allowed_hosts` |
| NAS / 家庭服务器 | 7×24 常开，数据自己拿着 | 内网 | 宿主机目录挂载 | `deploy/docker-compose.standalone.yml` |
| 云主机 + 域名 | 想在任意地点打开 | 公网 HTTPS | Docker 卷 | `docker-compose.yml` |
| Cloudflare Tunnel | 家宽没公网 IP、不想开端口 | 公网 HTTPS，零入站端口 | 宿主机目录挂载 | `deploy/docker-compose.tunnel.yml` |
| Tailscale | 只给固定几台设备用 | 私有网络 | 任选 | 宿主机装客户端 |

**不建议**：Serverless / 纯静态托管跑后端。它需要持久的本地文件系统存 Markdown 和 SQLite，函数实例没有持久盘；静态托管只能放 `frontend-demo/` 演示版。

选型：家里有常开的 NAS 或小主机 → 单容器；要公网且有域名 → 云主机 + Caddy；要公网但不想暴露端口 → Cloudflare Tunnel；只给自己几台设备 → Tailscale。

### 本机

`python main.py`，默认只监听 `127.0.0.1`。

### 开机自启

| 平台 | 做法 |
| --- | --- |
| Windows | `powershell -ExecutionPolicy Bypass -File deploy\windows\install-autostart.ps1` |
| macOS | 拷 `deploy/macos/com.memoryhub.app.plist` 到 `~/Library/LaunchAgents/`，改掉里面的项目路径，再 `launchctl load` |
| Linux | 拷 `deploy/systemd/memory-hub.service` 到 `/etc/systemd/system/`，改掉路径后 `systemctl enable --now memory-hub` |

三个文件都是「用项目内 `.venv` 的 Python 直接跑 `main.py`」，项目搬家后要同步改路径。Windows 用计划任务实现，不需要管理员权限也不需要装 nssm；取消用 `deploy\windows\uninstall-autostart.ps1`。

### 局域网

```yaml
# config.yaml
server:
  host: 0.0.0.0
  port: 8765
  allowed_hosts:
    - 127.0.0.1
    - localhost
    - 192.168.1.20      # 别人访问时用的 IP
```

### 公网（自备域名与反向代理）

必须套 HTTPS（密钥是明文 Bearer token）；反代要透传 Host，并把域名写进 `allowed_hosts`。

```yaml
server:
  host: 127.0.0.1
  allowed_hosts: ["127.0.0.1", "localhost", "notes.example.com"]
```

### 云主机 + 域名（Docker + Caddy）

```bash
cp .env.example .env      # 填 MH_DOMAIN=notes.example.com
docker compose up -d --build
docker compose logs app | grep 访问密钥     # 首次启动生成的密钥
```

- 只有 Caddy 对外暴露 80/443，应用容器不映射宿主端口
- 证书自动申请续期，数据落在 `mh_data` 卷（`/app/data`）
- `deploy/entrypoint.sh` 会在启动时按环境变量生成 `config.yaml`，镜像内不含本机路径
- amd64 / arm64 都能装（sqlite-vec 提供 manylinux 轮子）；不要换 Alpine 基础镜像，musl 下没有轮子

常用命令：

```bash
docker compose logs -f app          # 看日志
docker compose restart app          # 重启
docker compose down                 # 停止（卷保留）
```

### NAS / 家庭服务器（单容器）

群晖、威联通、树莓派、旧笔记本都适用：不要 Caddy、不要域名，一个容器跑起来。

```bash
# 项目根目录执行
docker compose -f deploy/docker-compose.standalone.yml up -d --build
```

默认挂载 `data/notes`（笔记）和 `docker-data`（索引 / 配置 / 密钥），都在项目目录内。要放到别的盘就写进 `.env`：

```dotenv
MH_NOTES_HOST_DIR=/volume1/docker/memory-hub/notes
MH_DATA_HOST_DIR=/volume1/docker/memory-hub/data
MH_PORT=8765
MH_ALLOWED_HOSTS=127.0.0.1,localhost,192.168.1.20
```

- 群晖「Container Manager」可以直接导入这个 compose 文件；威联通用「应用程序」→ 创建
- 数据在宿主机目录里，备份就是拷文件夹，容器删了也不丢
- arm64（树莓派、部分 NAS）也有预编译轮子；但没有向量模型时本来就只走关键词检索，不影响笔记

### Cloudflare Tunnel（不想开公网端口）

服务器不开放任何入站端口，由 `cloudflared` 主动向外建连，Cloudflare 负责证书。

1. Cloudflare 后台 → Zero Trust → Networks → Tunnels → 创建隧道
2. 添加 Public Hostname，例如 `notes.example.com` → `http://app:8765`
3. 把 Token 和域名写进项目根目录 `.env`：

```dotenv
CLOUDFLARE_TUNNEL_TOKEN=eyJh...
MH_DOMAIN=notes.example.com
```

4. 启动：

```bash
docker compose -f deploy/docker-compose.tunnel.yml up -d --build
```

域名必须填进 `MH_DOMAIN`：隧道会透传原始 Host，漏配会被 Host 白名单拦成 400。

### Tailscale（只给自己几台设备）

宿主机装 Tailscale 客户端，设备加入同一个 tailnet，然后直接访问它的 100.x 地址：

```yaml
# config.yaml
server:
  host: 0.0.0.0
  allowed_hosts: ["127.0.0.1", "localhost", "100.101.102.103"]   # 填 tailscale ip -4 的输出
```

```bash
tailscale ip -4        # 拿到这台机器的 100.x.y.z
```

好处是完全没有公网入口，别人扫不到；想再要个 HTTPS 域名可以用 `tailscale serve`。手机装同一个客户端就能随时打开。

### 打包分发

**不要直接压缩工作目录**：`data/settings.json` 里有模型 Key 明文，`docker-data/` 里有访问密钥和数据库，压进去就等于公开。

用 git 打包，天然只含被跟踪的文件：

```bash
git archive --format=zip -o memory-hub-0.4.0.zip HEAD
```

`data/`、`docker-data/`、`.env`、`.venv/`、`__pycache__/` 都不在版本库里，所以不会进包。

---

## 静态演示版

不启动后端也能看界面：

```bash
python scripts/build_demo.py        # 生成 frontend-demo/index.html
```

原理：在 `window.fetch` 这一层拦截全部 `/v1/*` 请求并返回假数据，其余业务逻辑一行不改；内置 8 条示例笔记，跳过密钥门，导出返回示例 ZIP。产物可丢到任何静态托管。

---

## HTTP 接口

所有接口都需要：

```http
Authorization: Bearer <data/API_KEY.txt 里的密钥>
```

连续 20 次校验失败会在 60 秒内限流（429），持正确密钥不受影响。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/v1/health` | 健康检查 |
| POST | `/v1/search` | 混合检索（`q` / `top_k` / `category` / `tag`） |
| POST | `/v1/ingest` | 原始文本 → 自动分类入库；带 `agent` 时打 `agent:<名字>` 标签并查重，相似度高则更新原笔记 |
| GET | `/v1/notes` | 分页列表，支持分类/标签过滤 |
| POST | `/v1/notes` | 新建 |
| GET | `/v1/notes/{id}` | 详情 |
| PUT | `/v1/notes/{id}` | 修改 |
| DELETE | `/v1/notes/{id}` | 删除（文件 + 索引） |
| GET | `/v1/settings` | 读配置（密钥只返回尾号） |
| PUT | `/v1/settings` | 改配置 / 换访问密钥，立即生效 |
| POST | `/v1/settings/test` | 测试模型连通性（不复用已存上游 Key） |
| POST | `/v1/settings/reindex` | 后台重建向量索引 |
| GET | `/v1/settings/reindex/status` | 重建进度 |
| POST | `/v1/sync/run` | 触发一次云同步 |
| POST | `/v1/sync/preview` | 只读预览：返回将上传 / 下载 / 删除 / 冲突的数量与清单 |
| GET | `/v1/sync/status` | 同步状态与上次报告 |
| POST | `/v1/sync/test` | 测试 WebDAV 连通性（请求体可临时覆盖 url / 账号 / 目录，留空用已保存的） |
| GET | `/v1/sync/browse` | 列出远端目录 |
| GET | `/v1/admin/stats` | 笔记数、索引行数、完整性 |
| GET | `/v1/admin/export` | 导出 ZIP |
| POST | `/v1/admin/backup` | 生成 .db 快照 |
| POST | `/v1/admin/repair` | 重建全文索引 |
| POST | `/v1/admin/sync` | 重新对账文件与索引 |
| POST | `/v1/admin/rebuild-index` | 从 Markdown 全量重建 |

示例：

```bash
curl -X POST http://127.0.0.1:8765/v1/search \
  -H "Authorization: Bearer mk_xxx" \
  -H "Content-Type: application/json" \
  -d '{"q":"检索方案","top_k":5}'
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

print(call("/v1/search", {"q": "健壮", "top_k": 3}))
```

---

### 命令行封装

`scripts/memhub.ps1` 把上面的接口包成了命令，Windows PowerShell 5.1 与 PowerShell 7 都能跑：

```powershell
.\.scripts\memhub.ps1 search -Query "关键词" -TopK 5
.\.scripts\memhub.ps1 get -Id 4
.\.scripts\memhub.ps1 list -Limit 20 -FilterCategory 技术
.\.scripts\memhub.ps1 save -Title "标题" -Category 技术 -Tags "a,b" -ContentFile .\note.md
.\.scripts\memhub.ps1 update -Id 4 -ContentFile .\note.md
.\.scripts\memhub.ps1 delete -Id 4 -Force
```

密钥读取顺序：`MEMORY_HUB_KEY` 环境变量 → `%USERPROFILE%\.memory-hub\api-key.txt` → 仓库 `data\API_KEY.txt`。
服务地址默认 `http://127.0.0.1:8765`，跨机器用 `-BaseUrl` 参数或 `MEMORY_HUB_BASE` 环境变量覆盖。
删除必须显式加 `-Force`。

---

## 备份与恢复

| 场景 | 做法 |
| --- | --- |
| 索引损坏 / 误删 | 删掉 `data/memory.db*` 重启，从 `data/notes/` 全量重建 |
| 误删笔记文件 | 从网盘 / 备份 / ZIP 里放回 `data/notes/`，重启或点「同步文件」 |
| 回到某个快照 | 停服务，用 `data/backups/*.db` 覆盖 `data/memory.db`（并删掉 `-wal` / `-shm`） |
| 换电脑 | 只搬 `data/notes/`（和 `data/settings.json`） |
| Docker | `docker run --rm -v memory_hub_mh_data:/d -v $PWD:/out alpine tar czf /out/mh.tgz -C /d .` |

Docker 卷名默认是 `<项目目录名>_mh_data`，不确定就 `docker volume ls | grep mh_data`。

界面「导出」按钮可下载全部笔记的 ZIP。

---

## 测试

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

测试使用独立的临时数据库和临时设置文件，不会碰你的 `data/`。
环境变量 `MEMORY_HUB_SETTINGS` 可指定另一份 `settings.json`。

---

## 安全说明

- 默认只监听 `127.0.0.1`；外放请务必套 HTTPS 并配置 `allowed_hosts`
- 密钥使用常量时间比较，失败限流，正确密钥永不误封
- 上游 API Key、WebDAV 密码不回显，只在页面显示「已保存 + 尾号」
- 「测试连接」不复用已存的上游 Key，且拦截云元数据地址（169.254.*）
- `/docs`、`/openapi.json` 已关闭，CSP / `X-Frame-Options: DENY` / `nosniff` 默认开启
- `settings.json` 里是明文密钥，多用户机器建议整盘加密（BitLocker / FileVault / LUKS）

---

## 常见问题

**第一次打开是空的？**
正常，`data/notes/` 为空时没有笔记。

**忘记密钥了？**
看 `data/API_KEY.txt`；文件丢了就在设置页用「更换密钥」重设。

**两个字的中文搜不到？**
FTS 用 trigram 分词，3 字以上走索引；2 字词退化为整库 LIKE（慢但准）。无空格长句另有 2 字滑窗兜底。

**笔记数和文件数不一致？**
点「同步文件」，或重启（启动时自动对账）。

**端口被占用？**
改 `config.yaml` 的 `server.port` 后重启。

**能不能改 `data/` 的 Windows ACL 收权限？**
不建议。一旦收成单一账户，以其他身份运行的工具（编辑器、同步客户端、代理）会读不到密钥和数据库。要保密用 BitLocker。

---

## 已知限制

- 单进程（uvicorn 单 worker），不支持多实例共享同一个 SQLite；同一份 `data/` 只允许一个进程，启动时会用 `data/.instance.lock` 拦截第二个实例
- 向量检索依赖外部 embedding 服务；未配置时只做关键词
- WebDAV 同步是「整文件对账」，不适合超大笔记频繁并发编辑
- `trigram` 分词对 2 字中文词无法建索引，只能退化为模糊匹配

---

## 许可

本项目采用 [MIT 许可证](LICENSE)。