"""Web app di HomeStock. Processo separato dal bot: non riceve mai il token di Telegram."""
import json
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import accounts
import config
import constants
import database
import utils

PORT = 8090
MAX_BODY = 4096
# __Host- impedisce agli altri indirizzi dello stesso dominio di impostare questo cookie
COOKIE = "__Host-homestock"
ORIGIN = "{0.scheme}://{0.netloc}".format(urlsplit(config.WEB_URL or ""))
STATIC = Path(__file__).with_name("static")
# Percorsi completi: senza la barra finale nell'indirizzo il browser cercherebbe i file nella cartella sbagliata
PREFIX = urlsplit(config.WEB_URL or "").path.rstrip("/") + "/"
PAGE = (STATIC / "index.html").read_text(encoding="utf-8").replace("{prefix}", PREFIX)
COLUMNS = {"quantity": "quantita", "minimum": "soglia_minima"}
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


async def page(request):
    return HTMLResponse(PAGE)


# --- INVENTARIO ---
# In privato la chat col bot ha lo stesso ID dell'utente: è quello il proprietario dell'inventario

def inventory(user_id):
    def number(value):
        return int(value) if value.is_integer() else value

    def message(products, shopping_list_mode):
        text, url = utils.whatsapp_message(utils.format_inventory_message(products, shopping_list_mode))
        return {"text": text, "whatsapp": url}

    products = database.get_products(user_id)
    return {
        "id": user_id,
        "categories": [{"id": c["id"], "name": c["nome"]} for c in database.get_categories(user_id)],
        "products": [{"id": p["id"], "name": p["nome"], "category": p["categoria_id"],
                      "quantity": number(p["quantita"]), "minimum": number(p["soglia_minima"])} for p in products],
        "send": {"shopping": message([p for p in products if p["quantita"] <= p["soglia_minima"]], True),
                 "inventory": message(products, False)},
    }


def clean_name(text):
    name = " ".join(text.split())
    if not name or any(unicodedata.category(c) == "Cc" for c in name):
        raise database.Refused("Scrivi un nome.")
    if len(name) > constants.MAX_NAME_LENGTH:
        raise database.Refused(f"Nome troppo lungo: massimo {constants.MAX_NAME_LENGTH} lettere.")
    return name


def quantity(text):
    try:
        return utils.parse_quantity(text)
    except ValueError:
        raise database.Refused(f"Serve un numero intero da 0 a {constants.MAX_QUANTITY}.") from None


def row_id(text):
    """L'ID arriva dal browser: se non è un numero non corrisponde a niente"""
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 18 else -1


def found(ok, what="Prodotto non trovato: forse è già stato eliminato."):
    if not ok:
        raise database.Refused(what)


def add_category(user_id, name):
    found(database.add_category(user_id, clean_name(name)), "Esiste già una categoria con questo nome.")


def rename_category(user_id, category, name):
    found(database.get_category_by_id(user_id, row_id(category)), "Categoria non trovata.")
    found(database.update_category_name(user_id, row_id(category), clean_name(name)),
          "Esiste già una categoria con questo nome.")


def delete_category(user_id, category):
    database.delete_category(user_id, row_id(category))


def add_product(user_id, name, category, amount, minimum):
    found(database.add_product(user_id, row_id(category), clean_name(name), quantity(amount), quantity(minimum)),
          "Categoria non trovata.")


def rename_product(user_id, product, name):
    found(database.rename_product(user_id, row_id(product), clean_name(name)))


def move_product(user_id, product, category):
    found(database.update_product_category(user_id, row_id(product), row_id(category)),
          "Prodotto o categoria non trovati.")


def delete_product(user_id, product):
    database.delete_product(user_id, row_id(product))


def set_product(user_id, product, field, value):
    update = {"quantity": database.update_product_quantity, "minimum": database.update_product_threshold}[field]
    found(update(user_id, row_id(product), quantity(value)))


def step_product(user_id, product, field, step):
    found(database.step_product(user_id, row_id(product), COLUMNS[field], {"1": 1, "-1": -1}[step]))


def send_list(user_id, name):
    if name not in ("shopping", "inventory"):
        raise KeyError(name)
    found(accounts.request_list(user_id, name), "Aspetta qualche secondo prima di inviare di nuovo.")


def for_user(action, *names):
    """Pagina che esegue action(ID dell'utente, *campi) e restituisce l'inventario aggiornato"""
    def run(user_id, fields):
        action(user_id, *fields)
        return inventory(user_id)

    async def endpoint(request):
        user_id = await run_in_threadpool(accounts.session_user, request.cookies.get(COOKIE, ""))
        if user_id is None:
            return error("Accesso scaduto: entra di nuovo.", 401)
        fields = await read_fields(request, *names) if request.method == "POST" else []
        if fields is None:
            return error("Richiesta non valida.")
        try:
            return JSONResponse(await run_in_threadpool(run, user_id, fields))
        except database.Refused as e:
            return error(str(e), 409)
        except KeyError:
            return error("Richiesta non valida.")
    return endpoint


app = Security(Starlette(routes=[
    Route("/", page),
    Route("/api/login", login, methods=["POST"]),
    Route("/api/password", set_password, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]),
    Route("/api/me", me),
    Route("/api/inventory", for_user(lambda user_id: None)),
    *(Route(f"/api/{path}", for_user(action, *names), methods=["POST"]) for path, action, *names in (
        ("category/add", add_category, "name"),
        ("category/rename", rename_category, "id", "name"),
        ("category/delete", delete_category, "id"),
        ("product/add", add_product, "name", "category", "quantity", "minimum"),
        ("product/rename", rename_product, "id", "name"),
        ("product/move", move_product, "id", "category"),
        ("product/delete", delete_product, "id"),
        ("product/set", set_product, "id", "field", "value"),
        ("product/step", step_product, "id", "field", "step"),
        ("send", send_list, "list"),
    )),
    Mount("/", StaticFiles(directory=STATIC)),
]))

if __name__ == "__main__":
    if not config.WEB_URL:
        raise ValueError("ERRORE: HOMESTOCK_WEB_URL manca")
    accounts.init_db()
    # Le intestazioni del proxy non servono e chiunque arrivi alla porta può falsificarle
    uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False, server_header=False, access_log=False,
                limit_concurrency=50)
