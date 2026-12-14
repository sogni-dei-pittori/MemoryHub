# -*- coding: utf-8 -*-
"""从 frontend/index.html 生成静态交互演示版（带 mock 数据）。

原则：
1. 不改动任何业务逻辑，只在 window.fetch 这一层把 /v1/* 请求换成假数据；
2. 跳过访问密钥门，打开即用；
3. 原文件保持不动，产物写入 frontend-demo/index.html。

用法：python scripts/build_demo.py
"""
from __future__ import annotations

import base64
import io
import json
import pathlib
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend" / "index.html"
OUT = ROOT / "frontend-demo" / "index.html"

NOTES = [
    {
        "id": 1, "title": "RAG 检索方案讨论",
        "summary": "向量检索与关键词搜索各有利弊，先跑关键词再补向量。",
        "content": "今天看了一篇关于 RAG 的文章，学到两件事：\n\n1. 向量检索解决语义相近但用词不同的问题；\n2. 关键词检索解决精确匹配、专有名词、编号类查询。\n\n结论：混合检索（RRF 融合）比单一路径稳，召回率明显更高。",
        "category": "工作", "tags": ["RAG", "检索", "向量"], "source": "ai_ingest", "hours": 72,
    },
    {
        "id": 2, "title": "记忆库检索方案结论",
        "summary": "先做关键词搜索，再补语义检索；索引必须能从文件重建。",
        "content": "今天开会讨论了记忆库的检索方案，结论是先做关键词搜索，再补语义检索。\n\n关键决策：\n- Markdown 文件是唯一真相源，数据库只是索引；\n- 索引删了能一键重建，不能反过来；\n- 每天自动对账一次，防止文件和索引漂移。",
        "category": "工作", "tags": ["检索", "方案", "架构"], "source": "manual", "hours": 96,
    },
    {
        "id": 3, "title": "向量检索和关键词搜索的区别",
        "summary": "一个是语义相似，一个是字面命中，最好一起用。",
        "content": "关键词搜索：把查询和文档都看成词袋，命中越多分越高。优点是精确、可解释、快；缺点是不会联想，「电脑」搜不到「计算机」。\n\n向量检索：把文本编码成向量，比较余弦距离。优点是不怕换说法；缺点是对专有名词、数字、编号不敏感，还可能召回看似相关实则无关的内容。\n\n实践上用 RRF 把两路结果融合，排名比单独一路都稳。",
        "category": "学习", "tags": ["向量", "检索", "基础"], "source": "manual", "hours": 120,
    },
    {
        "id": 4, "title": "健壮性测试清单",
        "summary": "并发写、索引漂移、磁盘只读、超大文本，四类都要覆盖。",
        "content": "上线前要跑的四类异常：\n\n1. 并发写入：多线程同时落盘 + 写索引，验证不丢数据；\n2. 索引漂移：手动删几行 FTS，启动时能自愈；\n3. 目录只读：同步盘掉线时不能清库，要有安全闸；\n4. 超大文本：10 万字入库不撑爆内存。",
        "category": "工程", "tags": ["测试", "健壮性"], "source": "manual", "hours": 140,
    },
    {
        "id": 5, "title": "健康饮食的几条建议",
        "summary": "少油少盐，多喝水，晚饭别太晚。",
        "content": "1. 每天喝水 1.5–2 升，别等渴了才喝；\n2. 炒菜少放油，多用蒸煮；\n3. 盐每天不超过 5 克；\n4. 晚饭和睡觉间隔 3 小时以上。",
        "category": "生活", "tags": ["饮食", "习惯"], "source": "ai_ingest", "hours": 160,
    },
    {
        "id": 6, "title": "坚果云 WebDAV 接入备忘",
        "summary": "地址固定 dav.jianguoyun.com/dav/，密码要用应用密码。",
        "content": "坚果云支持标准 WebDAV：\n\n- 地址：https://dav.jianguoyun.com/dav/\n- 账号：登录邮箱\n- 密码：网页端「账户信息 → 安全选项 → 添加应用密码」生成的那个，不是登录密码\n\n每次请求都会真的走一次握手，同步间隔别设太短。",
        "category": "工具", "tags": ["坚果云", "WebDAV", "同步"], "source": "manual", "hours": 180,
    },
    {
        "id": 7, "title": "读书笔记：如何做知识管理",
        "summary": "收集、整理、回顾三步，重点在回顾而不是收集。",
        "content": "大多数人的问题不是收集不够，而是从不回顾。\n\n- 收集：随手记，别当场分类；\n- 整理：每周一次，合并重复、补标签；\n- 回顾：每月翻一遍，把过时的删掉。\n\n能删掉的笔记才是活的笔记。",
        "category": "学习", "tags": ["知识管理", "方法"], "source": "manual", "hours": 200,
    },
    {
        "id": 8, "title": "下周待办",
        "summary": "把同步跑通，补完部署文档。",
        "content": "- [ ] 把云同步在两个设备上各跑一次\n- [ ] 补完部署说明里的 HTTPS 部分\n- [ ] 清理测试残留笔记",
        "category": "生活", "tags": ["待办"], "source": "manual", "hours": 10,
    },
]

SETTINGS = {
    "llm": {
        "enabled": True, "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
        "has_key": True, "key_tail": "9f3a",
    },
    "embedding": {
        "provider": "openai_compatible", "base_url": "https://api.siliconflow.cn/v1",
        "model": "BAAI/bge-m3", "dim": 1024, "has_key": True, "key_tail": "b7c1",
    },
    "sync": {
        "enabled": True, "url": "https://dav.jianguoyun.com/dav/",
        "username": "you@example.com", "remote_dir": "memory-hub-notes",
        "interval": 15, "has_key": True, "key_tail": "k2m9",
    },
    "client_api_key_masked": "mk_demo…x7f2",
}


def demo_zip_b64() -> str:
    """导出的示例 ZIP（纯演示，内容是一条说明）。

    时间戳固定：否则每次构建都会往 ZIP 头里写当前时间，
    产物字节不同，仓库里那份 frontend-demo/index.html 永远显示被改动。
    """
    buf = io.BytesIO()
    info = zipfile.ZipInfo("demo-readme.txt", date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            info,
            "Memory Hub 演示版导出示例。\n真实版本会导出全部笔记 Markdown。\n",
        )
    return base64.b64encode(buf.getvalue()).decode("ascii")


def build_mock_js() -> str:
    notes_json = json.dumps(NOTES, ensure_ascii=False)
    settings_json = json.dumps(SETTINGS, ensure_ascii=False)
    zip_b64 = demo_zip_b64()
    return """
/* ===== 演示模式：把 fetch 全部换成假数据，业务逻辑一行不动 ===== */
(function () {
  const SEED_NOTES = __NOTES__;
  const SEED_SETTINGS = __SETTINGS__;
  const ZIP_B64 = "__ZIP__";

  const now = Date.now();
  let seq = 100;
  let notes = SEED_NOTES.map(n => {
    const iso = new Date(now - n.hours * 3600 * 1000).toISOString();
    const o = { ...n };
    delete o.hours;
    o.created_at = iso;
    o.updated_at = iso;
    return o;
  });
  let cfg = JSON.parse(JSON.stringify(SEED_SETTINGS));

  function statusNow() {
    return {
      llm_active: 'llm',
      embedding_enabled: true,
      vector_dim: 1024,
      indexed: notes.length,
      notes: notes.length,
      fts_ready: true
    };
  }

  function termsOf(q) {
    const raw = String(q || '').toLowerCase().trim();
    const out = new Set();
    if (!raw) return [];
    raw.split(/[\\s,，。、?？!！]+/).filter(Boolean).forEach(w => {
      out.add(w);
      (w.match(/[\\u4e00-\\u9fff]+/g) || []).forEach(run => {
        if (run.length > 2) {
          for (let i = 0; i < run.length - 1; i++) out.add(run.slice(i, i + 2));
        }
      });
    });
    return Array.from(out);
  }

  function score(note, terms) {
    const t = (note.title || '').toLowerCase();
    const s = (note.summary || '').toLowerCase();
    const c = (note.content || '').toLowerCase();
    const g = (note.tags || []).join(' ').toLowerCase();
    let v = 0;
    terms.forEach(term => {
      if (t.includes(term)) v += 6;
      if (g.includes(term)) v += 4;
      if (s.includes(term)) v += 3;
      if (c.includes(term)) v += 1;
    });
    return v;
  }

  function findNote(id) {
    const n = notes.find(x => x.id === id);
    if (!n) throw new Error('笔记不存在或已删除');
    return n;
  }

  function blobs() {
    const bin = atob(ZIP_B64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return new Blob([arr], { type: 'application/zip' });
  }

  // 每个端点的假返回：{ status, body, headers, blob }
  function route(pathname, search, method, body) {
    const total = String(notes.length);

    if (pathname === '/v1/health') {
      return { body: { status: 'ok', version: '0.4.0-demo', notes: notes.length } };
    }

    if (pathname === '/v1/settings' && method === 'GET') {
      return { body: { ...cfg, status: statusNow() } };
    }
    if (pathname === '/v1/settings' && method === 'PUT') {
      ['llm', 'embedding', 'sync'].forEach(k => {
        if (body[k] && typeof body[k] === 'object') {
          cfg[k] = { ...cfg[k], ...body[k] };
          if (body[k].api_key) { cfg[k].has_key = true; cfg[k].key_tail = 'demo'; }
          if (body[k].password) { cfg[k].has_key = true; }
          delete cfg[k].api_key;
          delete cfg[k].password;
        }
      });
      if (cfg.sync && cfg.sync.interval > 0) cfg.sync.enabled = true;
      return { body: { ...cfg, status: statusNow(), probe: { ok: true }, warnings: [] } };
    }
    if (pathname === '/v1/settings/test') {
      return { body: { ok: true, message: '演示版：这是模拟结果，真实环境会实际请求模型接口', latency_ms: 218 } };
    }
    if (pathname === '/v1/settings/reindex') {
      return { body: { ok: true, message: '演示版：已模拟重建 ' + notes.length + ' 条向量索引' } };
    }

    if (pathname === '/v1/notes' && method === 'GET') {
      const cat = search.get('category');
      const tag = search.get('tag');
      const limit = parseInt(search.get('limit') || '60', 10);
      const offset = parseInt(search.get('offset') || '0', 10);
      let rows = notes.slice();
      if (cat) rows = rows.filter(n => n.category === cat);
      if (tag) rows = rows.filter(n => (n.tags || []).includes(tag));
      rows.sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1));
      return { body: rows.slice(offset, offset + limit), headers: { 'X-Total-Count': String(rows.length) } };
    }
    if (pathname === '/v1/notes' && method === 'POST') {
      if (!body.title && !body.content) {
        return { status: 422, body: { detail: '标题和正文不能同时为空' } };
      }
      const iso = new Date().toISOString();
      const note = {
        id: ++seq,
        title: body.title || '未命名',
        content: body.content || '',
        summary: body.summary || String(body.content || '').slice(0, 60),
        category: body.category || 'inbox',
        tags: (body.tags && body.tags.length) ? body.tags : ['演示'],
        source: 'manual',
        created_at: iso,
        updated_at: iso
      };
      notes.push(note);
      return { body: note };
    }

    const m = pathname.match(/^\\/v1\\/notes\\/(\\d+)$/);
    if (m) {
      const id = parseInt(m[1], 10);
      if (method === 'GET') return { body: findNote(id) };
      if (method === 'PUT') {
        const n = findNote(id);
        ['title', 'content', 'summary', 'category', 'tags'].forEach(k => {
          if (body[k] !== undefined && body[k] !== null) n[k] = body[k];
        });
        n.updated_at = new Date().toISOString();
        return { body: n };
      }
      if (method === 'DELETE') {
        notes = notes.filter(x => x.id !== id);
        return { body: { ok: true, id } };
      }
    }

    if (pathname === '/v1/search') {
      const terms = termsOf(body.q);
      const hit = notes
        .map(n => ({ n, s: score(n, terms) }))
        .filter(x => x.s > 0)
        .sort((a, b) => b.s - a.s);
      const top = hit.slice(0, body.top_k || 10).map(x => ({
        id: x.n.id,
        title: x.n.title,
        summary: x.n.summary,
        category: x.n.category,
        tags: x.n.tags,
        score: Math.round(x.s * 100) / 100000,
        created_at: x.n.created_at
      }));
      return {
        body: { results: top, total: hit.length, returned: top.length, mode: 'hybrid', degraded_reason: '' }
      };
    }

    if (pathname === '/v1/ingest') {
      const text = String(body.text || '').trim();
      if (!text) return { status: 422, body: { detail: '内容不能为空' } };
      const iso = new Date().toISOString();
      const note = {
        id: ++seq,
        title: body.title || text.slice(0, 18),
        summary: text.slice(0, 60),
        content: text,
        category: body.category || '收集箱',
        tags: (body.tags && body.tags.length) ? body.tags : ['AI 整理', '待归类'],
        source: 'ai_ingest',
        created_at: iso,
        updated_at: iso
      };
      notes.push(note);
      return {
        body: {
          id: note.id, title: note.title, summary: note.summary,
          category: note.category, tags: body.tags || note.tags,
          created_at: iso, classifier_used: 'llm（演示）', llm_error: ''
        }
      };
    }

    if (pathname === '/v1/admin/stats') {
      return {
        body: {
          notes: notes.length, fts_rows: notes.length, fts_missing: 0,
          fts_ready: true, vectors: notes.length, vector_dim: 1024,
          integrity: 'ok', notes_dir: '（演示版：数据仅存于浏览器内存）'
        }
      };
    }
    if (pathname === '/v1/admin/sync') {
      return {
        body: {
          ok: true, files: notes.length, imported: 0,
          updated: 0, removed: 0, exported: 0, errors: []
        }
      };
    }
    if (pathname === '/v1/admin/export') {
      return { blob: blobs() };
    }
    if (pathname === '/v1/sync/browse') {
      return { body: { ok: true, path: search.get('path') || '', dirs: ['我的坚果云', 'Obsidian', 'work'] } };
    }
    if (pathname === '/v1/sync/test') {
      return { body: { ok: true, message: '演示版：WebDAV 连接为模拟结果', latency_ms: 312 } };
    }
    if (pathname === '/v1/sync/preview') {
      return {
        body: {
          ok: true, dry_run: true,
          summary: { upload: 0, download: 0, delete_local: 0, delete_remote: 0,
                     conflict: 0, skipped: notes.length },
          planned: [], warnings: [], errors: []
        }
      };
    }
    if (pathname === '/v1/sync/run') {
      return { body: { ok: true, message: '演示版：已模拟同步', status_url: '/v1/sync/status' } };
    }
    if (pathname === '/v1/sync/status') {
      return {
        body: {
          running: false, message: '', last_run_at: '刚刚',
          last_report: {
            ok: true, uploaded: 2, downloaded: 1, deleted: 0,
            remote_deleted: 0, conflicts: 0, skipped: 5,
            errors: [], conflict_files: []
          }
        },
        headers: { 'X-Total-Count': total }
      };
    }

    return { body: {} };
  }

  const realFetch = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    let parsed;
    try {
      parsed = new URL(url, location.origin);
    } catch (e) {
      return realFetch(input, init);
    }
    if (!parsed.pathname.startsWith('/v1/')) {
      return realFetch(input, init);   // 非接口请求（字体、图片等）照常走网络
    }

    const method = String((init && init.method) || 'GET').toUpperCase();
    let body = {};
    if (init && init.body) {
      try { body = JSON.parse(init.body); } catch (e) { body = {}; }
    }

    await new Promise(r => setTimeout(r, 50 + Math.random() * 80));  // 模拟网络延迟

    const out = route(parsed.pathname, parsed.searchParams, method, body);
    if (out.blob) {
      return new Response(out.blob, { status: 200 });
    }
    return new Response(JSON.stringify(out.body || {}), {
      status: out.status || 200,
      headers: { 'Content-Type': 'application/json', ...(out.headers || {}) }
    });
  };

  function banner() {
    const el = document.createElement('div');
    el.setAttribute('role', 'note');
    el.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:9999;' +
      'padding:8px 14px;border-radius:999px;font-size:12px;line-height:1.4;' +
      'background:rgba(28,24,20,.92);color:#f0e6d2;border:1px solid rgba(212,175,110,.45);' +
      'box-shadow:0 6px 24px rgba(0,0,0,.28);backdrop-filter:blur(6px)';
    el.textContent = '演示版 · 数据仅存于当前浏览器，刷新后重置';
    document.body.appendChild(el);
    document.title = '记忆档案馆 · 演示版';
  }

  window.MH_DEMO = { banner: banner };
})();
""".replace("__NOTES__", notes_json).replace("__SETTINGS__", settings_json).replace("__ZIP__", zip_b64)


OLD_BOOT = """if (currentKey) {
  $('apiKey').value = currentKey;
  loadSettings().then(loadNotes);
} else {
  showGate();
}"""

NEW_BOOT = """if (window.MH_DEMO) {
  // 演示版：不需要密钥，直接进入；顺手让密钥门彻底失效
  window.showGate = function () {};
  MH_DEMO.banner();
  const gateEl = $('gate');
  if (gateEl) gateEl.classList.remove('open');
  currentKey = currentKey || 'demo_key_not_required';
  $('apiKey').value = currentKey;
  loadSettings().then(loadNotes);
} else if (currentKey) {
  $('apiKey').value = currentKey;
  loadSettings().then(loadNotes);
} else {
  showGate();
}"""

BOOT_MARK = "/* ================= 启动 ================= */"


def main() -> None:
    html = SRC.read_text(encoding="utf-8")

    if html.count(BOOT_MARK) != 1:
        raise SystemExit("启动标记不唯一，源码结构已变化，请检查")
    if html.count(OLD_BOOT) != 1:
        raise SystemExit("启动分支不唯一，源码结构已变化，请检查")

    # 1) 服务端注入的占位符在静态托管下不存在
    html = html.replace("{{KEY_PATH}}", "（演示版无需密钥）")
    html = html.replace("{{NOTES_DIR}}", "（演示版：数据仅存于浏览器）")

    # 2) 在启动前注入 fetch 拦截层（此时所有函数已定义，尚未发起请求）
    html = html.replace(BOOT_MARK, build_mock_js() + "\n" + BOOT_MARK)

    # 3) 跳过密钥门
    html = html.replace(OLD_BOOT, NEW_BOOT)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    # 固定用 LF，避免 Windows 上写出行尾差异影响 diff
    OUT.write_text(html, encoding="utf-8", newline="\n")

    print(json.dumps({
        "output": str(OUT),
        "bytes": OUT.stat().st_size,
        "kb": round(OUT.stat().st_size / 1024, 1),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
