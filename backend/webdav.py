"""极简 WebDAV 客户端（坚果云 / 任意标准 WebDAV 服务）。

只依赖四个动词：PROPFIND / GET / PUT / MKCOL。
坚果云的接入方式：网页端「账户信息 → 安全选项 → 添加应用密码」，
地址填 https://dav.jianguoyun.com/dav/，密码用应用密码而不是登录密码。
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlparse

import httpx

_DAV = "{DAV:}"

_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:">'
    "<d:prop>"
    "<d:resourcetype/>"
    "<d:getetag/>"
    "<d:getcontentlength/>"
    "<d:getlastmodified/>"
    "</d:prop>"
    "</d:propfind>"
)


class WebDAVError(RuntimeError):
    """远端拒绝或协议异常。"""


@dataclass
class RemoteFile:
    name: str
    etag: str
    size: int
    modified: float  # epoch 秒


def _basename(href: str) -> str:
    path = unquote(urlparse(href).path)
    return path.rstrip("/").rsplit("/", 1)[-1]


class WebDAVClient:
    def __init__(self, base_url: str, username: str, password: str,
                 timeout: float = 20.0, client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/") + "/"
        self._timeout = timeout
        # 依赖注入用于测试（MockTransport）
        self._client = client or httpx.Client(
            auth=httpx.BasicAuth(username, password), timeout=timeout
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "WebDAVClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------- operations

    def _url(self, path: str) -> str:
        return self.base_url + path.lstrip("/")

    def list_files(self, path: str = "") -> dict[str, RemoteFile]:
        """列出目录下的文件（不含子目录）。目录不存在时返回空 dict。"""
        r = self._client.request(
            "PROPFIND", self._url(path),
            headers={"Depth": "1"}, content=_PROPFIND_BODY,
        )
        if r.status_code == 404:
            return {}
        if r.status_code == 207:
            return self._parse_multistatus(r.text, path)
        raise WebDAVError(f"PROPFIND 失败: HTTP {r.status_code}")

    def _parse_multistatus(self, xml_text: str, path: str) -> dict[str, RemoteFile]:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as e:
            raise WebDAVError(f"远端返回了无法解析的目录数据: {e}") from e

        dir_prefix = "/" + path.strip("/")
        files: dict[str, RemoteFile] = {}
        for resp in root.iter(f"{_DAV}response"):
            href_el = resp.find(f"{_DAV}href")
            if href_el is None or not (href_el.text or "").strip():
                continue
            href = href_el.text.strip()

            prop = resp.find(f"{_DAV}propstat/{_DAV}prop")
            if prop is None:
                continue
            # 目录（含目标目录自身）跳过，只收文件
            if prop.find(f"{_DAV}resourcetype/{_DAV}collection") is not None:
                continue
            name = _basename(href)
            if not name or name == _basename(dir_prefix):
                continue

            etag_el = prop.find(f"{_DAV}getetag")
            size_el = prop.find(f"{_DAV}getcontentlength")
            mtime_el = prop.find(f"{_DAV}getlastmodified")
            modified = 0.0
            if mtime_el is not None and mtime_el.text:
                try:
                    modified = parsedate_to_datetime(mtime_el.text.strip()).timestamp()
                except (TypeError, ValueError):
                    pass
            try:
                size = int(size_el.text) if size_el is not None and size_el.text else 0
            except ValueError:
                size = 0
            files[name] = RemoteFile(
                name=name,
                etag=(etag_el.text or "").strip().strip('"') if etag_el is not None else "",
                size=size,
                modified=modified,
            )
        return files

    def get(self, name: str) -> bytes:
        r = self._client.get(self._url(name))
        if r.status_code != 200:
            raise WebDAVError(f"下载 {name} 失败: HTTP {r.status_code}")
        return r.content

    def put(self, name: str, data: bytes) -> None:
        r = self._client.put(self._url(name), content=data,
                             headers={"Content-Type": "text/markdown; charset=utf-8"})
        if r.status_code not in (200, 201, 204):
            raise WebDAVError(f"上传 {name} 失败: HTTP {r.status_code}")

    def delete(self, name: str) -> None:
        """删除远端文件；已不存在（404）视为成功，保证删除传播幂等。"""
        r = self._client.request("DELETE", self._url(name))
        if r.status_code not in (200, 204, 404):
            raise WebDAVError(f"删除远端 {name} 失败: HTTP {r.status_code}")

    def list_dirs(self, path: str = "") -> list[str]:
        """列出某目录下的子目录名（供前端目录选择器用）。目录不存在返回空列表。"""
        r = self._client.request(
            "PROPFIND", self._url(path),
            headers={"Depth": "1"}, content=_PROPFIND_BODY,
        )
        if r.status_code == 404:
            return []
        if r.status_code != 207:
            raise WebDAVError(f"PROPFIND 失败: HTTP {r.status_code}")
        try:
            root = ET.fromstring(r.text)
        except ET.ParseError as e:
            raise WebDAVError(f"远端返回了无法解析的目录数据: {e}") from e

        dirs: list[str] = []
        base = "/" + path.strip("/")
        for resp in root.iter(f"{_DAV}response"):
            href_el = resp.find(f"{_DAV}href")
            prop = resp.find(f"{_DAV}propstat/{_DAV}prop")
            if href_el is None or prop is None or not (href_el.text or "").strip():
                continue
            if prop.find(f"{_DAV}resourcetype/{_DAV}collection") is None:
                continue
            name = _basename(href_el.text.strip())
            if name and name != _basename(base):
                dirs.append(name)
        return sorted(dirs)

    def ensure_dir(self, path: str) -> None:
        """逐级创建远端目录；已存在（405）视为成功。"""
        parts = [p for p in path.strip("/").split("/") if p]
        for i in range(1, len(parts) + 1):
            r = self._client.request("MKCOL", self._url("/".join(parts[:i])))
            if r.status_code not in (200, 201, 405):
                raise WebDAVError(f"创建远端目录 {path} 失败: HTTP {r.status_code}")

    def probe(self) -> dict:
        """验证凭据并返回根目录概览（测试连接用）。"""
        r = self._client.request("PROPFIND", self.base_url,
                                  headers={"Depth": "0"}, content=_PROPFIND_BODY)
        if r.status_code == 401:
            raise WebDAVError("认证失败：请核对账号和应用密码")
        if r.status_code not in (207, 200):
            raise WebDAVError(f"服务器响应异常: HTTP {r.status_code}")
        return {"ok": True}

    def dir_exists(self, path: str) -> bool:
        """目录是否真实存在（区别于 list_files 把 404 当空目录）。"""
        r = self._client.request("PROPFIND", self._url(path),
                                  headers={"Depth": "0"}, content=_PROPFIND_BODY)
        if r.status_code == 404:
            return False
        if r.status_code not in (207, 200):
            raise WebDAVError(f"PROPFIND 失败: HTTP {r.status_code}")
        return True
