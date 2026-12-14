# AGENTS.md

本文件是给自动化 agent 的项目说明。人类文档见 `README.md`；两者冲突时以代码与本文为准。

## 项目是什么

Memory Hub 是一个单机个人知识库服务：**Markdown 文件是唯一真相源，SQLite（FTS5 + sqlite-vec）只是可随时重建的索引**。

- 技术栈：FastAPI + SQLite + 单文件前端（无构建步骤）
- 入口：`main.py`，默认监听 `127.0.0.1:8765`
- 人类用网页 `/`，agent 只用 `/v1/*` JSON API
- OpenAPI 已关闭（`/docs`、`/openapi.json` 均 404），接口契约以本文为准

## 启动、测试、验证

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-dev.txt
python main.py
```

```powershell
python -m pytest          # 使用临时数据库与临时 settings，不碰 data/，不需要网络
```

Docker（本机，无域名）：

```powershell
# 仓库自带的单容器方案；本机私有覆盖文件 docker-compose.local.yml 不入库
docker compose -f deploy/docker-compose.standalone.yml up -d --build
```

启动成功判定（需要密钥）：

```powershell
curl.exe -s -H "Authorization: Bearer <key>" http://127.0.0.1:8765/v1/health
# {"status":"ok","version":"0.4.0","notes":N,"indexed":M,"fts_ready":true,...}
```

## 鉴权与安全边界

- 所有 `/v1/*` 与 `/v1/health` 都要求 `Authorization: Bearer <key>`；`GET /` 是公开页面
- 密钥文件：默认 `data/API_KEY.txt`；设置 `MEMORY_HUB_SETTINGS` 后位于该文件同目录；Docker 本地部署在 `docker-data/API_KEY.txt`
- 运行中换钥：`PUT /v1/settings` 传 `client_api_key`（≥16 位），旧钥立即失效，`API_KEY.txt` 自动同步
- 失败限流：同一 IP 60 秒内失败 20 次 → 封禁 60 秒，返回 429；正确密钥永远放行
- Host 白名单：`config.yaml` 的 `server.allowed_hosts` 之外的主机名返回 400
- 密钥、上游 API Key、WebDAV 密码一律不得写入笔记正文、代码、日志或提交到仓库；只能放在 `data/settings.json` 或密钥文件

## API 契约

统一前缀 `http://127.0.0.1:8765`，请求/响应均为 JSON（导出除外）。

### 笔记 CRUD —— `/v1/notes`

| 方法 | 路径 | 参数 / 请求体 | 响应与约束 |
| --- | --- | --- | --- |
| GET | `/v1/notes` | `category?` `tag?` `limit=50`（1-500）`offset=0` | 数组；总数在响应头 `X-Total-Count` |
| POST | `/v1/notes` | `{title, content, summary, category, tags[], source}` | 新笔记对象（含 `id`）；`title` 与 `content` 不能同时为空，否则 422 |
| GET | `/v1/notes/{id}` | — | 单条；不存在 404 |
| PUT | `/v1/notes/{id}` | 同上字段，均可选 | **部分更新**：只应用非 null 字段；不存在 404 |
| DELETE | `/v1/notes/{id}` | — | `{deleted:id}`；**不可逆**，会删除对应 .md 文件，除非用户明确要求，不要调用 |

字段限制：`title≤500`、`content≤100000`、`summary≤2000`、`category≤100`（空则 `inbox`）、`tags≤20` 个且每个 `≤50`；`source` 默认 `manual`。控制字符会被静默剔除。

### 检索 —— `POST /v1/search`

```json
{"q": "关键词（1-500，必填）", "top_k": 10, "category": "可选", "tag": "可选"}
```

响应：

```json
{"results": [{"id":1,"title":"...","summary":"...","category":"...","tags":[],
              "score":0.0328,"created_at":"..."}],
 "total": 12, "returned": 10, "mode": "hybrid|keyword", "degraded_reason": ""}
```

- `mode=hybrid` 表示 FTS5 + 向量 RRF 融合；向量不可用时自动降级为 `keyword`，原因在 `degraded_reason`
- 向量模型连续失败 2 次会熔断 300 秒，期间只走关键词
- 中文两字词、`%`/`_` 等 LIKE 通配符已做兜底，无需转义

### AI 入库 —— `POST /v1/ingest`

```json
{"text": "原始文本（1-100000，必填）", "title": "可选", "category": "可选", "tags": ["可选"]}
```

自动起标题、写摘要、判分类、打标签；LLM 失败时降级本地规则且不丢文本。响应含 `id`、`classifier_used`、`llm_error`。批量导入优先用它，单条结构化写入用 `POST /v1/notes`。

**多 agent 写入（推荐）**：带上 `agent` 字段，服务端会打 `agent:<名字>` 标签并做近重复检测。

```json
{"text": "原始文本", "agent": "claude-code", "on_duplicate": "update", "merge": "append"}
```

- 相似度算法在 `backend/similarity.py`：正文 3-gram Jaccard 与标题 2-gram Dice 加权，同标题或包含关系直接判近重复
- 可选参数：`threshold`（默认 0.85）、`on_duplicate` = `update` / `skip` / `create`、`merge` = `append` / `replace`、`dry_run`
- 响应新增 `action`（`created` / `updated` / `skipped` / `preview`）、`matched_note_id`、`candidates`、`similarity`
- 按 agent 找笔记：`GET /v1/notes?tag=agent:<名字>`

### 设置 —— `/v1/settings`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/v1/settings` | 当前配置（密钥脱敏）+ `status`（笔记数、索引数、向量维度） |
| PUT | `/v1/settings` | 部分更新 `{llm?, embedding?, sync?, client_api_key?}`；`exclude_unset` 语义，未传字段不变；保存即热生效 |
| POST | `/v1/settings/test` | `{target: "llm"|"embedding", base_url?, api_key?, model?}`，只测不存 |
| POST | `/v1/settings/reindex` | 后台重建向量索引，返回任务信息 |
| GET | `/v1/settings/reindex/status` | 索引进度 |

### 云同步 —— `/v1/sync`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/v1/sync/run` | 异步触发 WebDAV 双向同步，返回 `status_url` |
| POST | `/v1/sync/preview` | 只读预览：`dry_run` 出计划，返回 `summary`（upload/download/delete_local/delete_remote/conflict）与 `planned[]`，不改文件与快照 |
| GET | `/v1/sync/status` | `{running, last_run_at, last_report, message}` |
| GET | `/v1/sync/browse?path=` | 列出远端子目录 |
| POST | `/v1/sync/test` | `{url?, username?, password?, remote_dir?}` 测试连通性，不保存 |

### 运维 —— `/v1/admin`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/v1/admin/backup` | SQLite 快照到 `data/backups/` |
| POST | `/v1/admin/repair` | 重建 FTS 全文索引 |
| POST | `/v1/admin/sync` | 扫描 `notes/` 目录，把外部编辑对账进索引 |
| POST | `/v1/admin/rebuild-index` | 丢弃索引并从 Markdown 全量重建（先备份） |
| GET | `/v1/admin/export` | 下载全部笔记 zip（`memory-hub-notes.zip`） |
| GET | `/v1/admin/stats` | 笔记数、FTS 行数、向量数、完整性检查、notes 目录 |

### 错误约定

`401` 缺/错密钥，`404` 资源不存在，`422` 字段校验失败（`detail` 为 Pydantic 明细），`429` 认证失败限流，`400` Host 不在白名单。错误体统一 `{"detail": "..."}`。

## 数据与真相源规则

- 笔记文件：`data/notes/00021-标题.md`，YAML front matter 含 `id/title/category/tags/source/created/updated/summary`
- `id` 与文件名数字前缀是索引主键，**不要手改**；其余字段可外部编辑，然后调 `POST /v1/admin/sync` 或重启对账
- `data/memory.db` 可随时删除，重启或 `POST /v1/admin/rebuild-index` 从 Markdown 重建
- 写入必须走 `NoteStore`（即 API），不要直接写 SQLite；文件与索引必须同路径写入，否则同步会丢笔记
- 删除是物理删除 .md，没有回收站；冲突备份在 `data/backups/sync-conflicts/`，同步删除前的备份在 `data/backups/sync-deletions/`
- 同一份 `data/` 只允许一个进程：`main.py` 启动时用 `data/.instance.lock` 做跨进程互斥，第二个实例直接退出（退出码 1）

## 配置

| 位置 | 内容 | 说明 |
| --- | --- | --- |
| `config.yaml` | `server.host/port/allowed_hosts`、`storage.notes_dir/db_path` | 启动配置，改后重启 |
| `data/settings.json` | AI / 向量 / WebDAV / 访问密钥 | 运行时配置，网页或 `PUT /v1/settings` 热更新 |
| 环境变量 | `MEMORY_HUB_SETTINGS` 重定向 settings 路径；Docker 用 `MH_HOST/MH_PORT/MH_ALLOWED_HOSTS/MH_NOTES_DIR/MH_DB_PATH` | `deploy/entrypoint.sh` 会据此生成 config.yaml |
| `.env` | 生产 compose 的域名 | `docker-compose.yml` + Caddy 自动 HTTPS |

CORS 只放行 `http://127.0.0.1:{port}` 与 `http://localhost:{port}` 两个精确来源，不要加正则或通配。

## 常见任务配方

设 `$k = (Get-Content data/API_KEY.txt -Raw).Trim()`，以下均以 PowerShell `curl.exe` 为例。

```powershell
# 写入一条笔记
curl.exe -s -X POST http://127.0.0.1:8765/v1/notes `
  -H "Authorization: Bearer $k" -H "Content-Type: application/json" `
  --data-binary "@note.json"        # 文件为 UTF-8，避免命令行转义问题

# 部分更新（只传要改的字段）
curl.exe -s -X PUT http://127.0.0.1:8765/v1/notes/24 `
  -H "Authorization: Bearer $k" -H "Content-Type: application/json" `
  -d '{\"tags\":[\"a\",\"b\"]}'

# 检索
curl.exe -s -X POST http://127.0.0.1:8765/v1/search `
  -H "Authorization: Bearer $k" -H "Content-Type: application/json" `
  -d '{\"q\":\"关键词\",\"top_k\":5}'
```

- 批量导入：逐条 `POST /v1/ingest`，不要把整段会话原文塞进一条笔记
- 外部改了 Markdown：`POST /v1/admin/sync` 后 `GET /v1/notes` 校验
- 怀疑索引坏了：先 `POST /v1/admin/backup`，再 `POST /v1/admin/rebuild-index`
- 命令行封装在仓库内：`scripts/memhub.ps1`（list / get / search / save / update / delete）。本机的 `memory-hub`、`knowledge-base` 两个技能都指向这一份，不要再复制副本。密钥顺序：`MEMORY_HUB_KEY` → `~/.memory-hub/api-key.txt` → 仓库 `data/API_KEY.txt`

## 修改代码时的硬性要求

1. 跑 `python -m pytest` 必须全绿；新增行为要有对应测试
2. 新增 `/v1/*` 路由必须挂 `Depends(verify_api_key)`，并加进 `main.py` 的 router 注册
3. 写操作走 `NoteStore`，保持「Markdown 成功才算成功」的顺序；不要绕过 store 直写 db
4. 前端只有 `frontend/index.html` 单文件，无构建、无框架；不要引入打包步骤
5. 不新增依赖，除非现有依赖无法完成；新增时同步 `requirements.txt` 并说明原因
6. 不破坏已有响应字段；错误一律用 HTTP 状态码 + `{"detail": ...}`，文案用中文
7. 不修改 `data/` 下的真实数据做实验，用 `tmp_path` 或临时实例

## 冒烟检查清单（改完必跑）

```powershell
$k = (Get-Content data/API_KEY.txt -Raw).Trim()
curl.exe -s -H "Authorization: Bearer $k" http://127.0.0.1:8765/v1/health
curl.exe -s -X POST http://127.0.0.1:8765/v1/notes -H "Authorization: Bearer $k" -H "Content-Type: application/json" -d '{\"title\":\"smoke\",\"content\":\"smoke test\"}'
curl.exe -s -X POST http://127.0.0.1:8765/v1/search -H "Authorization: Bearer $k" -H "Content-Type: application/json" -d '{\"q\":\"smoke\"}'
# 清理：DELETE /v1/notes/{刚创建的 id}（仅测试数据）
```

## 代码地图

| 路径 | 职责 |
| --- | --- |
| `main.py` | app 装配、中间件、启动对账、`/v1/health`、`/` 页面 |
| `backend/store.py` | 文件优先的笔记仓库（增删改 + 对账） |
| `backend/notes_fs.py` | Markdown front matter 解析 / 渲染 / 原子写入 |
| `backend/db.py` | SQLite + FTS5 + sqlite-vec 索引层 |
| `backend/sync_engine.py` | WebDAV 双向对账（墓碑 / 冲突 / 删除保护 / 删除前备份 / dry-run 预览） |
| `backend/instance_lock.py` | 单实例文件锁（win32 msvcrt / POSIX flock） |
| `backend/settings.py` | 配置读写、密钥文件、默认值 |
| `backend/auth.py` | Bearer 校验 + 失败限流 |
| `backend/errors.py` | 日志、安全响应头、异常处理 |
| `backend/ai/classifier.py` | LLM / Ollama / 本地规则分类 |
| `backend/embedding.py` | 向量模型适配与探测 |
| `backend/routes/` | notes / search / ingest / settings / admin / cloud |
| `tests/` | pytest，临时库；`conftest.py` 提供 `client` 与 `auth` fixture |
| `scripts/build_demo.py` | 生成静态演示版 |
| `scripts/memhub.ps1` | 命令行封装（list / get / search / save / update / delete） |
| `deploy/` | Docker、systemd、launchd、Windows 计划任务 |