"""HTTP 傳輸層：記錄每一次請求（去除簽章與金鑰），dry_run 時不送出寫入請求。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import requests

from bot.bridge.errors import GuardError

SENSITIVE_HEADERS = {"ok-access-key", "ok-access-sign", "ok-access-passphrase", "x-mbx-apikey"}
SENSITIVE_PARAMS = {"signature"}


@dataclass
class PreparedRequest:
    exchange: str
    method: str
    base_url: str
    path: str
    params: dict[str, Any] = field(default_factory=dict)
    body: Optional[Any] = None
    headers: dict[str, str] = field(default_factory=dict)
    private: bool = False
    write: bool = False  # 會改變帳戶狀態（下單、撤單、平倉）
    note: str = ""

    def redacted(self) -> dict[str, Any]:
        """回傳可安全列印／寫入紀錄的內容：不含簽章、不含 API key。"""
        headers = {
            k: ("***" if k.lower() in SENSITIVE_HEADERS else v) for k, v in self.headers.items()
        }
        params = {
            k: ("<signature omitted>" if k.lower() in SENSITIVE_PARAMS else v)
            for k, v in self.params.items()
        }
        out: dict[str, Any] = {
            "exchange": self.exchange,
            "method": self.method,
            "url": f"{self.base_url}{self.path}",
            "headers": headers,
        }
        if params:
            out["params"] = params
        if self.body is not None:
            out["body"] = self.body
        if self.note:
            out["note"] = self.note
        out["write"] = self.write
        return out


class Transport:
    """送出請求。dry_run=True 時，write 請求只記錄不送出。"""

    def __init__(
        self,
        dry_run: bool = True,
        session: Optional[requests.Session] = None,
        timeout: float = 15.0,
        sender: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.dry_run = dry_run
        self.session = session or requests.Session()
        self.timeout = timeout
        self.sender = sender
        self.recorded: list[dict[str, Any]] = []
        self.sent_writes = 0

    def execute(self, req: PreparedRequest) -> Any:
        entry = req.redacted()
        if req.write and self.dry_run:
            entry["sent"] = False
            entry["dry_run"] = True
            self.recorded.append(entry)
            return {"dry_run": True}
        if req.write and not req.private:
            raise GuardError("內部錯誤：寫入請求必須是已簽章的私有請求")
        entry["sent"] = True
        self.recorded.append(entry)
        if req.write:
            self.sent_writes += 1
        if self.sender is not None:
            return self.sender(req)
        return self._send(req)

    def _send(self, req: PreparedRequest) -> Any:
        url = f"{req.base_url}{req.path}"
        kwargs: dict[str, Any] = {"headers": dict(req.headers), "timeout": self.timeout}
        if req.params:
            kwargs["params"] = req.params
        if req.body is not None:
            kwargs["data"] = json.dumps(req.body, separators=(",", ":"))
        resp = self.session.request(req.method, url, **kwargs)
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text[:500]}
        return {"http_status": resp.status_code, "data": data}
