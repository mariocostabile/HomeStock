"""Web app di HomeStock. Processo separato dal bot: non riceve mai il token di Telegram."""
import json
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import accounts
import config

PORT = 8090
MAX_BODY = 4096
# __Host- impedisce agli altri indirizzi dello stesso dominio di impostare questo cookie
COOKIE = "__Host-homestock"
ORIGIN = "{0.scheme}://{0.netloc}".format(urlsplit(config.WEB_URL or ""))
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "form-action 'none'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


class Security:
    """Aggiunge le intestazioni e rifiuta le modifiche che non arrivano dalle nostre pagine.

    SameSite non basta: per il browser gli altri indirizzi del tailnet sono lo stesso sito.
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                names = {name.lower().encode() for name in HEADERS}
                message["headers"] = [h for h in message["headers"] if h[0].lower() not in names]
                message["headers"] += [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()]
            await send(message)

        if scope["method"] not in ("GET", "HEAD") and dict(scope["headers"]).get(b"origin") != ORIGIN.encode():
            return await JSONResponse({"error": "Richiesta non valida."}, 403)(scope, receive, send_with_headers)
        await self.app(scope, receive, send_with_headers)


async def read_fields(request, *names):
    """Campi di testo dal corpo JSON, o None se la richiesta è malformata"""
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return None
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return None
    try:
        data = json.loads(body)
        values = [data[name] for name in names]
        for value in values:
            value.encode()  # rifiuta ciò che non è testo valido
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    return values


def error(text, status=400):
    return JSONResponse({"error": text}, status)


async def logged_in(user_id):
    response = JSONResponse({"id": user_id})
    response.set_cookie(COOKIE, await run_in_threadpool(accounts.create_session, user_id),
                        max_age=accounts.SESSION_SECONDS, path="/", secure=True, httponly=True, samesite="strict")
    return response


async def login(request):
    fields = await read_fields(request, "id", "password")
    if not fields:
        return error("Richiesta non valida.")
    user_id, password = fields[0].strip(), fields[1]
    # Un ID Telegram sta in 52 bit
    valid = user_id.isascii() and user_id.isdigit() and len(user_id) <= 16 and len(password) <= accounts.MAX_PASSWORD_LENGTH
    if not valid or not await run_in_threadpool(accounts.check_password, int(user_id), password):
        return error("ID o password non corretti. Dopo 5 errori l'accesso si blocca per 15 minuti.", 401)
    return await logged_in(int(user_id))


async def set_password(request):
    fields = await read_fields(request, "token", "password")
    if not fields:
        return error("Richiesta non valida.")
    problem = accounts.password_problem(fields[1])
    if problem:
        return error(problem)
    user_id = await run_in_threadpool(accounts.set_password, *fields)
    if user_id is None:
        return error("Il link è scaduto o è già stato usato. Scrivi /webapp al bot per averne uno nuovo.", 410)
    return await logged_in(user_id)


async def logout(request):
    await run_in_threadpool(accounts.delete_session, request.cookies.get(COOKIE, ""))
    response = JSONResponse({})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


async def me(request):
    user_id = await run_in_threadpool(accounts.session_user, request.cookies.get(COOKIE, ""))
    return JSONResponse({"id": user_id})


app = Security(Starlette(routes=[
    Route("/api/login", login, methods=["POST"]),
    Route("/api/password", set_password, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]),
    Route("/api/me", me),
    Mount("/", StaticFiles(directory=Path(__file__).with_name("static"), html=True)),
]))

if __name__ == "__main__":
    if not config.WEB_URL:
        raise ValueError("ERRORE: HOMESTOCK_WEB_URL manca")
    accounts.init_db()
    # Le intestazioni del proxy non servono e chiunque arrivi alla porta può falsificarle
    uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False, server_header=False, access_log=False,
                limit_concurrency=50)
