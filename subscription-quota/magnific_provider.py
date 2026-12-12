import asyncio
import base64
import json
import time
from urllib.parse import parse_qs, urlsplit

from provider_support import AccountLoginRequired, Limit, QuotaError, number

try:
    import httpx2
    import win32crypt
    from pywintypes import error as DPAPIError
    from mcp import Client
    from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
except ImportError:
    Client = None


SERVER = "https://mcp.magnific.com"
ISSUER = "https://auth.magnific.com/realms/mcp"
TOKEN_URL = ISSUER + "/protocol/openid-connect/token"
SCOPE = "openid profile email mcp:custom-audience"
NEEDS_LOGIN = "請先在 Magnific 帳號列按「連接」。"


def _require_client():
    if Client is None:
        raise QuotaError("尚未安裝 Magnific 連接元件。請參考連接說明。")


def _protect(session, account_id):
    data = json.dumps(session).encode("utf-8")
    return base64.b64encode(win32crypt.CryptProtectData(data, None, account_id.encode(), None, None, 1)).decode()


def _unprotect(encrypted, account_id):
    try:
        _, raw = win32crypt.CryptUnprotectData(base64.b64decode(encrypted), account_id.encode(), None, None, 1)
        return json.loads(raw)
    except (ValueError, TypeError, DPAPIError) as exc:
        raise AccountLoginRequired("無法開啟這個帳號的 Magnific 登入。請重新連接。") from exc


class _OAuthStorage:
    def __init__(self):
        self.tokens = None
        self.client = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client):
        self.client = client


def _payload(result):
    if result.is_error:
        raise QuotaError("Magnific 未能完成查詢。請確認網頁帳號及訂閱後重試。")
    if isinstance(result.structured_content, dict) and result.structured_content:
        data = result.structured_content
    else:
        data = None
        for part in result.content:
            if part.type == "text":
                try:
                    data = json.loads(part.text)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    break
    if not isinstance(data, dict):
        raise QuotaError("Magnific 回傳的資料格式無法辨識。")
    if isinstance(data.get("data"), dict):
        return data["data"]
    if isinstance(data.get("result"), dict):
        return data["result"]
    return data


def _balance(data):
    sections = [section for section in (data, data.get("credits"), data.get("creditBalance"), data.get("balance"))
                if isinstance(section, dict)]
    for key in ("remainingCredits", "availableCredits", "creditsRemaining", "creditsAvailable",
                "remaining_credits", "available_credits", "credits_remaining", "credits_available",
                "remaining", "available", "creditBalance", "credit_balance", "balance", "credits"):
        for section in sections:
            value = number(section.get(key))
            if value is not None and value >= 0:
                plan = data.get("plan")
                tier = (plan.get("tier") or plan.get("name")) if isinstance(plan, dict) else plan or data.get("tier")
                label = f"剩餘點數 · {tier.strip()[:40]}" if isinstance(tier, str) and tier.strip() else "剩餘點數"
                return (Limit(label, credits=value),)
    raise QuotaError("Magnific 未提供可辨識的剩餘點數。保留上次的資料。")


async def _official_request(request):
    if (request.url.scheme != "https" or request.url.host not in {"mcp.magnific.com", "auth.magnific.com"}
            or request.url.port not in (None, 443)):
        raise QuotaError("Magnific 授權服務網址無法確認。")


def _http(**kwargs):
    return httpx2.AsyncClient(timeout=12, event_hooks={"request": [_official_request]}, **kwargs)


async def _verified_profile(client, expected_email):
    profile = _payload(await client.call_tool("account_profile", {}))
    for key in ("profile", "user", "account"):
        if isinstance(profile.get(key), dict):
            profile = profile[key]
            break
    email = profile.get("email")
    if not isinstance(email, str) or not email.strip():
        raise QuotaError("Magnific 未提供可核對的登入信箱。")
    if email.strip().casefold() != expected_email.casefold():
        raise AccountLoginRequired("Magnific 授權的信箱與這一列不同。請登入對應的帳號。")


async def _callback(reader, writer, received):
    try:
        request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
        method, target, _ = request.split(b"\r\n", 1)[0].decode("ascii").split()
        parsed = urlsplit(target)
        if method == "GET" and parsed.path == "/callback" and not received.done():
            received.set_result(parse_qs(parsed.query))
            status, body = "200 OK", b"Return to Subscription Quota to finish connecting."
        else:
            status, body = "404 Not Found", b"Not found."
        writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        await writer.drain()
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        writer.close()


def _session(client, tokens):
    return {"client": client.model_dump(mode="json"), "tokens": tokens.model_dump(mode="json"),
            "expires_at": time.time() + tokens.expires_in if tokens.expires_in is not None else None}


async def _connect(expected_email, save, on_auth, cancel_event):
    storage = _OAuthStorage()
    received = asyncio.get_running_loop().create_future()

    async def receive(reader, writer):
        await _callback(reader, writer, received)

    async def request_authorization(url):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != "auth.magnific.com":
            raise QuotaError("Magnific 授權服務網址無法確認。")
        on_auth(url, "")

    async def authorization_code():
        while not received.done():
            if cancel_event is not None and cancel_event.is_set():
                raise QuotaError("已取消 Magnific 授權。")
            await asyncio.sleep(0.15)
        query = received.result()
        if not query.get("code"):
            raise AccountLoginRequired("Magnific 授權未完成。請重新連接。")
        return AuthorizationCodeResult(code=query["code"][0], state=query.get("state", [None])[0],
                                       iss=query.get("iss", [None])[0])

    async with asyncio.timeout(300):
        if cancel_event is not None and cancel_event.is_set():
            raise QuotaError("已取消 Magnific 授權。")
        server = await asyncio.start_server(receive, "127.0.0.1", 0, limit=16_384)
        async with server:
            port = server.sockets[0].getsockname()[1]
            oauth = OAuthClientProvider(SERVER, OAuthClientMetadata(
                client_name="Subscription Quota", scope=SCOPE,
                redirect_uris=[f"http://127.0.0.1:{port}/callback"], token_endpoint_auth_method="none",
            ), storage, request_authorization, authorization_code)
            async with _http(auth=oauth) as http:
                async with Client(streamable_http_client(SERVER, http_client=http), mode="legacy") as client:
                    await _verified_profile(client, expected_email)
                    if cancel_event is not None and cancel_event.is_set():
                        raise QuotaError("已取消 Magnific 授權。")
                    if storage.client is None or storage.tokens is None:
                        raise QuotaError("Magnific 未提供可保存的登入。")
                    save(_session(storage.client, storage.tokens))
                    return _balance(_payload(await client.call_tool("account_balance", {})))


async def _refresh_token(session):
    client = OAuthClientInformationFull.model_validate(session["client"])
    prior = OAuthToken.model_validate(session["tokens"])
    if client.issuer != ISSUER or not prior.refresh_token:
        raise AccountLoginRequired("Magnific 登入已失效。請重新連接。")
    form = {"grant_type": "refresh_token", "refresh_token": prior.refresh_token,
            "client_id": client.client_id, "resource": SERVER}
    auth = None
    if client.token_endpoint_auth_method == "client_secret_basic":
        auth = (client.client_id, client.client_secret or "")
    elif client.token_endpoint_auth_method == "client_secret_post":
        form["client_secret"] = client.client_secret
    async with _http() as http:
        response = await http.post(TOKEN_URL, data=form, auth=auth)
        if response.status_code in (400, 401, 403):
            raise AccountLoginRequired("Magnific 登入已失效。請重新連接。")
        response.raise_for_status()
    tokens = OAuthToken.model_validate_json(response.content)
    if tokens.refresh_token is None:
        tokens.refresh_token = prior.refresh_token
    return _session(client, tokens)


def _errors(exc):
    if isinstance(exc, ExceptionGroup):
        for inner in exc.exceptions:
            yield from _errors(inner)
    else:
        yield exc


async def _usage(expected_email, session, save):
    expiry = session.get("expires_at")
    if expiry is not None and expiry <= time.time() + 30:
        session = await _refresh_token(session)
        save(session)
    for attempt in range(2):
        try:
            async with _http(headers={"Authorization": "Bearer " + session["tokens"]["access_token"]}) as http:
                async with Client(streamable_http_client(SERVER, http_client=http), mode="legacy") as client:
                    await _verified_profile(client, expected_email)
                    return _balance(_payload(await client.call_tool("account_balance", {})))
        except Exception as exc:
            rejected = any(isinstance(error, httpx2.HTTPStatusError) and error.response.status_code == 401
                           for error in _errors(exc))
            if not rejected:
                raise
            if attempt:
                raise AccountLoginRequired("Magnific 登入已失效。請重新連接。") from exc
            session = await _refresh_token(session)
            save(session)


def read_usage(account_id, email, encrypted_session, save_session, *, on_auth=None, cancel_event=None):
    _require_client()

    def save(session):
        save_session(_protect(session, account_id))

    async def load():
        if on_auth is not None:
            return await _connect(email, save, on_auth, cancel_event)
        if not encrypted_session:
            raise AccountLoginRequired(NEEDS_LOGIN)
        async with asyncio.timeout(30):
            return await _usage(email, _unprotect(encrypted_session, account_id), save)

    try:
        return asyncio.run(load())
    except QuotaError:
        raise
    except ExceptionGroup as exc:
        for error in _errors(exc):
            if isinstance(error, QuotaError):
                raise error from None
        raise QuotaError("無法取得 Magnific 額度。請確認連線或重新連接。") from None
    except TimeoutError:
        raise QuotaError("等待 Magnific 回應逾時。請重試。") from None
    except Exception:
        raise QuotaError("無法取得 Magnific 額度。請確認連線或重新連接。") from None
