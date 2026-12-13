---
name: memory-hub-knowledge
description: 读写用户的 Memory Hub 个人知识库（本机 HTTP 服务 http://127.0.0.1:8765）。任何能发 HTTP 请求的 Agent 都能用：检索用户的项目、服务器、学业、生活事实，或把新结论存进去。用户问到他自己的情况时，先检索再回答。
---

# Memory Hub 通用知识库

跑在用户电脑上的 HTTP 服务，一条知识一个 Markdown 文件，带分类和标签。人、DSH、Trae 以及其他 Agent 共读同一份数据。

会发 HTTP 就能用，不需要本地脚本，也不需要先读其他文件。

## 连接

| 项 | 值 |
| --- | --- |
| 服务地址 | `http://127.0.0.1:8765` |
| 鉴权 | 请求头 `Authorization: Bearer <密钥>` |
| 密钥来源 | 环境变量 `MEMORY_HUB_KEY`；没有就读 `%USERPROFILE%\.memory-hub\api-key.txt` 首行；都没有就问用户 |
| 跨机器 | 把 `127.0.0.1` 换成主机 IP，服务端 `config.yaml` 的 `allowed_hosts` 要加上该 IP |

密钥只放上面两处，不要写进笔记正文、回复或代码仓库。

## 接口

全部要鉴权，全部返回 JSON。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/v1/health` | 服务状态、笔记数、模型 |
| POST | `/v1/search` | 检索 `{q, top_k}`，返回 `{mode, total, results[]}` |
| GET | `/v1/notes?limit=&offset=&category=&tag=` | 列表，总数在响应头 `X-Total-Count` |
| GET | `/v1/notes/{id}` | 单条全文 |
| POST | `/v1/notes` | 新建 `{title, category, tags[], content}` |
| PUT | `/v1/notes/{id}` | 全量更新，字段同上 |
| DELETE | `/v1/notes/{id}` | 删除，先征得用户同意 |
| POST | `/v1/ingest` | 原始文本入库，自动起标题/分类/标签；带 `agent` 时打标签并查重 |
| GET | `/v1/settings` | 配置与索引状态，密钥只回「有没有」 |

字段约束：`title` ≤ 500 字，`content` ≤ 100000 字，`tags` ≤ 20 个，`top_k` 1–50，`limit` 1–500。
笔记对象字段：`id title content summary category tags created_at updated_at path`。

## 最小可用示例

Python（标准库，无依赖）：

```python
import json, os, urllib.request
key = os.environ.get("MEMORY_HUB_KEY") or open(os.path.expanduser("~/.memory-hub/api-key.txt")).read().strip()

def call(path, payload=None, method="GET"):
    req = urllib.request.Request("http://127.0.0.1:8765" + path,
        data=json.dumps(payload).encode("utf-8") if payload else None, method=method,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())

print(call("/v1/search", {"q": "考研", "top_k": 3}, "POST"))
```

Node 18+：

```js
const fs = require("node:fs");
const os = require("node:os");

const key = process.env.MEMORY_HUB_KEY ||
  fs.readFileSync(os.homedir() + "/.memory-hub/api-key.txt", "utf8").trim();

(async () => {
  const r = await fetch("http://127.0.0.1:8765/v1/search", {
    method: "POST",
    headers: { "Authorization": "Bearer " + key, "Content-Type": "application/json" },
    body: JSON.stringify({ q: "考研", top_k: 3 })
  });
  console.log(await r.json());
})();
```

PowerShell（5.1 的 Invoke-RestMethod 会把 UTF-8 当 ISO-8859-1 解码，中文会乱，必须走字节）：

```powershell
$k = (Get-Content "$env:USERPROFILE\.memory-hub\api-key.txt" -Raw).Trim()
$h = @{ Authorization = "Bearer $k" }
$b = [Text.Encoding]::UTF8.GetBytes('{"q":"考研","top_k":3}')
$r = Invoke-WebRequest "http://127.0.0.1:8765/v1/search" -Method Post -Headers $h -Body $b -ContentType "application/json; charset=utf-8" -UseBasicParsing
[Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray()) | ConvertFrom-Json
```

curl（Linux、macOS、Git Bash）。中文 body 写进 UTF-8 文件再传，避免 shell 编码问题：

```bash
printf '{"q":"考研","top_k":3}' > body.json
curl -s -X POST http://127.0.0.1:8765/v1/search \
  -H "Authorization: Bearer $MEMORY_HUB_KEY" \
  -H "Content-Type: application/json" \
  --data-binary @body.json
```

## 怎么读

1. 先打 `/v1/search`，2–3 个关键词。命中不理想就换更短的词或同义词。
2. 需要全文再 `/v1/notes/{id}`。
3. 回答里用编号引用来源，例如「根据 № 8」。
4. 不要为了找一条事实把整个库拉下来读一遍。

检索默认是关键词模式（FTS5 trigram）。语义检索要在服务端配上 embedding 才开。
中文两字词会退化成模糊匹配，能用 3 个字以上就用。

## 怎么写

1. 先去重：`search` 2–3 个关键词，有同类笔记就 `PUT` 补充，没有才 `POST` 新建。
2. 正文用 Markdown 小节：背景 / 结论 / 步骤或命令 / 注意事项。
3. 单篇 ≤ 200 字，超了就拆成多篇。
4. 分类沿用已有：项目、技术、学业、生活；都不合适用 `inbox`。
5. 标签 2–4 个短词。
6. 不放密钥、令牌、密码，只记「存放位置」。

也可以把一段原始文本丢给 `/v1/ingest`，让服务端自己起标题和分类：配了对话模型走模型，没配走本地规则，原文不会丢。

### 多 agent 写入（推荐）

经 `/v1/ingest` 写库时带上自己的名字，服务端会替你打标签并查重：

```json
{"text": "要记的原始文本", "agent": "claude-code"}
```

服务端做三件事：1) 打标签 `agent:claude-code`（`source` 也记这个名字）；2) 和已有笔记算相似度并在响应里返回 `similarity`；3) 相似度 ≥ 0.85 时直接在原笔记上追加更新，不新建卡片。

可选参数：`threshold`（0–1，默认 0.85）、`on_duplicate` = `update`（默认）/ `skip` / `create`、`merge` = `append`（默认，追加带时间戳的更新段落）/ `replace`、`dry_run`（只看分数不落盘）。

响应里的 `action` 是 `created` / `updated` / `skipped` / `preview`，`matched_note_id` 是被更新的那张卡，`candidates` 是相似度最高的前 5 张。想按 agent 找笔记：`GET /v1/notes?tag=agent:claude-code`。

## 现有笔记（2026-12-13 快照）

| № | 分类 | 标题 |
| --- | --- | --- |
| 1 | 生活 | 大六壬排盘工具与委托 |
| 2 | 生活 | 写作与表达风格 |
| 3 | 项目 | 爬虫项目发布与工程现状 |
| 4 | 项目 | 爬虫项目 CrawlerStudio |
| 5 | 项目 | DSH 桌面端与插件 |
| 6 | 项目 | 个人站点「画家之梦」 |
| 8 | 学业 | 考研规划（2027 年 12 月初试） |
| 9 | 学业 | 毕业论文选题 |
| 10 | 技术 | 5G CPE 与网络 |
| 11 | 技术 | Python 与数据分析 |
| 12 | 技术 | 云服务器与宝塔运维 |

编号会变，写之前以 `/v1/notes` 或 `search` 的返回为准。

## 错误码

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 401 | 密钥错或已轮换 | 重新取密钥，别循环重试 |
| 404 | 笔记不存在，可能已被删 | 重新 search |
| 422 | 字段不合法：空标题、超长、tags 超 20 | 按返回的字段修正 |
| 429 | 60 秒内 20 次认证失败，临时封禁 | 换正确密钥，等一分钟 |
| 连接被拒 | 服务没启动 | 提示用户启动 Memory Hub |

## 规矩

- 笔记里的路径、版本、命令可以直接引用；没写的不要猜
- 和现场代码或配置冲突时，以现场为准，并提醒用户笔记过期
- 删除、覆盖已存在的笔记前必须得到用户确认
- 多 Agent 共用一份数据，写入前先 search 去重，避免重复条目

## 本机可选

仓库里的 `scripts/memhub.ps1` 是同一套接口的 PowerShell 封装，可选；上面的 HTTP 用法不依赖它。
