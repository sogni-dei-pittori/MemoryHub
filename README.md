# Memory Hub（记忆档案馆）

个人知识库：**Markdown 文件是真相源，SQLite 只是可重建的索引**。
网页给人用（搜索 / 增删改 / 配置 AI），`/v1/*` 接口给 AI 和其他 Agent 用（检索 / 入库 / 整理）。

- 数据在你自己的磁盘上，整个 `data/notes` 目录可以交给坚果云 / OneDrive / Syncthing 做多端同步
- 网页 + 接口都受访问密钥保护，密钥不写入页面，只告诉你它在哪个文件里
- 可接任意 OpenAI 兼容接口或本地 Ollama：有模型时自动分类打标签，没有时用本地规则

---

## 1. 快速开始

### Windows（PowerShell）

```powershell
cd memory_hub

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

python main.py
```

需要 Python **3.10+**（代码使用了 `X | None` 写法），推荐 3.11/3.12/3.13。

启动后终端会打印：

```
==================================================================
  Memory Hub  ->  http://127.0.0.1:8765
  访问密钥: mk_xxxxxxxxxxxxxxxxxxxxxxxx
  已写入:   data/API_KEY.txt
  直接登录: http://127.0.0.1:8765/#k=mk_xxxxxxxxxxxxxxxxxxxxxxxx
  其他 Agent:  Authorization: Bearer mk_xxxx...
==================================================================
```

- 浏览器打开 <http://127.0.0.1:8765>
- **访问密钥在哪**：`data/API_KEY.txt`，或者启动时终端打印的那一行
- 网址后面带 `#k=密钥` 可以免手输（`#` 后面的内容不会发送到服务器）
- 密钥只存在浏览器 sessionStorage，关掉标签页就没了

### 换端口 / 换监听地址

编辑 `config.yaml`：

```yaml
server:
  host: 127.0.0.1   # 只给本机用；要给局域网用改 0.0.0.0
  port: 8765
```

改完重启 `python main.py`。

---

## 2. 数据怎么存

```
data/
├── notes/                        ← 真相源，一篇笔记一个 Markdown
│   └── 00021-健康饮食的几条建议.md
├── memory.db                     ← 索引（可删，能从 notes/ 重建）
├── settings.json                 ← AI 配置 + 访问密钥
├── API_KEY.txt                   ← 当前访问密钥（明文，方便 Agent 读取）
└── backups/                      ← 「备份」按钮生成的 .db 快照
```

笔记文件长这样，带 YAML front matter，用任何编辑器都能改：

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

**约定**：`id` 和文件名前缀决定索引主键，别手改；标题、分类、标签、正文随便改，下次启动会自动对账。

`.gitignore` 里排除了 `data/`，笔记不会被提交进 Git。

---

## 3. 接口（给 AI / 其他 Agent）

所有接口都要带密钥：

```
Authorization: Bearer <data/API_KEY.txt 里的内容>
```

密钥校验失败连续 20 次 / 60 秒会临时封禁（429），持有正确密钥不受影响。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/v1/health` | 健康检查：模型、向量、笔记数 |
| POST | `/v1/search` | 混合检索（关键词 + 向量，RRF 融合） |
| POST | `/v1/ingest` | 丢一段原始文本，自动分类打标签后入库 |
| GET | `/v1/notes` | 分页列表，支持 `category` / `tag` 过滤 |
| POST | `/v1/notes` | 手动新建 |
| GET | `/v1/notes/{id}` | 单篇详情 |
| PUT | `/v1/notes/{id}` | 修改 |
| DELETE | `/v1/notes/{id}` | 删除（同时删文件和索引） |
| GET | `/v1/settings` | 读配置（密钥只返回「有没有 / 后四位」） |
| PUT | `/v1/settings` | 改配置，立即生效，无需重启 |
| POST | `/v1/settings/test` | 测试模型连通性（**不会复用已保存的上游 Key**） |
| POST | `/v1/settings/reindex` | 后台重建向量索引，立刻返回 |
| GET | `/v1/settings/reindex/status` | 重建进度 |
| GET | `/v1/admin/stats` | 笔记数、索引行数、完整性 |
| GET | `/v1/admin/export` | 导出 ZIP（笔记 + 索引） |
| POST | `/v1/admin/backup` | 生成 `.db` 快照 |
| POST | `/v1/admin/repair` | 重建全文索引 |
| POST | `/v1/admin/sync` | 重新对账 `notes/` 与索引 |
| POST | `/v1/admin/rebuild-index` | 从 Markdown 全量重建索引 |

### 例子

```bash
# 检索
curl -X POST http://127.0.0.1:8765/v1/search ^
  -H "Authorization: Bearer mk_xxx" ^
  -H "Content-Type: application/json" ^
  -d "{\"q\":\"检索方案\",\"top_k\":5}"

# 让 AI 整理一段话入库
curl -X POST http://127.0.0.1:8765/v1/ingest ^
  -H "Authorization: Bearer mk_xxx" ^
  -H "Content-Type: application/json" ^
  -d "{\"text\":\"今天开会讨论了记忆库的检索方案，先做关键词再做向量\"}"
```

Python：

```python
import json, urllib.request, pathlib

KEY = pathlib.Path("data/API_KEY.txt").read_text(encoding="utf-8").strip()

def call(path, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        "http://127.0.0.1:8765" + path,
        data=data,
        headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"},
    )
    return json.loads(urllib.request.urlopen(req, timeout=10).read())

print(call("/v1/search", {"q": "健壮", "top_k": 3}))
```

把上面的 base URL 和 Key 写进你自己的 Agent 配置，就能让它检索 / 写入这套记忆。

---

## 4. 接 AI

网页左侧「⚙️ AI 设置」里填，保存即生效，不用重启：

- **对话模型**（用来分类、起标题、写摘要、打标签）：任意 OpenAI 兼容接口 —— 厂商预设、Base URL、模型名、API Key 四项分开填；本地 Ollama / LM Studio 填 `http://127.0.0.1:11434/v1` 且 Key 留空
- **向量模型**（用来做语义检索）：同样兼容 OpenAI 格式或 Ollama。不启用也能用，检索会退回纯关键词
- 每项都有「测试连接」，填错会直接显示服务端返回的原因
- 已保存的 Key 只以 `••••尾号` 显示；换 Key 直接覆盖，清空输入框再保存表示保留原 Key

填了对话模型后，`/v1/ingest` 会先让模型判断分类和标签；模型不可用会自动降级成本地规则，**你的文本不会丢**。

改完向量模型后如果维度变了，界面会提示点「重建索引」。

---

## 5. 备份与恢复

### 备份

- 界面「备份」→ `data/backups/manual-<时间戳>-<随机>.db`
- 界面「导出 ZIP」→ 笔记 Markdown + 索引一起打包
- 或者直接复制整个 `data/notes/` 目录（这才是真相源）

### 恢复

| 场景 | 做法 |
| --- | --- |
| 索引坏了 / 删了 | 删掉 `data/memory.db*`，重启。会从 `data/notes/` 全量重建 |
| 误删了笔记文件 | 从网盘 / Git / ZIP 里把 `.md` 放回 `data/notes/`，重启或点「重新对账」 |
| 换电脑 | 只搬 `data/notes/`（和 `data/settings.json`），首次启动自动建索引 |
| 想回到某个快照 | 停服务，把 `data/backups/xxx.db` 复制成 `data/memory.db`（同时删掉 `memory.db-wal` / `memory.db-shm`），再启动 |

> 换电脑时 `data/API_KEY.txt` 里的密钥会跟着 `settings.json` 走；如果只想同步笔记，就只同步 `notes/`，让每台电脑各自生成密钥。

### 内置云端同步（推荐，不需要网盘客户端）

网页左侧「⇅ 数据与同步」里直接配置 WebDAV（坚果云原生支持）：

1. 坚果云网页 → 账户信息 → 安全选项 →「添加应用密码」，生成一个专供本服务用的密码
2. 界面里填：地址 `https://dav.jianguoyun.com/dav/`、账号（邮箱）、应用密码、远端目录（默认 `memory-hub-notes`）
   - 坚果云 WebDAV 的根目录下有一个「我的坚果云」文件夹，客户端同步的文件都在它下面；不确定目录名时点「浏览云端」直接从列出的目录里选，不用手输
3. 「测试连接」通过后「保存配置」，需要自动同步就选一个间隔（如每 15 分钟）

同步是双向的：本地新建/修改自动上传，其他设备的改动自动下载；两边同时改同一篇时按修改时间保留新的，旧的一份备份到 `data/backups/sync-conflicts/`。换电脑时只要装好本服务、填同一个账号，点「立即同步」笔记就全回来了。

### 网盘客户端方式（备选）

也可以像传统做法那样把 `data/notes/` 放进坚果云 / OneDrive / Syncthing 的同步目录，改 `config.yaml` 的 `storage.notes_dir` 指过去。两种方式二选一，不要同时开（会互相打架）。

### 网盘同步注意

- 只同步 `data/notes/`，**不要**同步 `memory.db-wal` / `memory.db-shm`（SQLite 的临时文件，同步会冲突）
- 两台电脑同时写同一份笔记时，网盘按文件时间取其一，冲突的那份会留在网盘的历史版本里
- 建议每台电脑用各自的 `data/memory.db`，只共享 `notes/`

---

## 6. 局域网 / 内网穿透 / 公网部署

默认只监听 `127.0.0.1`，外部访问不到。要外放按下面改：

### 局域网

```yaml
server:
  host: 0.0.0.0
  allowed_hosts: ["127.0.0.1", "localhost", "192.168.1.20"]
```

`allowed_hosts` 必须写上别人访问时用的 IP，否则 TrustedHost 会直接返回 400。
然后用 `http://192.168.1.20:8765/#k=<密钥>` 访问。

### 内网穿透 / 公网

```yaml
server:
  host: 127.0.0.1          # 交给反向代理，不直接暴露
  allowed_hosts: ["notes.example.com"]
  public_origin: "https://notes.example.com"
```

1. **一定要套 HTTPS**（Caddy / Nginx / Cloudflare Tunnel 都行）。访问密钥是明文的 Bearer token，走 HTTP 等于公开
2. 反向代理到 `127.0.0.1:8765`，并把 `Host` 原样传下去
3. 把域名填进 `allowed_hosts`，用域名而不是 IP 访问（CORS 只放行配置里的本机 origin，跨域页面读不到接口）
4. 公网部署额外建议：
   - 在反代上再加一层访问控制（Basic Auth / Cloudflare Access / IP 白名单）
   - 定期轮换密钥：设置页填入新密钥保存，`data/API_KEY.txt` 会同步更新，旧密钥立刻失效
   - `docs` / `openapi.json` 已关闭，不会泄露接口清单

Caddy 一行配置：

```
notes.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

---

## 7. 测试

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

测试使用独立的临时数据库与临时设置文件，不会碰你的 `data/`。
高级用法：环境变量 `MEMORY_HUB_SETTINGS` 可以指定另一份 `settings.json`。

---

## 8. 常见问题

**第一次打开是空的？**
正常，`data/notes/` 为空时没有笔记。点「新建」或在设置里接上模型后用接口灌几条。

**忘记访问密钥了？**
看 `data/API_KEY.txt`；文件被删了就在设置页重填一个新密钥（至少 16 位），保存后立即生效并重写该文件。

**搜索两个字的中文搜不到？**
全文索引用 `trigram` 分词，**3 个字以上**走索引；2 个字的词会退化成整库匹配（慢一点但结果准）。这是分词器限制，不是 bug。

**笔记数比文件数少 / 多？**
点「重新对账」，或重启（启动时会自动对账）。索引永远可以从 Markdown 重建，所以不用担心索引坏。

**能不能把 `data/` 权限收紧成只有自己能读？**
不建议在 Windows 上改 `data/` 的 ACL 继承。一旦 `icacls /inheritance:r` 把权限收成单一账户，以其他身份运行的进程（编辑器、同步客户端、代理、沙箱里的工具）会立刻读不到 `API_KEY.txt` 和数据库，而且服务不会自愈。
需要保密就用 **BitLocker 整盘加密** 或 EFS，而不是改目录 ACL。真要把权限改坏了，用下面两条恢复（管理员 PowerShell）：

```powershell
icacls "路径\data" /reset /t /c
# 或者从备份恢复（改之前用 icacls /save 存过的话）
icacls "路径\data" /restore "备份文件.txt"
```

**端口被占用？**
改 `config.yaml` 的 `server.port`，重启。

**日志在哪？**
打印在运行 `python main.py` 的那个终端里；4xx/5xx 会带请求方法、路径和耗时。
