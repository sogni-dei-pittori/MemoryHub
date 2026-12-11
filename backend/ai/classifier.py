"""AI classifier: LLM when configured, rule-based otherwise."""
from __future__ import annotations

import json
import re

import httpx

from ..http_util import auth_headers, base_url_candidates, human_http_error

SYSTEM_PROMPT = """你是一个知识管理助手。给定一段原始文本，你要提取出：
1. title: 不超过 30 字的简洁标题
2. summary: 不超过 100 字的摘要
3. category: 一个简短的分类词（如 "工作"、"技术"、"生活"、"学习"、"想法"）
4. tags: 2~5 个关键词标签（每个不超过 8 字）

只输出 JSON，不要任何解释，格式如下：
{"title":"...","summary":"...","category":"...","tags":["...","..."]}"""


class ClassifierError(RuntimeError):
    pass


class RuleBasedClassifier:
    """Fallback when the LLM is disabled or unreachable."""

    name = "rules"

    CATEGORIES = ["工作", "技术", "生活", "学习", "想法", "inbox"]

    def classify(self, text: str, existing_tags: list[str]) -> dict:
        text_lower = text.lower()
        lines = [l.strip() for l in text.strip().split("\n") if l.strip()]
        title = lines[0][:30] if lines else "未命名"
        summary = lines[0][:100] if lines else ""

        category = "inbox"
        if any(k in text_lower for k in ["工作", "项目", "会议", "需求", "迭代", "老板", "客户"]):
            category = "工作"
        elif any(k in text_lower for k in ["python", "代码", "技术", "api", "sql", "fastapi", "bug", "deploy"]):
            category = "技术"
        elif any(k in text_lower for k in ["学习", "读书", "课程", "笔记", "教程", "文档"]):
            category = "学习"
        elif any(k in text_lower for k in ["生活", "吃", "玩", "旅行", "运动", "家"]):
            category = "生活"
        elif any(k in text_lower for k in ["想法", "idea", "灵感", "计划", "目标"]):
            category = "想法"

        tags = [t for t in existing_tags if t and t.lower() in text_lower]
        if not tags:
            candidates = re.findall(r"[\u4e00-\u9fa5]{2,4}|[a-zA-Z]{3,15}", text[:200])
            tags = list(dict.fromkeys(candidates))[:5]

        return {"title": title, "summary": summary, "category": category, "tags": tags}


class LLMClassifier:
    name = "llm"

    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self._working_base: str | None = None

    # ---- low level ----

    def _post_chat(self, payload: dict, timeout: float = 30.0) -> dict:
        errors = []
        headers = auth_headers(self.api_key)
        candidates = [self._working_base] if self._working_base else base_url_candidates(self.base_url)
        for base in candidates:
            try:
                with httpx.Client(timeout=timeout) as client:
                    r = client.post(f"{base}/chat/completions", json=payload, headers=headers)
            except httpx.HTTPError as e:
                errors.append(f"{base} 连接失败（{type(e).__name__}）")
                continue
            if r.status_code == 200:
                try:
                    data = r.json()
                    self._working_base = base
                    return data
                except ValueError:
                    errors.append(f"{base} 返回了非 JSON 响应")
                    continue
            errors.append(f"{base} → {human_http_error(r)}")
            # A rejected body may be caused by unsupported params, let caller retry
            if r.status_code in (400, 422):
                raise ClassifierError("retryable:" + "；".join(errors))
            if r.status_code in (401, 403):
                break
        raise ClassifierError("；".join(errors) or "无法连接模型服务")

    def ping(self, timeout: float = 20.0) -> str:
        """Cheap connectivity check used by the settings page."""
        data = self._post_chat({
            "model": self.model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 8,
        }, timeout=timeout)
        try:
            return str(data["choices"][0]["message"]["content"])[:80]
        except (KeyError, IndexError, TypeError):
            raise ClassifierError("响应格式异常，可能不是 OpenAI 兼容接口")

    def classify(self, text: str, existing_tags: list[str]) -> dict:
        user_msg = f"已有标签列表: {existing_tags}\n\n原始文本:\n{text}"
        base_payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.3,
        }

        # Many relay stations reject response_format, so try it last.
        content = None
        try:
            data = self._post_chat({**base_payload, "response_format": {"type": "json_object"}})
            content = data["choices"][0]["message"]["content"]
        except (ClassifierError, KeyError, IndexError, TypeError):
            data = self._post_chat(base_payload)
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                raise ClassifierError("模型返回格式异常")

        parsed = self._parse_json(content)
        if parsed is None:
            raise ClassifierError("模型没有返回合法 JSON")

        tags = parsed.get("tags") or []
        if not isinstance(tags, list):
            tags = [str(tags)]
        return {
            "title": str(parsed.get("title") or "未命名")[:30],
            "summary": str(parsed.get("summary") or "")[:100],
            "category": str(parsed.get("category") or "inbox")[:30],
            "tags": [str(t)[:20] for t in tags][:8],
        }

    @staticmethod
    def _parse_json(content) -> dict | None:
        if not isinstance(content, str):
            return None
        text = content.strip()
        # Strip ```json fences some models add
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        try:
            data = json.loads(text)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            pass
        # Fall back to the first {...} block
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                data = json.loads(match.group(0))
                return data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return None
        return None


def build_classifier(llm_cfg: dict):
    enabled = bool(llm_cfg.get("enabled"))
    api_key = str(llm_cfg.get("api_key") or "").strip()
    model = str(llm_cfg.get("model") or "").strip()
    base_url = str(llm_cfg.get("base_url") or "").strip()

    if enabled and api_key and model and base_url:
        return LLMClassifier(base_url=base_url, api_key=api_key, model=model)
    return RuleBasedClassifier()
