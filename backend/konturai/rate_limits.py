from collections import deque
from math import ceil
from time import monotonic

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

WINDOW_SECONDS = 60
REQUEST_LIMITS = {"conversations": 60, "memory": 30, "messages": 60, "reports": 20}


class WorkspaceRateLimits:
    def __init__(self, app: ASGIApp):
        self.app = app
        self.requests: dict[str, deque[float]] = {key: deque() for key in REQUEST_LIMITS}
        self.generating = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        operation = ""
        if scope["type"] == "http" and scope["method"] == "POST":
            path = scope["path"].strip("/").split("/")
            if len(path) == 2 and path[0] == "api" and path[1] in {"conversations", "memory", "reports"}:
                operation = path[-1]
            elif len(path) == 4 and path[:2] == ["api", "conversations"] and path[3] == "messages":
                operation = "messages"
            elif len(path) == 6 and path[:2] == ["api", "reports"] and path[3] == "sections" and path[5] == "generate":
                operation = "messages"
        if not operation:
            await self.app(scope, receive, send)
            return

        now = monotonic()
        requests = self.requests[operation]
        while requests and now - requests[0] >= WINDOW_SECONDS:
            requests.popleft()
        retry_after = 0
        if len(requests) >= REQUEST_LIMITS[operation]:
            retry_after = max(1, ceil(WINDOW_SECONDS - (now - requests[0])))
        elif operation == "messages" and self.generating:
            retry_after = 2
        if retry_after:
            await JSONResponse(
                {"detail": "Слишком много запросов. Повторите попытку позже."}, status_code=429,
                headers={"Retry-After": str(retry_after)},
            )(scope, receive, send)
            return

        requests.append(now)
        if operation != "messages":
            await self.app(scope, receive, send)
            return
        self.generating = True
        try:
            await self.app(scope, receive, send)
        finally:
            self.generating = False
