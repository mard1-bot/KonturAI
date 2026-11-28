import logging
from collections import Counter
from threading import Lock
from time import monotonic

from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger("uvicorn.error")


class ServiceMetrics:
    def __init__(self):
        self.lock = Lock()
        self.started = monotonic()
        self.responses: Counter[int] = Counter()
        self.requests_in_flight = 0
        self.completed = 0
        self.duration = 0.0
        self.model_errors = 0

    def generation_failed(self) -> None:
        with self.lock:
            self.model_errors += 1

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "uptime_seconds": int(monotonic() - self.started),
                "requests_in_flight": self.requests_in_flight,
                "responses_total": self.completed,
                "responses_by_status": dict(sorted(self.responses.items())),
                "mean_response_ms": round(self.duration * 1000 / max(1, self.completed), 1),
                "model_errors": self.model_errors,
            }


class MonitorRequests:
    def __init__(self, app: ASGIApp, metrics: ServiceMetrics):
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] != "http" or not scope["path"].startswith("/api/")
                or scope["path"] in {"/api/health", "/api/metrics"}):
            await self.app(scope, receive, send)
            return
        start = monotonic()
        status = 500
        with self.metrics.lock:
            self.metrics.requests_in_flight += 1

        async def count(response):
            nonlocal status
            if response["type"] == "http.response.start":
                status = response["status"]
            await send(response)

        try:
            await self.app(scope, receive, count)
        except Exception:
            status = 500
            raise
        finally:
            elapsed = monotonic() - start
            with self.metrics.lock:
                self.metrics.requests_in_flight -= 1
                self.metrics.completed += 1
                self.metrics.responses[status] += 1
                self.metrics.duration += elapsed
            if status >= 500:
                logger.warning("Application request failed status=%d duration_ms=%.1f", status, elapsed * 1000)
