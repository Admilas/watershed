"""Tiny HTTP helper (stdlib only) with retries, a polite User-Agent and
optional raw-response archiving. Tests replace `Http.get` with a fake."""
from __future__ import annotations

import gzip
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

USER_AGENT = "watershed-flow/0.1 (+https://github.com/Admilas/watershed)"
log = logging.getLogger("flow.http")


class HttpError(RuntimeError):
    def __init__(self, url: str, status: Optional[int], body: str = ""):
        super().__init__(f"{status} from {url}: {body[:300]}")
        self.url, self.status, self.body = url, status, body


class Http:
    def __init__(self, raw_dir: Optional[str] = None, retries: int = 2, timeout: float = 30.0):
        self.raw_dir = raw_dir
        self.retries = retries
        self.timeout = timeout

    @staticmethod
    def build_url(url: str, params: Optional[dict] = None) -> str:
        if not params:
            return url
        return f"{url}?{urllib.parse.urlencode(params, safe=',:*()')}"

    def get(self, url: str, params: Optional[dict] = None, headers: Optional[dict] = None) -> str:
        full = self.build_url(url, params)
        hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"}
        hdrs.update(headers or {})
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                req = urllib.request.Request(full, headers=hdrs)
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                last = HttpError(full, e.code, body)
                if e.code < 500 and e.code != 429:
                    break
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = HttpError(full, None, str(e))
            if attempt < self.retries:
                time.sleep(2 ** attempt)
        assert last is not None
        raise last

    def get_json(self, url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
                 archive: Optional[str] = None) -> Any:
        text = self.get(url, params, headers)
        self._archive(archive, text)
        return json.loads(text)

    def get_text(self, url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
                 archive: Optional[str] = None) -> str:
        text = self.get(url, params, headers)
        self._archive(archive, text)
        return text

    def _archive(self, name: Optional[str], text: str) -> None:
        """Keep the raw response so it can be re-parsed later without refetching."""
        if not (self.raw_dir and name):
            return
        stamp = time.strftime("%Y-%m-%d", time.gmtime())
        path = os.path.join(self.raw_dir, stamp, f"{name}-{time.strftime('%H%M%S', time.gmtime())}.gz")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as f:
            f.write(text)
