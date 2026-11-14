"""Python client for the Binance Square Creator OpenAPI.

Reverse-engineered from the official Node.js reference implementation published by
Binance at https://github.com/binance/binance-skills-hub/tree/main/skills/binance/square-post
(scripts/lib.mjs, post-text.mjs, post-image.mjs) — endpoints, headers and payload
shapes below match that source, not guesswork.

Get an API key at https://www.binance.com/square/creator-center/home and set it as
BINANCE_SQUARE_OPENAPI_KEY. The key can only publish posts — it cannot touch account
assets or trading.
"""

from __future__ import annotations

import mimetypes
import time
from dataclasses import dataclass
from pathlib import Path

import requests

BASE_URL_V1 = "https://www.binance.com/bapi/composite/v1/public/pgc/openApi"
BASE_URL_V2 = "https://www.binance.com/bapi/composite/v2/public/pgc/openApi"

POLL_INTERVAL_SECONDS = 3
MAX_POLL_RETRIES = 10

# Known error codes surfaced by the API (from the official skill docs).
ERROR_CODES = {
    "220003": "API key not found",
    "220004": "API key expired",
    "220009": "Daily post limit exceeded (100 posts/day)",
    "220014": "Daily upload limit exceeded (400 uploads/day)",
    "20002": "Sensitive words detected",
    "20022": "Sensitive words detected",
    "20013": "Content length is limited",
    "20020": "Content body must not be empty",
    "220011": "Content body must not be empty",
    "30008": "Account posting restriction",
    "2000001": "Device posting restriction",
    "2000002": "Device posting restriction",
}


class BinanceSquareError(RuntimeError):
    def __init__(self, code: str, message: str):
        known = ERROR_CODES.get(str(code))
        detail = f" ({known})" if known else ""
        super().__init__(f"Binance Square API error [{code}]{detail}: {message}")
        self.code = code


@dataclass
class PublishResult:
    id: str | None
    share_link: str | None
    success_without_post_id: bool = False


class BinanceSquareClient:
    def __init__(self, api_key: str, session: requests.Session | None = None):
        if not api_key:
            raise ValueError("Missing Binance Square OpenAPI key")
        self._api_key = api_key
        self._session = session or requests.Session()

    def _headers(self) -> dict:
        return {
            "X-Square-OpenAPI-Key": self._api_key,
            "Content-Type": "application/json",
            "clienttype": "binanceSkill",
        }

    def _call(self, endpoint: str, body: dict, base_url: str = BASE_URL_V2) -> dict:
        resp = self._session.post(f"{base_url}{endpoint}", headers=self._headers(), json=body, timeout=30)

        if endpoint == "/content/add" and resp.status_code == 504:
            return {"id": None, "shareLink": None, "publishStatus": "success_without_post_id"}

        try:
            payload = resp.json()
        except ValueError as exc:
            raise BinanceSquareError("HTTP_" + str(resp.status_code), resp.text[:500]) from exc

        if payload.get("code") != "000000":
            raise BinanceSquareError(payload.get("code", "UNKNOWN"), payload.get("message", ""))
        return payload.get("data", {})

    def upload_image(self, image_path: str | Path) -> str:
        """Upload one image and return the processed image URL (blocks until ready)."""
        image_path = Path(image_path)
        content_type = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"

        presign = self._call("/image/presignedUrl", {"imageName": image_path.name})
        presigned_url, file_ticket = presign["presignedUrl"], presign["fileTicket"]

        with open(image_path, "rb") as f:
            put_resp = self._session.put(presigned_url, data=f, headers={"Content-Type": content_type}, timeout=60)
        put_resp.raise_for_status()

        for attempt in range(MAX_POLL_RETRIES):
            status = self._call("/image/imageStatus", {"fileTicket": file_ticket})
            if status.get("status") == 1:
                return status["imageUrl"]
            if status.get("status") == 2:
                raise BinanceSquareError("IMAGE_PROCESSING_FAILED", status.get("failedReason", ""))
            time.sleep(POLL_INTERVAL_SECONDS)
        raise TimeoutError(f"Image processing poll timed out after {MAX_POLL_RETRIES} retries")

    def _publish(self, body: dict) -> PublishResult:
        data = self._call("/content/add", body, base_url=BASE_URL_V1)
        return PublishResult(
            id=data.get("id"),
            share_link=data.get("shareLink"),
            success_without_post_id=data.get("publishStatus") == "success_without_post_id",
        )

    def post_text(self, text: str, title: str | None = None) -> PublishResult:
        """Short text post (no title) or a text-only long article (with title)."""
        body: dict = {"contentType": 2 if title else 1, "bodyTextOnly": text}
        if title:
            body["title"] = title
        return self._publish(body)

    def post_images(self, text: str, image_paths: list[str]) -> PublishResult:
        """Short post with up to 4 images."""
        if not 1 <= len(image_paths) <= 4:
            raise ValueError("image_paths must contain between 1 and 4 images")
        uploaded = [self.upload_image(p) for p in image_paths]
        body = {"contentType": 1, "bodyTextOnly": text, "imageList": uploaded}
        return self._publish(body)

    def post_article_with_cover(self, text: str, title: str, cover_image_path: str) -> PublishResult:
        """Long article with a single cover image."""
        cover_url = self.upload_image(cover_image_path)
        body = {"contentType": 2, "bodyTextOnly": text, "title": title, "cover": cover_url}
        return self._publish(body)
