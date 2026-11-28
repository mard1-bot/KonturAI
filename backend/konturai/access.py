import asyncio
import base64
import binascii
import hmac
import os
from ipaddress import ip_address
from math import ceil
from pathlib import Path
from time import monotonic
from urllib.parse import SplitResult, urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
MAX_LOGIN_FAILURES = 8
LOGIN_WINDOW_SECONDS = 60
MAX_LOGIN_CLIENTS = 4096


def parse_origin(value: str) -> SplitResult:
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"} or not parts.hostname
        or parts.username is not None or parts.path or parts.query or parts.fragment
        or any(not (c.isascii() and (c.isalnum() or c in ".-:[]")) for c in parts.netloc)
        or parts.port == 0 or parts.netloc.endswith(":")
    ):
        raise ValueError("invalid HTTP origin")
    return parts


def origin_of(parts: SplitResult) -> str:
    authority = parts.netloc.lower()
    default_port = "443" if parts.scheme == "https" else "80"
    authority = authority.removesuffix(f":{default_port}") if parts.port == int(default_port) else authority
    return f"{parts.scheme}://{authority}"


def read_password() -> str:
    if os.getenv("KONTURAI_PASSWORD") or os.getenv("KONTURAI_LEGACY_PASSWORD_CONFIGURED") == "1":
        raise ValueError("Перенесите пароль из KONTURAI_PASSWORD в файл KONTURAI_PASSWORD_FILE.")
    path = os.getenv("KONTURAI_PASSWORD_FILE")
    if not path:
        return ""
    try:
        with Path(path).open(encoding="utf-8") as secret:
            raw = secret.read(1027)
            password = raw.rstrip("\r\n")
    except (OSError, UnicodeError) as error:
        raise ValueError("Не удалось прочитать файл пароля КонтурAI.") from error
    if len(raw) > 1026 or not password.strip() or len(password) > 1024 or "\n" in password or "\r" in password:
        raise ValueError("Файл пароля должен содержать одну непустую строку длиной до 1024 символов.")
    return password


class AccessPolicy:
    def __init__(self, app: ASGIApp, *, public_origin: str, password: str, local_gateway: str = ""):
        self.app = app
        self.local_gateway = local_gateway
        self.public = parse_origin(public_origin) if public_origin else None
        if password and (not self.public or self.public.scheme != "https"):
            raise ValueError("Для входа по паролю задайте KONTURAI_PUBLIC_ORIGIN с HTTPS.")
        if self.public and self.public.hostname not in LOCAL_HOSTS and not password:
            raise ValueError("Для сетевого адреса нужны HTTPS и KONTURAI_PASSWORD_FILE.")
        self.credentials = f"konturai:{password}".encode() if password else None
        self.failed_logins: dict[str | None, tuple[int, float]] = {}

    def request_origin(self, scheme: str, headers: Headers) -> str:
        authorities = headers.getlist("host")
        if len(authorities) != 1:
            raise ValueError("invalid host")
        parts = parse_origin(f"{scheme}://{authorities[0]}")
        if self.public and origin_of(parts._replace(scheme=self.public.scheme)) == origin_of(self.public):
            return origin_of(self.public)
        if parts.hostname in LOCAL_HOSTS:
            return origin_of(parts)
        raise ValueError("untrusted host")

    async def gateway_peer(self, scope: Scope) -> bool:
        client = scope.get("client")
        if not self.local_gateway or client is None:
            return False
        try:
            addresses = await asyncio.get_running_loop().getaddrinfo(self.local_gateway, None)
            return any(address[4][0] == client[0] for address in addresses)
        except OSError:
            return False

    async def local_peer(self, scope: Scope) -> bool:
        client = scope.get("client")
        if client is None:
            return False
        try:
            return ip_address(client[0]).is_loopback or await self.gateway_peer(scope)
        except ValueError:
            return False

    def authenticated(self, header: str) -> bool:
        scheme, _, token = header.partition(" ")
        if self.credentials is None or scheme.lower() != "basic":
            return False
        try:
            return hmac.compare_digest(base64.b64decode(token, validate=True), self.credentials)
        except (ValueError, binascii.Error):
            return False

    @staticmethod
    def login_address(scope: Scope, headers: Headers, trusted_gateway: bool) -> str:
        if trusted_gateway:
            forwarded = headers.getlist("x-real-ip")
            if len(forwarded) == 1:
                try:
                    address = ip_address(forwarded[0])
                    return str(getattr(address, "ipv4_mapped", None) or address)
                except ValueError:
                    pass
        client = scope.get("client")
        return client[0] if client else ""

    def check_login(self, header: str, client: str) -> tuple[bool, int]:
        if not header:
            return False, 0
        now = monotonic()
        while self.failed_logins:
            oldest, (_, expires) = next(iter(self.failed_logins.items()))
            if expires > now:
                break
            del self.failed_logins[oldest]

        # Keep active IP limits even when the table is full by sharing one overflow window.
        key = client if client in self.failed_logins or len(self.failed_logins) < MAX_LOGIN_CLIENTS else None
        failures, expires = self.failed_logins.get(key, (0, now + LOGIN_WINDOW_SECONDS))
        if failures >= MAX_LOGIN_FAILURES:
            return False, ceil(expires - now)

        valid = self.authenticated(header)
        if not valid:
            self.failed_logins[key] = (failures + 1, expires)
        return valid, 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        scheme = scope["scheme"]
        trusted_gateway = False
        if scheme == "http" and headers.getlist("x-forwarded-proto") == ["https"]:
            trusted_gateway = await self.gateway_peer(scope)
            if trusted_gateway:
                scheme = "https"
        try:
            current_origin = self.request_origin(scheme, headers)
        except ValueError:
            await JSONResponse({"detail": "Недоверенный адрес приложения."}, status_code=400)(scope, receive, send)
            return

        if scope["method"] not in SAFE_METHODS:
            origins = headers.getlist("origin")
            if (origins and origins != [current_origin]) or headers.get("sec-fetch-site") == "cross-site":
                await JSONResponse({"detail": "Запрос с другого сайта отклонён."}, status_code=403)(scope, receive, send)
                return

        if self.credentials is None and not await self.local_peer(scope):
            await JSONResponse({"detail": "Локальный режим доступен только на этом компьютере."}, status_code=403)(
                scope, receive, send,
            )
            return

        if self.credentials and scope["path"] != "/api/health":
            if scheme != "https":
                await JSONResponse({"detail": "Вход доступен только через HTTPS."}, status_code=403)(scope, receive, send)
                return
            valid, retry_after = self.check_login(
                headers.get("authorization", ""), self.login_address(scope, headers, trusted_gateway),
            )
            if retry_after:
                await JSONResponse(
                    {"detail": "Слишком много неудачных попыток входа. Повторите попытку позже."},
                    status_code=429, headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
                )(scope, receive, send)
                return
            if not valid:
                await JSONResponse(
                    {"detail": "Требуется вход."}, status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="KonturAI", charset="UTF-8"', "Cache-Control": "no-store"},
                )(scope, receive, send)
                return

        scope.setdefault("state", {})["export_origin"] = origin_of(self.public) if self.public else current_origin

        async def send_private(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        response_send = send_private if self.credentials and scope["path"].startswith("/api/") else send
        await self.app(scope, receive, response_send)
