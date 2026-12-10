"""The platform's campus wall intake as the collector calls it.

The collector never opens the database: it holds a service token and posts one batch per
statistics week to the endpoint the platform already provides for the campus wall
(``POST /api/intake/campus-wall/batches``). The contract is the platform's: a batch is a complete
snapshot of one week for one department, a retry keeps its id and its content, and a changed
week is a new batch with a higher revision.
"""
import json
import socket
import time
import urllib.error
import urllib.request

BATCHES = "/api/intake/campus-wall/batches"


class PlatformError(RuntimeError):
    """The platform rejected or could not take a request."""

    def __init__(self, status, detail):
        super().__init__(f"平台返回 {status}：{detail}")
        self.status = status
        self.detail = detail


class Platform:
    def __init__(self, base_url, token, timeout=30, retries=3):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.retries = retries

    def submit_batch(self, batch):
        """Post one batch. Returns the platform's answer: batch id, status and whether it was a
        duplicate. A 4xx answer is final and raised at once; an unreachable platform is retried
        with growing gaps, since the same batch may always be sent again."""
        data = json.dumps(batch, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base_url + BATCHES, data=data, method="POST", headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read() or b"{}"), response.status
            except urllib.error.HTTPError as error:
                body = error.read()
                try:
                    detail = json.loads(body).get("detail", body.decode("utf-8", "replace"))
                except ValueError:
                    detail = body.decode("utf-8", "replace")
                raise PlatformError(error.code, str(detail)[:300]) from None
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as error:
                if attempt >= self.retries:
                    raise PlatformError(0, f"平台无法访问：{error}") from None
                time.sleep(2 ** attempt)
        raise PlatformError(0, "平台无法访问")
