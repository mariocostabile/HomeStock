"""Web app di HomeStock. Processo separato dal bot: non riceve mai il token di Telegram."""
import asyncio
import json
import re
import secrets
import time
import unicodedata
from collections import Counter
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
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
BODY_SECONDS = 10
MAX_OPEN_BODIES = 10  # richieste ancora in arrivo dallo stesso indirizzo
MAX_LOGINS = 30  # dallo stesso indirizzo, anche riusciti: ognuno occupa il processore
MAX_FAILED_LOGINS = 10
BLOCK_SECONDS = 15 * 60
MEMBER_WAIT = 6  # secondi di attesa per la verifica del bot, che guarda le richieste ogni secondo
# __Host- impedisce agli altri indirizzi dello stesso dominio di impostare questo cookie
COOKIE = "__Host-homestock"
ORIGIN = "{0.scheme}://{0.netloc}".format(urlsplit(config.WEB_URL or ""))
STATIC = Path(__file__).with_name("static")
# Percorsi completi: senza la barra finale nell'indirizzo il browser cercherebbe i file nella cartella sbagliata
PREFIX = urlsplit(config.WEB_URL or "").path.rstrip("/") + "/"
PAGE = (STATIC / "index.html").read_text(encoding="utf-8").replace("{prefix}", PREFIX)
COLUMNS = {"quantity": "quantita", "minimum": "soglia_minima"}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
                               "manifest-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


# Password da controllare insieme. Oltre si rifiuta subito, così le altre pagine continuano a rispondere
hashes = asyncio.Semaphore(8)
BUSY = "Troppi accessi insieme: riprova tra qualche secondo."
# Solo in memoria: gli indirizzi di chi si collega non si salvano
logins = {}  # indirizzo -> (accessi, errori, fine del conteggio)
open_bodies = Counter()


def client_address(request):
    """Chi si collega, secondo Tailscale. None se la richiesta non è passata da lì.

    Tailscale sostituisce questa intestazione. Può falsificarla solo un dispositivo del tailnet che arriva alla porta.
    """
    try:
        address = ip_address(request.headers.get("x-forwarded-for", ""))
    except ValueError:
        return None
    address = getattr(address, "ipv4_mapped", None) or address  # ::ffff:203.0.113.5 è un indirizzo IPv4
    # In IPv6 una sola casa ha una rete /64 intera
    return address if address.version == 4 else ip_network((address, 64), strict=False)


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
    address, body = client_address(request), b""
    if address and open_bodies[address] >= MAX_OPEN_BODIES:
        raise HTTPException(429, headers={"Connection": "close"})
    open_bodies[address] += 1
    try:
        async with asyncio.timeout(BODY_SECONDS):
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BODY:
                    return None
    except TimeoutError:
        raise HTTPException(408, headers={"Connection": "close"}) from None
    finally:
        open_bodies[address] -= 1
        if not open_bodies[address]:
            del open_bodies[address]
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


def with_session(response, token):
    response.set_cookie(COOKIE, token, max_age=accounts.SESSION_SECONDS, path="/", secure=True, httponly=True,
                        samesite="strict")
    return response


def session_token(request):
    """La sessione dal cookie col nome esatto. request.cookies toglie anche gli spazi non ASCII intorno ai nomi, che
    aggirano __Host-: un altro indirizzo del tailnet potrebbe far entrare qualcuno nell'account sbagliato"""
    for cookie in request.headers.get("cookie", "").split(";"):
        name, _, value = cookie.strip(" \t").partition("=")
        if name == COOKIE:
            return value
    return ""


def count_login(address):
    """Conta un accesso, per ora come errore. Falso se l'indirizzo ne ha già fatti troppi"""
    now = time.time()
    for old in [a for a, (*_, end) in logins.items() if end <= now]:
        del logins[old]
    total, errors, end = logins.get(address, (0, 0, now + BLOCK_SECONDS))
    if total >= MAX_LOGINS or errors >= MAX_FAILED_LOGINS:
        return False
    logins[address] = total + 1, errors + 1, end
    return True


async def limited(request, function, *args):
    """Esegue function, che calcola una password. Restituisce (risultato, errore da mostrare)"""
    if hashes.locked():
        return None, error(BUSY, 503)
    address = client_address(request)
    # L'errore si conta prima e si toglie a chi entra: tante richieste insieme non superano il limite
    if address and not count_login(address):
        return None, error("Troppi accessi da questa connessione: riprova tra 15 minuti.", 429)
    async with hashes:
        result = await run_in_threadpool(function, *args)
    if result and address in logins:
        total, errors, end = logins[address]
        logins[address] = total, max(0, errors - 1), end
    return result, None


async def login(request):
    fields = await read_fields(request, "id", "password")
    if not fields:
        return error("Richiesta non valida.")
    user_id, password = fields[0].strip(), fields[1]
    # Un ID Telegram sta in 52 bit
    valid = user_id.isascii() and user_id.isdigit() and len(user_id) <= 16 and len(password) <= accounts.MAX_PASSWORD_LENGTH
    session = secrets.token_urlsafe(32)
    entered, refused = await limited(request, lambda: valid and accounts.check_password(int(user_id), password, session))
    if refused:
        return refused
    if not entered:
        return error("ID o password non corretti. Dopo 5 errori l'accesso si blocca per 15 minuti.", 401)
    return with_session(JSONResponse({"id": int(user_id)}), session)


async def set_password(request):
    fields = await read_fields(request, "token", "password")
    if not fields:
        return error("Richiesta non valida.")
    problem = accounts.password_problem(fields[1])
    if problem:
        return error(problem)
    session = secrets.token_urlsafe(32)
    user_id, refused = await limited(request, accounts.set_password, *fields, session)
    if refused:
        return refused
    if user_id is None:
        return error("Il link è scaduto o è già stato usato. Scrivi /webapp al bot per averne uno nuovo.", 410)
    return with_session(JSONResponse({"id": user_id}), session)


async def logout(request):
    if token := session_token(request):
        await run_in_threadpool(accounts.delete_session, token)
    response = JSONResponse({})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


async def me(request):
    user_id = await run_in_threadpool(accounts.session_user, session_token(request))
    return JSONResponse({"id": user_id})


async def page(request):
    return HTMLResponse(PAGE)


# --- INVENTARIO ---
# owner_id è la chat dell'inventario. In privato la chat col bot ha lo stesso ID dell'utente

def inventory(user_id, owner_id, locked):
    def number(value):
        return int(value) if value.is_integer() else value

    def message(products, shopping_list_mode):
        text, url = utils.whatsapp_message(utils.format_inventory_message(products, shopping_list_mode))
        return {"text": text, "whatsapp": url}

    products = database.get_products(owner_id)
    return {
        "id": user_id,
        "group": owner_id if owner_id != user_id else None,
        "locked": locked,
        "groups": [{"id": chat_id, "title": title} for chat_id, title in accounts.user_groups(user_id)
                   if not locked or chat_id == owner_id],
        "categories": [{"id": c["id"], "name": c["nome"]} for c in database.get_categories(owner_id)],
        "products": [{"id": p["id"], "name": p["nome"], "category": p["categoria_id"],
                      "quantity": number(p["quantita"]), "minimum": number(p["soglia_minima"])} for p in products],
        "send": {"shopping": message([p for p in products if p["quantita"] <= p["soglia_minima"]], True),
                 "inventory": message(products, False)},
    }


def clean_name(text):
    name = database.clean_name(text)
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


def add_category(owner_id, name):
    found(database.add_category(owner_id, clean_name(name)), "Esiste già una categoria con questo nome.")


def rename_category(owner_id, category, name):
    found(database.update_category_name(owner_id, row_id(category), clean_name(name)),
          "Esiste già una categoria con questo nome.")


def delete_category(owner_id, category):
    database.delete_category(owner_id, row_id(category))


def add_product(owner_id, name, category, amount, minimum):
    found(database.add_product(owner_id, row_id(category), clean_name(name), quantity(amount), quantity(minimum)),
          "Categoria non trovata.")


def rename_product(owner_id, product, name):
    found(database.rename_product(owner_id, row_id(product), clean_name(name)))


def move_product(owner_id, product, category):
    found(database.update_product_category(owner_id, row_id(product), row_id(category)),
          "Prodotto o categoria non trovati.")


def delete_product(owner_id, product):
    database.delete_product(owner_id, row_id(product))


def set_product(owner_id, product, field, value):
    update = {"quantity": database.update_product_quantity, "minimum": database.update_product_threshold}[field]
    found(update(owner_id, row_id(product), quantity(value)))


def step_product(owner_id, product, field, step):
    found(database.step_product(owner_id, row_id(product), COLUMNS[field], {"1": 1, "-1": -1}[step]))


async def group_error(user_id, group):
    """Perché l'utente non può aprire il gruppo, None se può"""
    if re.fullmatch(r"-[0-9]{1,18}", group):
        for _ in range(int(MEMBER_WAIT / 0.1)):
            member = await run_in_threadpool(accounts.check_member, int(group), user_id)
            if member:
                return None
            if member is False:
                break
            await asyncio.sleep(0.1)
        else:
            return error("Il bot non risponde, quindi non posso verificare che fai parte del gruppo. Riprova tra poco.", 503)
    return error("Non fai parte di questo gruppo, oppure va riaperto scrivendo /webapp nel gruppo.", 403)


def for_user(action, *names):
    """Pagina che esegue action(owner_id, *campi) e restituisce l'inventario aggiornato"""
    def run(token, user_id, owner_id, locked, fields):
        if action is send_list:
            action(user_id, owner_id, *fields)
        elif action is only_group:
            action(token, user_id, owner_id)
            locked = True
        elif action:
            action(owner_id, *fields)
        return inventory(user_id, owner_id, locked)

    async def endpoint(request):
        # Il corpo prima dei controlli: chi lo invia lentamente non conserva un accesso già tolto
        fields = await read_fields(request, *names) if request.method == "POST" else []
        token = session_token(request)
        session = await run_in_threadpool(accounts.open_session, token)
        if session is None:
            return error("Accesso scaduto: entra di nuovo.", 401)
        user_id, only = session
        group = request.query_params.get("group")
        if only is not None:
            if request.method == "POST" and group != str(only):
                return error("Qui si apre solo un gruppo. Per gli altri inventari premi Esci e rientra.", 403)
            group = str(only)
        if group is not None:
            if refused := await group_error(user_id, group):
                return refused
            # La verifica può durare secondi: intanto l'accesso può essere stato chiuso
            if await run_in_threadpool(accounts.open_session, token) != session:
                return error("Accesso scaduto: entra di nuovo.", 401)
        if fields is None:
            return error("Richiesta non valida.")
        try:
            owner_id = user_id if group is None else int(group)
            response = JSONResponse(await run_in_threadpool(run, token, user_id, owner_id, only is not None, fields))
            return with_session(response, token) if await run_in_threadpool(accounts.renew_session, token) else response
        except database.Refused as e:
            return error(str(e), 409)
        except KeyError:
            return error("Richiesta non valida.")
    return endpoint


def send_list(user_id, owner_id, name):
    if name not in ("shopping", "inventory"):
        raise KeyError(name)
    found(accounts.request_list(user_id, owner_id, name), "Aspetta qualche secondo prima di inviare di nuovo.")


def only_group(token, user_id, owner_id):
    if owner_id == user_id:
        raise KeyError("group")
    accounts.only_group(token, owner_id)


app = Security(Starlette(routes=[
    Route("/", page),
    Route("/api/login", login, methods=["POST"]),
    Route("/api/password", set_password, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]),
    Route("/api/me", me),
    Route("/api/inventory", for_user(None)),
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
        ("only", only_group),
    )),
    Mount("/", StaticFiles(directory=STATIC)),
]))

if __name__ == "__main__":
    if not config.WEB_URL:
        raise ValueError("ERRORE: HOMESTOCK_WEB_URL manca")
    accounts.init_db()
    # L'unica intestazione del proxy che serve la legge client_address
    uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False, server_header=False, access_log=False,
                limit_concurrency=50)
