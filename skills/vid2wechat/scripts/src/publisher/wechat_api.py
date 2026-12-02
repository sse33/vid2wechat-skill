"""微信公众号官方接口客户端（永久封面素材上传 + 草稿箱自动投递）。"""

from __future__ import annotations

import json
import mimetypes
import os
import ssl
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from src.config import is_wechat_configured, load_env_cascade, resolve_workdir

API_BASE = "https://api.weixin.qq.com/cgi-bin"
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
MAX_DIGEST_CHARS = 120


class WeChatNotConfiguredError(ValueError):
    """未配置微信公众号 OpenAPI 凭据（公众号投递属于可选环节，流水线可止步于 HTML 预览）。"""


def _build_ssl_context() -> ssl.SSLContext:
    """构建标准 TLS 校验上下文；兼容 macOS 官方安装包未挂载系统根证书的情况。"""
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and Path("/etc/ssl/cert.pem").is_file():
        ctx.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return ctx


def load_dotenv_file(dotenv_path: Path | None = None, workdir: Path | None = None) -> dict[str, str]:
    """级联读取 .env 文件（兼容旧调用签名，同时支持工作区与 ~/.config/vid2wechat/.env）。"""
    load_env_cascade(workdir=workdir, explicit_dotenv=dotenv_path)
    return dict(os.environ)


def _truncate_digest(digest: str, limit: int = MAX_DIGEST_CHARS) -> str:
    """确保公众号摘要不超过官方 120 字上限（避免 45004 description size out of limit）。"""
    text = digest.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip("，。；：、,. ") + "…"


class WeChatMPPublisher:
    @staticmethod
    def is_configured(workdir: Path | None = None) -> bool:
        return is_wechat_configured(workdir=workdir)

    def __init__(
        self,
        app_id: str | None = None,
        app_secret: str | None = None,
        dotenv_path: Path | None = None,
        workdir: Path | None = None,
        bypass_proxy: bool = True,
    ) -> None:
        load_dotenv_file(dotenv_path=dotenv_path, workdir=workdir)
        self.app_id = (app_id or os.environ.get("WECHAT_MP_APP_ID", "")).strip()
        self.app_secret = (app_secret or os.environ.get("WECHAT_MP_APP_SECRET", "")).strip()
        if not self.app_id or not self.app_secret:
            raise WeChatNotConfiguredError(
                "未配置微信公众号 OpenAPI（WECHAT_MP_APP_ID / WECHAT_MP_APP_SECRET）。\n"
                "提示：微信公众号投递为可选环节——未配置时流水线已完整产出 HTML 预览与一键复制排版台（html/index.html）；\n"
                "若你已开通公众号 API 并希望自动推送草稿箱，请在工作目录 .env 或 ~/.config/vid2wechat/.env 中填入上述两项。"
            )
        # 默认绕过本地科学上网代理直连国内微信服务器，防止出口 IP 随代理节点跳变触发 40164
        https_handler = urllib.request.HTTPSHandler(context=_build_ssl_context())
        self._opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler({}), https_handler)
            if bypass_proxy
            else urllib.request.build_opener(https_handler)
        )

    def _request_json(self, req: urllib.request.Request | str, timeout: int = 30) -> dict:
        with self._opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    @staticmethod
    def _raise_api_error(action: str, data: dict) -> None:
        errcode = data.get("errcode")
        errmsg = data.get("errmsg", "")
        if errcode == 40164:
            raise RuntimeError(
                f"{action}失败（IP 未加入白名单 40164）：请将报错中的出口 IP 填入微信开发者平台「API IP白名单」 -> {data}"
            )
        if errcode == 48001:
            raise RuntimeError(f"{action}失败（当前账号无此接口权限 48001）：{data}")
        raise RuntimeError(f"{action}失败: {data}")

    def get_access_token(self, force_refresh: bool = False) -> str:
        """调用官方推荐的 stable_token 接口获取稳定版调用凭据（不会导致多端旧 Token 互踢）。"""
        payload = {
            "grant_type": "client_credential",
            "appid": self.app_id,
            "secret": self.app_secret,
            "force_refresh": force_refresh,
        }
        raw = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{API_BASE}/stable_token",
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        data = self._request_json(req, timeout=20)
        if "access_token" not in data:
            self._raise_api_error("获取 stable_token", data)
        return data["access_token"]

    def _build_multipart_request(self, url: str, image_path: Path) -> urllib.request.Request:
        boundary = f"----Vid2WeChatBoundary{uuid.uuid4().hex}"
        ext = image_path.suffix.lower() or ".png"
        mime_type = mimetypes.guess_type(f"upload{ext}")[0] or "image/png"
        safe_filename = f"upload{ext}"
        file_bytes = image_path.read_bytes()
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="media"; filename="{safe_filename}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
        return urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )

    def upload_cover_material(self, access_token: str, image_path: Path) -> str:
        """上传永久图片素材，返回公众号草稿所需的 thumb_media_id。"""
        qs = urllib.parse.urlencode({"access_token": access_token, "type": "image"})
        req = self._build_multipart_request(f"{API_BASE}/material/add_material?{qs}", image_path)
        data = self._request_json(req, timeout=60)
        if "media_id" not in data:
            self._raise_api_error("上传封面素材", data)
        return data["media_id"]

    def upload_article_image(self, access_token: str, image_path: Path) -> str:
        """上传图文消息正文内的插图（不占用永久素材数上限），返回微信内部 mmbiz.qpic.cn URL。"""
        qs = urllib.parse.urlencode({"access_token": access_token})
        req = self._build_multipart_request(f"{API_BASE}/media/uploadimg?{qs}", image_path)
        data = self._request_json(req, timeout=60)
        if "url" not in data:
            self._raise_api_error("上传正文图片", data)
        return data["url"]

    def get_draft_count(self, access_token: str) -> int:
        """只读获取草稿箱总数（可用于无副作用验证草稿箱 API 权限与连通性）。"""
        qs = urllib.parse.urlencode({"access_token": access_token})
        data = self._request_json(f"{API_BASE}/draft/count?{qs}", timeout=20)
        if "total_count" not in data:
            self._raise_api_error("查询草稿箱总数", data)
        return int(data["total_count"])

    def push_draft(
        self,
        access_token: str,
        title: str,
        content_html: str,
        digest: str,
        thumb_media_id: str,
        author: str = "",
        content_source_url: str = "",
    ) -> str:
        """向微信公众号草稿箱新建图文草稿，返回草稿 media_id。"""
        payload = {
            "articles": [
                {
                    "title": title.strip(),
                    "author": author,
                    "digest": _truncate_digest(digest),
                    "content": content_html,
                    "content_source_url": content_source_url,
                    "thumb_media_id": thumb_media_id,
                    "need_open_comment": 1,
                    "only_fans_can_comment": 0,
                }
            ]
        }
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        qs = urllib.parse.urlencode({"access_token": access_token})
        req = urllib.request.Request(
            f"{API_BASE}/draft/add?{qs}",
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        data = self._request_json(req, timeout=30)
        if "media_id" not in data:
            self._raise_api_error("创建公众号草稿", data)
        return data["media_id"]
