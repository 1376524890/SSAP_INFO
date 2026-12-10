"""The platform's campus wall intake as the collector calls it.

The collector never opens the database: it holds a service token and posts one report per run
and board to the platform (``POST /api/intake/campus-wall/observations``). What a report carries
is set out in CONTRACT.md next to the service README.
"""
import json
import socket
import time
import urllib.error
import urllib.request

OBSERVATIONS = "/api/intake/campus-wall/observations"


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

    def submit(self, report):
        """Post one report and return the platform's answer.

        A 4xx or 5xx answer is final for this attempt and raised at once. An unreachable platform
        is retried with growing gaps: the report may always be sent again as it is.
        """
        data = json.dumps(report, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base_url + OBSERVATIONS, data=data, method="POST", headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read() or b"{}")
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
