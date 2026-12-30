"""Prova la web app con un database temporaneo: python -m unittest"""
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

os.environ["HOMESTOCK_KEY"] = "ab" * 64
os.environ["HOMESTOCK_WEB_URL"] = "https://bots.example.ts.net/homestock/"

from starlette.testclient import TestClient

import accounts
import constants
import database
import web

ORIGIN = "https://bots.example.ts.net"
PASSWORD = "Frigo-pieno-26"


class WebTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(database, "DB_NAME", os.path.join(folder.name, "test.db"))
        patch.start()
        self.addCleanup(patch.stop)
        database.init_db()
        accounts.init_db()
        self.now = 1_000_000
        clock = mock.patch.object(accounts.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        web.logins.clear()

    def browser(self):
        return TestClient(web.app, base_url=ORIGIN, headers={"Origin": ORIGIN})

    def register(self, user_id=7, password=PASSWORD):
        browser = self.browser()
        response = browser.post("/api/password", json={"token": accounts.create_link(user_id), "password": password})
        self.assertEqual(response.status_code, 200, response.text)
        return browser

    def login(self, user_id="7", password=PASSWORD, browser=None):
        return (browser or self.browser()).post("/api/login", json={"id": user_id, "password": password})

    def user(self, browser):
        return browser.get("/api/me").json()["id"]

    def test_register_logout_login(self):
        browser = self.register()
        self.assertEqual(self.user(browser), 7)
        browser.post("/api/logout", json={})
        self.assertIsNone(self.user(browser))
        self.assertEqual(self.login(browser=browser).status_code, 200)
        self.assertEqual(self.user(browser), 7)
        self.assertIsNone(self.user(self.browser()))

    def raw(self, path, receive, cookie="", address="203.0.113.5"):
        """POST con il corpo consegnato a mano da receive: chiamata da eseguire e messaggi di risposta"""
        path, _, query = path.partition("?")
        headers = {"origin": ORIGIN, "content-type": "application/json", "cookie": cookie, "x-forwarded-for": address}
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "https",
                 "path": path, "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
                 "headers": [(k.encode(), v.encode("latin-1")) for k, v in headers.items()],
                 "client": ("127.0.0.1", 1), "server": ("bots.example.ts.net", 443)}
        sent = []

        async def send(message):
            sent.append(message)
        return web.app(scope, receive, send), sent

    def test_logout_invalidates_the_session_on_the_server(self):
        browser = self.register()
        token = browser.cookies[web.COOKIE]
        browser.post("/api/logout", json={})
        self.assertIsNone(accounts.session_user(token))

    def test_link_works_once_expires_and_is_replaced(self):
        used = accounts.create_link(7)
        self.assertEqual(accounts.set_password(used, PASSWORD), 7)
        self.assertIsNone(accounts.set_password(used, "un'altra password"))

        replaced, latest = accounts.create_link(7), accounts.create_link(7)
        self.assertIsNone(accounts.set_password(replaced, PASSWORD))
        self.now += accounts.LINK_SECONDS
        self.assertIsNone(accounts.set_password(latest, PASSWORD))
        self.assertEqual(self.login().status_code, 200)

    def test_same_link_used_together_works_once(self):
        token = accounts.create_link(7)
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda n: accounts.set_password(token, f"password numero {n}"), range(6)))
        self.assertEqual(sorted(map(str, results)), ["7"] + ["None"] * 5)

    def test_rejected_password_does_not_consume_the_link(self):
        token = accounts.create_link(7)
        for password, reason in (("Frigo-26", "12 caratteri"), ("Aa1-" * 60, "al massimo"),
                                 ("frigo-pieno-26", "una maiuscola."), ("FRIGO-PIENO-26", "una minuscola."),
                                 ("Frigo-pieno-si", "un numero."), ("Frigopieno2026", "un segno"),
                                 ("123456789012", "una maiuscola, una minuscola, un segno"),
                                 ("Password123!", "facile"), ("HomeStock-2026", "facile")):
            with self.subTest(password=password):
                response = self.browser().post("/api/password", json={"token": token, "password": password})
                self.assertEqual(response.status_code, 400)
                self.assertIn(reason, response.json()["error"])
        self.assertEqual(accounts.set_password(token, PASSWORD), 7)

    def test_wrong_password_and_unknown_id_look_the_same(self):
        self.register()
        wrong, unknown = self.login(password="sbagliata!!"), self.login(user_id="8")
        self.assertEqual((wrong.status_code, wrong.text), (unknown.status_code, unknown.text))
        with mock.patch.object(accounts, "_password_hash", wraps=accounts._password_hash) as hashing:
            self.login(user_id="8")
            self.assertEqual(hashing.call_count, 1)
        conn = database.get_connection()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM web_accounts").fetchone()[0], 1)
        conn.close()

    def test_five_errors_lock_the_account_for_a_while(self):
        browser = self.register()
        for _ in range(accounts.MAX_FAILURES):
            self.assertEqual(self.login(password="sbagliata!!").status_code, 401)
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.user(browser), 7)  # chi è già dentro resta dentro
        self.now += accounts.LOCK_SECONDS
        self.assertEqual(self.login().status_code, 200)

    def test_attempts_sent_together_do_not_exceed_the_limit(self):
        self.register()
        with ThreadPoolExecutor(12) as pool:
            list(pool.map(lambda n: accounts.check_password(7, f"tentativo {n}"), range(12)))
        self.assertFalse(accounts.check_password(7, PASSWORD))

    def test_correct_login_resets_the_errors(self):
        self.register()
        for _ in range(3):
            for _ in range(accounts.MAX_FAILURES - 1):
                self.login(password="sbagliata!!")
            self.assertEqual(self.login().status_code, 200)

    def test_new_password_unlocks_and_closes_every_session(self):
        browser, other = self.register(), self.register(user_id=8)
        for _ in range(accounts.MAX_FAILURES):
            self.login(password="sbagliata!!")
        self.register(password="Dispensa-vuota-7")
        self.assertIsNone(self.user(browser))
        self.assertEqual(self.user(other), 8)
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login(password="Dispensa-vuota-7").status_code, 200)

    def test_login_in_progress_does_not_survive_a_change(self):
        def new_password():
            accounts.set_password(accounts.create_link(7), "Dispensa-vuota-7")
        for change in (new_password, lambda: accounts.delete_account(7)):
            self.register()
            check = accounts.check_password

            def slow(*args):  # il proprietario agisce subito dopo il controllo della password
                result = check(*args)
                change()
                return result
            with mock.patch.object(accounts, "check_password", slow):
                browser = self.browser()
                self.login(browser=browser)
            self.assertIsNone(self.user(browser))

    def test_deletion_right_after_choosing_the_password(self):
        choose = accounts.set_password

        def slow(*args):
            result = choose(*args)
            accounts.delete_account(7)
            return result
        with mock.patch.object(accounts, "set_password", slow):
            self.assertIsNone(self.user(self.register()))

    def test_every_login_writes_to_disk(self):
        """La scrittura si sente nella durata: deve esserci sempre, o si scopre chi è iscritto"""
        self.register()
        self.register(user_id=9)
        for _ in range(accounts.MAX_FAILURES):
            accounts.check_password(9, "sbagliata!!")
        conn = database.get_connection()
        self.addCleanup(conn.close)
        for user_id in (7, 8, 9):  # iscritto, sconosciuto, bloccato
            before = conn.execute("PRAGMA data_version").fetchone()[0]
            accounts.check_password(user_id, "sbagliata!!")
            self.assertNotEqual(conn.execute("PRAGMA data_version").fetchone()[0], before, user_id)

    def test_password_hashes_use_few_threads(self):
        """Ogni thread che calcola un'impronta trattiene 16 MB"""
        used = set()

        def watched(*args, **kwargs):
            used.add(threading.get_ident())
            time.sleep(0.01)
            return bytes(64)
        with mock.patch.object(hashlib, "scrypt", watched), ThreadPoolExecutor(12) as pool:
            list(pool.map(lambda n: accounts.check_password(n, "sbagliata!!"), range(24)))
        self.assertLessEqual(len(used), 2)

    def test_too_many_logins_together_are_refused_at_once(self):
        browser, link = self.register(), accounts.create_link(8)
        with mock.patch.object(web, "hashes", asyncio.Semaphore(0)):
            self.assertEqual(self.login().status_code, 503)
            response = self.browser().post("/api/password", json={"token": link, "password": PASSWORD})
            self.assertEqual(response.status_code, 503)
            self.assertEqual(self.user(browser), 7)
        self.assertEqual(accounts.set_password(link, PASSWORD), 8)

    def test_errors_from_one_address_block_only_that_address(self):
        inside = self.register()
        limit = mock.patch.object(web, "MAX_FAILED_LOGINS", 3)
        limit.start()
        self.addCleanup(limit.stop)

        def login(address, user_id="8", password="sbagliata!!"):
            return self.browser().post("/api/login", json={"id": user_id, "password": password},
                                       headers={"X-Forwarded-For": address}).status_code
        for _ in range(web.MAX_FAILED_LOGINS + 1):  # chi entra davvero non fa errori
            self.assertEqual(login("203.0.113.5", "7", PASSWORD), 200)
        for blocked, same, other in (("203.0.113.5", "203.0.113.5", "203.0.113.6"),
                                     ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", "2001:db8:1:3::1")):
            for _ in range(web.MAX_FAILED_LOGINS):
                self.assertEqual(login(blocked), 401)
            with mock.patch.object(accounts, "check_password") as check:
                self.assertEqual(login(same, "7", PASSWORD), 429)
                check.assert_not_called()
            self.assertEqual(login(other, "7", PASSWORD), 200)
        self.assertEqual(self.user(inside), 7)
        self.now += web.BLOCK_SECONDS
        self.assertEqual(login("203.0.113.5", "7", PASSWORD), 200)
        self.assertEqual(login("203.0.113.5"), 401)
        self.assertEqual(len(web.logins), 1)  # gli indirizzi vecchi non restano in memoria

    def test_correct_logins_are_limited_too(self):
        """Altrimenti chi ha un account suo può occupare di continuo i posti di tutti"""
        self.register()

        def login(address):
            return self.browser().post("/api/login", json={"id": "7", "password": PASSWORD},
                                       headers={"X-Forwarded-For": address})
        with mock.patch.object(web, "MAX_LOGINS", 3):
            self.assertEqual([login("203.0.113.5").status_code for _ in range(4)], [200] * 3 + [429])
            self.assertIn("15 minuti", login("203.0.113.5").json()["error"])
            token = accounts.create_link(8)
            choose = {"token": token, "password": PASSWORD}
            blocked = self.browser().post("/api/password", json=choose, headers={"X-Forwarded-For": "203.0.113.5"})
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(login("203.0.113.6").status_code, 200)
        self.assertEqual(accounts.set_password(token, PASSWORD), 8)

    def test_every_form_of_an_address(self):
        def address(text):
            return web.client_address(mock.Mock(headers={"x-forwarded-for": text}))
        self.assertEqual(address("::ffff:203.0.113.5"), address("203.0.113.5"))
        self.assertNotEqual(address("::ffff:203.0.113.5"), address("::ffff:203.0.113.6"))
        self.assertEqual(address("2001:db8:1:2::1"), address("2001:db8:1:2:ffff::9"))
        self.assertIsNone(address(""))

    def test_unfinished_requests_are_closed(self):
        async def silent():
            await asyncio.sleep(60)

        async def many():
            calls = [self.raw("/api/login", silent) for _ in range(web.MAX_OPEN_BODIES + 3)]
            calls.append(self.raw("/api/login", silent, address="203.0.113.6"))
            await asyncio.wait_for(asyncio.gather(*(call for call, _ in calls)), 5)
            return [sent[0] for _, sent in calls]
        with mock.patch.object(web, "BODY_SECONDS", 0.2):
            for _ in range(2):  # finite le prime, l'indirizzo può riprovare
                answers = asyncio.run(many())
                self.assertEqual([a["status"] for a in answers], [408] * web.MAX_OPEN_BODIES + [429] * 3 + [408])
        self.assertIn((b"connection", b"close"), answers[0]["headers"])

    def test_access_removed_while_sending_the_request(self):
        accounts.save_group(-100, "Coinquilini")
        accounts.check_member(-100, 7)
        accounts.set_member(-100, 7, True)
        for path, revoke, status in (
                ("/api/category/add?group=-100", lambda: accounts.set_member(-100, 7, False), 403),
                ("/api/category/add", lambda: accounts.delete_account(7), 401)):
            token = self.register().cookies[web.COOKIE]

            async def receive():
                revoke()
                return {"type": "http.request", "body": json.dumps({"name": "Tardi"}).encode(), "more_body": False}
            call, sent = self.raw(path, receive, f"{web.COOKIE}={token}")
            asyncio.run(call)
            self.assertEqual(sent[0]["status"], status)
        self.assertEqual(database.get_categories(-100) + database.get_categories(7), [])

    def test_access_closed_while_waiting_for_the_bot(self):
        accounts.save_group(-100, "Coinquilini")
        browser = self.register()

        def answer():
            while not accounts.take_checks():
                time.sleep(0.02)
            accounts.delete_account(7)
            accounts.check_member(-100, 7)
            accounts.set_member(-100, 7, True)
        thread = threading.Thread(target=answer)
        thread.start()
        response = browser.post("/api/category/add?group=-100", json={"name": "Tardi"})
        thread.join()
        self.assertEqual(response.status_code, 401)
        self.assertEqual(database.get_categories(-100), [])

    def test_link_opens_only_the_account_it_shows(self):
        token = accounts.create_link(8)
        for shown in ("7", "", "08", "8.8"):
            response = self.browser().post("/api/password", json={"token": f"{shown}.{token}", "password": PASSWORD})
            self.assertEqual(response.status_code, 410, shown)
        self.assertEqual(accounts.set_password(f"8.{token}", PASSWORD), 8)  # il link vero vale ancora

    def test_similar_cookie_is_ignored(self):
        mine, other = (self.register(n).cookies[web.COOKIE] for n in (7, 9))

        async def empty():
            return {"type": "http.request", "body": b'{"name": "Mia"}', "more_body": False}
        for space in ("\xa0", "\x85"):  # per Starlette sono spazi e il nome diventa quello giusto
            for cookies in ((f"{web.COOKIE}={mine}", f"{space}{web.COOKIE}={other}"),
                            (f"{space}{web.COOKIE}={other}", f"{web.COOKIE}={mine}")):
                call, sent = self.raw("/api/category/add", empty, "; ".join(cookies))
                asyncio.run(call)
        self.assertEqual(len(database.get_categories(7)), 1)
        self.assertEqual(database.get_categories(9), [])

    def test_logout_without_access_does_not_touch_the_database(self):
        with mock.patch.object(accounts, "delete_session") as delete:
            self.assertEqual(self.browser().post("/api/logout", json={}).status_code, 200)
            delete.assert_not_called()

    def test_session_expires(self):
        browser = self.register()
        token = browser.cookies[web.COOKIE]
        self.now += accounts.SESSION_SECONDS
        self.assertIsNone(accounts.session_user(token))

    def test_changes_from_other_sites_are_refused(self):
        browser = self.register()
        for origin in ("https://sites.example.ts.net", "https://bots.example.ts.net.evil.com", "null", None):
            headers = {} if origin is None else {"Origin": origin}
            client = TestClient(web.app, base_url=ORIGIN, headers=headers, cookies=dict(browser.cookies))
            for path in ("/api/logout", "/api/login", "/api/password", "/api/product/delete", "/api/send"):
                self.assertEqual(client.post(path, json={}).status_code, 403)
        self.assertEqual(self.user(browser), 7)

    def test_malformed_requests_are_refused(self):
        self.register()
        browser = self.browser()
        json_type = {"Content-Type": "application/json"}
        for path in ("/api/login", "/api/password"):
            for body in (b"", b"[]", b"{}", b"\xff", b"[" * 4000, b'{"id": 7, "token": 7, "password": 7}',
                         b'{"id": "7", "token": "\\ud800", "password": "\\ud800"}', b'{"x": "' + b"x" * 5000 + b'"}'):
                self.assertEqual(browser.post(path, content=body, headers=json_type).status_code, 400, (path, body[:20]))
            self.assertEqual(browser.post(path, content=b"id=7").status_code, 400)
        for user_id in ("", "-7", "7 OR 1=1", "٧", "9" * 40):
            self.assertEqual(self.login(user_id=user_id).status_code, 401)

    def test_cookie_and_page_protections(self):
        response = self.browser().post("/api/password", json={"token": accounts.create_link(7), "password": PASSWORD})
        cookie = response.headers["set-cookie"].lower()
        for part in ("__host-homestock=", "httponly", "secure", "samesite=strict", "path=/"):
            self.assertIn(part, cookie)
        self.assertNotIn("domain", cookie)
        for path in ("/", "/app.js", "/api/me", "/non-esiste"):
            response = self.browser().get(path)
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")

    def test_only_the_static_folder_is_served(self):
        for path in ("/web.py", "/../web.py", "/%2e%2e/web.py", "/..%2fconfig.py", "/homestock.db"):
            response = self.browser().get(path)
            self.assertEqual(response.status_code, 404, path)

    def test_no_secret_is_readable_in_the_database(self):
        link = accounts.create_link(8)
        session = self.register().cookies[web.COOKIE]
        content = Path(database.DB_NAME).read_bytes()
        for secret in (link, session, PASSWORD):
            self.assertNotIn(secret.encode(), content)

    # Inventario

    def do(self, browser, path, status=200, **data):
        response = browser.post("/api/" + path, json=data)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def pantry(self, user_id=7):
        """Utente con Frigo (Latte 2/1, Uova 0/6) e Bagno vuoto"""
        browser = self.register(user_id)
        ids = {}
        for name in ("Frigo", "Bagno"):
            state = self.do(browser, "category/add", name=name)
            ids[name] = str(next(c["id"] for c in state["categories"] if c["name"] == name))
        for name, quantity, minimum in (("Latte", "2", "1"), ("Uova", "0", "6")):
            state = self.do(browser, "product/add", name=name, category=ids["Frigo"], quantity=quantity, minimum=minimum)
            ids[name] = str(next(p["id"] for p in state["products"] if p["name"] == name))
        return browser, ids

    def product(self, state, name):
        return next(p for p in state["products"] if p["name"] == name)

    def test_inventory_is_shared_with_the_bot(self):
        browser, ids = self.pantry()
        self.assertEqual([(p["nome"], p["quantita"], p["soglia_minima"], p["nome_categoria"])
                          for p in database.get_products(7)], [("Latte", 2, 1, "Frigo"), ("Uova", 0, 6, "Frigo")])
        database.update_product_quantity(7, ids["Latte"], 9)
        state = browser.get("/api/inventory").json()
        self.assertEqual(state["id"], 7)
        self.assertEqual([c["name"] for c in state["categories"]], ["Bagno", "Frigo"])
        self.assertEqual(self.product(state, "Latte"),
                         {"id": int(ids["Latte"]), "name": "Latte", "category": int(ids["Frigo"]),
                          "quantity": 9, "minimum": 1})

    def test_change_a_product(self):
        browser, ids = self.pantry()
        milk = ids["Latte"]
        self.assertEqual(self.product(self.do(browser, "product/set", id=milk, field="quantity", value="12"), "Latte")["quantity"], 12)
        self.assertEqual(self.product(self.do(browser, "product/set", id=milk, field="minimum", value="3"), "Latte")["minimum"], 3)
        self.assertEqual(self.product(self.do(browser, "product/step", id=milk, field="quantity", step="-1"), "Latte")["quantity"], 11)
        self.do(browser, "product/set", id=milk, field="quantity", value="0")
        self.assertEqual(self.product(self.do(browser, "product/step", id=milk, field="quantity", step="-1"), "Latte")["quantity"], 0)
        self.do(browser, "product/set", id=milk, field="quantity", value="9999")
        self.assertEqual(self.product(self.do(browser, "product/step", id=milk, field="quantity", step="1"), "Latte")["quantity"], 9999)
        self.do(browser, "product/rename", id=milk, name="  Latte   intero ")
        state = self.do(browser, "product/move", id=milk, category=ids["Bagno"])
        self.assertEqual(self.product(state, "Latte intero")["category"], int(ids["Bagno"]))
        self.assertEqual([p["name"] for p in self.do(browser, "product/delete", id=milk)["products"]], ["Uova"])

    def test_taps_sent_together_are_all_counted(self):
        browser, ids = self.pantry()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _: database.step_product(7, ids["Latte"], "quantita", 1), range(20)))
        self.assertEqual(database.get_product_by_id(7, ids["Latte"])["quantita"], 22)

    def test_categories(self):
        browser, ids = self.pantry()
        self.assertIn("già", self.do(browser, "category/add", 409, name="FRIGO")["error"])
        self.assertIn("già", self.do(browser, "category/rename", 409, id=ids["Bagno"], name="frigo")["error"])
        state = self.do(browser, "category/rename", id=ids["Bagno"], name="Cantina")
        self.assertEqual([c["name"] for c in state["categories"]], ["Cantina", "Frigo"])
        state = self.do(browser, "category/delete", id=ids["Frigo"])
        self.assertEqual([p["category"] for p in state["products"]], [None, None])
        self.assertIn("non trovata", self.do(browser, "category/rename", 409, id=ids["Frigo"], name="Altro")["error"])

    def test_wrong_values_are_explained_and_change_nothing(self):
        browser, ids = self.pantry()
        before = database.get_products(7) + database.get_categories(7)
        for path, data, reason in (
            ("product/add", {"name": "LATTE", "category": ids["Frigo"], "quantity": "1", "minimum": "1"}, "già"),
            ("product/add", {"name": " ", "category": ids["Frigo"], "quantity": "1", "minimum": "1"}, "nome"),
            ("product/add", {"name": "b" * 51, "category": ids["Frigo"], "quantity": "1", "minimum": "1"}, "50"),
            ("product/add", {"name": "Pa\x00ne", "category": ids["Frigo"], "quantity": "1", "minimum": "1"}, "nome"),
            ("product/add", {"name": "Pane", "category": ids["Frigo"], "quantity": "1,5", "minimum": "1"}, "intero"),
            ("product/add", {"name": "Pane", "category": "999", "quantity": "1", "minimum": "1"}, "non trovat"),
            ("product/add", {"name": "Pane", "category": "9" * 30, "quantity": "1", "minimum": "1"}, "non trovat"),
            ("product/rename", {"id": ids["Uova"], "name": "latte"}, "già"),
            ("product/rename", {"id": "999", "name": "Pane"}, "non trovat"),
            ("product/set", {"id": ids["Latte"], "field": "quantity", "value": "10000"}, "9999"),
            ("product/set", {"id": ids["Latte"], "field": "quantity", "value": "-1"}, "intero"),
            ("product/set", {"id": "999", "field": "quantity", "value": "1"}, "non trovat"),
            ("product/step", {"id": "x", "field": "quantity", "step": "1"}, "non trovat"),
            ("product/move", {"id": ids["Latte"], "category": "999"}, "non trovat"),
            ("category/add", {"name": ""}, "nome"),
        ):
            with self.subTest(path=path, data=data):
                self.assertIn(reason, self.do(browser, path, 409, **data)["error"])
        for path, data in (("product/set", {"id": ids["Latte"], "field": "owner_id", "value": "1"}),
                           ("product/step", {"id": ids["Latte"], "field": "quantity", "step": "50"}),
                           ("product/delete", {}), ("send", {"list": "altro"})):
            with self.subTest(path=path, data=data):
                self.do(browser, path, 400, **data)
        self.assertEqual(database.get_products(7) + database.get_categories(7), before)

    def test_limits(self):
        browser, ids = self.pantry()
        with mock.patch.object(constants, "MAX_PRODUCTS", 2), mock.patch.object(constants, "MAX_CATEGORIES", 2):
            self.assertIn("massimo di 2 prodotti", self.do(browser, "product/add", 409, name="Pane", category=ids["Bagno"],
                                                           quantity="1", minimum="1")["error"])
            self.assertIn("massimo di 2 categorie", self.do(browser, "category/add", 409, name="Cantina")["error"])

    def test_every_user_reaches_only_their_inventory(self):
        browser, ids = self.pantry()
        other = self.register(8)
        self.do(other, "category/add", name="Mia")
        mine = str(database.get_categories(8)[0]["id"])
        before = database.get_products(7) + database.get_categories(7)
        self.assertEqual(other.get("/api/inventory").json()["products"], [])
        requests = (
            ("category/rename", {"id": ids["Frigo"], "name": "Rubata"}), ("category/delete", {"id": ids["Frigo"]}),
            ("product/add", {"name": "X", "category": ids["Frigo"], "quantity": "1", "minimum": "1"}),
            ("product/rename", {"id": ids["Latte"], "name": "Rubato"}), ("product/delete", {"id": ids["Latte"]}),
            ("product/set", {"id": ids["Latte"], "field": "quantity", "value": "77"}),
            ("product/step", {"id": ids["Latte"], "field": "quantity", "step": "1"}),
            ("product/move", {"id": ids["Latte"], "category": mine}), ("send", {"list": "inventory"}))
        for path, data in requests:
            with self.subTest(path=path):
                self.assertNotIn("Latte", other.post("/api/" + path, json=data).text)
                self.assertEqual(self.browser().post("/api/" + path, json=data).status_code, 401)
        self.assertEqual(self.browser().get("/api/inventory").status_code, 401)
        self.assertEqual(database.get_products(7) + database.get_categories(7), before)
        self.assertEqual(database.get_products(8), [])

    def test_lists_for_whatsapp(self):
        browser, ids = self.pantry()
        send = browser.get("/api/inventory").json()["send"]
        text = parse_qs(urlsplit(send["shopping"]["whatsapp"]).query)["text"][0]
        self.assertEqual(text, send["shopping"]["text"])
        self.assertIn("🔴 *Uova*: 0 (Min: 6)", text)
        self.assertNotIn("Latte", text)
        self.assertIn("🟢 *Latte*: 2 (Min: 1)", send["inventory"]["text"])
        with mock.patch.object(constants, "WHATSAPP_URL_LENGTH", 50):
            self.assertIsNone(browser.get("/api/inventory").json()["send"]["shopping"]["whatsapp"])

    def test_send_leaves_a_request_for_the_bot(self):
        browser, ids = self.pantry()
        self.do(browser, "send", list="shopping")
        self.assertIn("Aspetta", self.do(browser, "send", 409, list="inventory")["error"])
        self.assertEqual(accounts.take_requests(), [(7, "shopping")])
        self.assertEqual(accounts.take_requests(), [])
        self.assertIn("Aspetta", self.do(browser, "send", 409, list="inventory")["error"])
        self.now += accounts.SEND_SECONDS
        self.do(browser, "send", list="inventory")
        self.now += accounts.REQUEST_SECONDS  # il bot era spento: una lista vecchia non serve più
        self.assertEqual(accounts.take_requests(), [])

    # Gruppi

    def bot(self, members, chat_id=-100):
        """Gruppo aperto sul web e bot che verifica chi ne fa parte. members si può cambiare durante la prova"""
        accounts.save_group(chat_id, "Coinquilini")
        stop = threading.Event()

        def answer():
            while not stop.wait(0.02):
                for chat, user in accounts.take_checks():
                    accounts.set_member(chat, user, user in members)
        thread = threading.Thread(target=answer)
        thread.start()
        self.addCleanup(lambda: (stop.set(), thread.join()))

    def test_members_share_the_group_inventory(self):
        self.bot([7, 8])
        anna, luca = self.pantry(7)[0], self.register(8)
        state = anna.post("/api/category/add?group=-100", json={"name": "Dispensa comune"}).json()
        self.assertEqual((state["id"], state["group"], state["groups"]), (7, -100, [{"id": -100, "title": "Coinquilini"}]))
        category = str(state["categories"][0]["id"])
        luca.post("/api/product/add?group=-100", json={"name": "Pasta", "category": category, "quantity": "0", "minimum": "2"})
        self.assertEqual([p["name"] for p in anna.get("/api/inventory?group=-100").json()["products"]], ["Pasta"])
        self.assertEqual([p["nome"] for p in database.get_products(-100)], ["Pasta"])

        # Gli inventari personali restano separati
        mine = anna.get("/api/inventory").json()
        self.assertEqual((mine["group"], [p["name"] for p in mine["products"]]), (None, ["Latte", "Uova"]))
        self.assertEqual(luca.get("/api/inventory").json()["products"], [])

        self.assertEqual(luca.post("/api/send?group=-100", json={"list": "shopping"}).status_code, 200)
        self.assertEqual(accounts.take_requests(), [(-100, "shopping")])

    def test_only_members_enter(self):
        self.bot([7])
        owner, stranger = self.pantry(7)[0], self.register(9)
        owner.post("/api/category/add?group=-100", json={"name": "Segreta"})
        before = database.get_categories(-100)
        # Un gruppo vero, uno mai aperto, l'inventario personale di un altro e valori senza senso: stessa risposta
        answers = {stranger.get(f"/api/inventory?group={group}").text for group in ("-100", "-200", "7", "abc", "-1e2", "-" + "9" * 30)}
        self.assertEqual(len(answers), 1)
        self.assertNotIn("Coinquilini", answers.pop())
        paths = [route.path for route in web.app.app.routes if getattr(route, "methods", None) == {"POST"}]
        fields = {"id": str(before[0]["id"]), "name": "X", "category": str(before[0]["id"]), "quantity": "1", "minimum": "1",
                  "field": "quantity", "value": "1", "step": "1", "list": "inventory"}
        shared = [path for path in paths if path not in ("/api/login", "/api/password", "/api/logout")]
        self.assertEqual(len(shared), 11)
        for path in shared:
            with self.subTest(path=path):
                self.assertEqual(stranger.post(path + "?group=-100", json=fields).status_code, 403)
                self.assertEqual(self.browser().post(path + "?group=-100", json=fields).status_code, 401)
        self.assertEqual(database.get_categories(-100), before)
        self.assertEqual(stranger.get("/api/inventory").json()["groups"], [])

    def test_device_left_in_the_kitchen_opens_only_one_group(self):
        members = [7]
        self.bot(members)
        self.bot(members, -200)
        tablet, phone = self.register(), self.browser()
        self.assertEqual(phone.post("/api/login", json={"id": "7", "password": PASSWORD}).status_code, 200)
        self.do(tablet, "category/add", name="Segreta")
        self.assertEqual(tablet.get("/api/inventory?group=-200").status_code, 200)
        self.assertEqual(tablet.post("/api/only", json={}).status_code, 400)  # serve un gruppo aperto
        self.assertFalse(tablet.get("/api/inventory?group=-100").json()["locked"])
        state = tablet.post("/api/only?group=-100", json={}).json()
        self.assertEqual((state["group"], state["locked"], [g["id"] for g in state["groups"]]), (-100, True, [-100]))

        # Qualunque inventario si chieda arriva quello del gruppo, e altrove non si scrive
        for query in ("", "?group=-200", "?group=7", "?group=-0100", "?group=", "?group=-100"):
            with self.subTest(query=query):
                response = tablet.get("/api/inventory" + query)
                self.assertEqual((response.json()["group"], response.json()["groups"]), (-100, state["groups"]))
                self.assertNotIn("Segreta", response.text)
                if query != "?group=-100":
                    self.assertEqual(tablet.post("/api/category/add" + query, json={"name": "Altrove"}).status_code, 403)
                    self.assertEqual(tablet.post("/api/send" + query, json={"list": "inventory"}).status_code, 403)
                    self.assertEqual(tablet.post("/api/only" + query, json={}).status_code, 403)
        self.assertEqual(tablet.post("/api/category/add?group=-100", json={"name": "Comune"}).status_code, 200)
        self.assertEqual([c["name"] for c in phone.get("/api/inventory").json()["categories"]], ["Segreta"])

        # Vale anche se il gruppo cambia numero, si chiude o la sessione si rinnova
        accounts.move_group(-100, -300)
        members.append(7)
        self.assertEqual(tablet.get("/api/inventory").json()["group"], -300)
        self.now += 2 * 24 * 60 * 60
        self.assertEqual(tablet.get("/api/inventory").json()["group"], -300)
        accounts.delete_group(-300)
        self.assertEqual(tablet.get("/api/inventory").status_code, 403)

        # Per riavere tutto si esce e si rientra
        tablet.post("/api/logout", json={})
        self.assertEqual(tablet.get("/api/inventory").status_code, 401)
        tablet.post("/api/login", json={"id": "7", "password": PASSWORD})
        self.assertIn("Segreta", tablet.get("/api/inventory").text)

    def test_sessions_table_from_the_previous_version(self):
        browser = self.register()
        conn = database.get_connection()
        conn.execute("ALTER TABLE web_sessions DROP COLUMN only_group")
        conn.commit()
        conn.close()
        accounts.init_db()
        self.assertFalse(browser.get("/api/inventory").json()["locked"])

    def test_who_leaves_the_group_is_out(self):
        members = [7, 8]
        self.bot(members)
        anna, luca = self.register(7), self.register(8)
        for browser in (anna, luca):
            self.assertEqual(browser.get("/api/inventory?group=-100").status_code, 200)
        members.clear()
        accounts.set_member(-100, 7, False)  # Telegram ha avvisato il bot: fuori subito
        self.assertEqual(anna.get("/api/inventory?group=-100").status_code, 403)
        self.assertEqual(anna.get("/api/inventory").json()["groups"], [])
        self.now += accounts.MEMBER_SECONDS  # avviso perso: fuori alla verifica successiva
        self.assertEqual(luca.get("/api/inventory?group=-100").status_code, 403)
        members.append(7)
        self.now += accounts.REFUSED_SECONDS
        self.assertEqual(anna.get("/api/inventory?group=-100").status_code, 200)

    def test_lost_departure_is_discovered_from_the_personal_inventory(self):
        members = [7]
        self.bot(members)
        browser = self.register()
        browser.get("/api/inventory?group=-100")
        members.clear()  # uscito, ma il bot non lo ha saputo
        self.now += 10 * accounts.MEMBER_SECONDS
        for _ in range(100):  # il bot risponde in sottofondo: su un server carico ci mette di più
            groups = browser.get("/api/inventory").json()["groups"]
            if not groups:
                break
            time.sleep(0.05)
        self.assertEqual(groups, [])

    def test_old_answer_does_not_undo_a_departure(self):
        accounts.save_group(-100, "Coinquilini")
        accounts.check_member(-100, 7)
        seen = self.now
        self.now += 2
        accounts.set_member(-100, 7, False)
        accounts.set_member(-100, 7, True, seen)  # risposta partita prima dell'uscita, arrivata dopo
        self.assertFalse(accounts.check_member(-100, 7))
        self.now += 1
        accounts.set_member(-100, 7, True, self.now)  # rientrato davvero
        self.assertTrue(accounts.check_member(-100, 7))
        accounts.set_member(-100, 7, False, seen)  # nel dubbio si resta fuori
        self.assertFalse(accounts.check_member(-100, 7))

    def test_nobody_enters_while_the_bot_is_off(self):
        accounts.save_group(-100, "Coinquilini")
        browser = self.register()
        with mock.patch.object(web, "MEMBER_WAIT", 0.3):
            self.assertEqual(browser.get("/api/inventory?group=-100").status_code, 503)
        self.now += 120  # una richiesta vecchia non blocca quelle nuove
        self.assertEqual(accounts.take_checks(), [])
        self.assertIsNone(accounts.check_member(-100, 7))
        self.assertEqual(accounts.take_checks(), [(-100, 7)])

    def test_active_members_are_checked_again_in_the_background(self):
        accounts.save_group(-100, "Coinquilini")
        accounts.check_member(-100, 7)
        accounts.take_checks()
        accounts.set_member(-100, 7, True)
        self.assertEqual((accounts.check_member(-100, 7), accounts.take_checks()), (True, []))
        self.now += accounts.MEMBER_SECONDS // 2
        self.assertEqual((accounts.check_member(-100, 7), accounts.take_checks()), (True, [(-100, 7)]))

    def test_closed_group(self):
        self.bot([7])
        browser = self.register()
        browser.get("/api/inventory?group=-100")
        self.assertNotIn(b"Coinquilini", Path(database.DB_NAME).read_bytes())
        accounts.delete_group(-100)
        self.assertEqual(browser.get("/api/inventory?group=-100").status_code, 403)
        self.assertEqual(browser.get("/api/inventory").json()["groups"], [])

    def test_requests_table_from_the_previous_version(self):
        conn = database.get_connection()
        conn.executescript("""DROP TABLE web_requests; CREATE TABLE web_requests (user_id INTEGER PRIMARY KEY,
            list TEXT NOT NULL, created INTEGER NOT NULL, sent INTEGER NOT NULL DEFAULT 0)""")
        conn.close()
        with ThreadPoolExecutor(2) as pool:  # bot e web app partono insieme
            list(pool.map(lambda _: accounts.init_db(), range(2)))
        self.assertTrue(accounts.request_list(7, -100, "shopping"))
        self.assertEqual(accounts.take_requests(), [(-100, "shopping")])

    def test_access_is_renewed_while_in_use(self):
        browser = self.register()
        self.assertNotIn("set-cookie", browser.get("/api/inventory").headers)  # appena fatto: niente da rinnovare
        for _ in range(3):
            self.now += accounts.SESSION_SECONDS - 60
            renewed = browser.get("/api/inventory")
            self.assertEqual(renewed.status_code, 200)
            cookie = renewed.headers["set-cookie"]
            for part in ("Secure", "HttpOnly", "SameSite=strict", f"Max-Age={accounts.SESSION_SECONDS}"):
                self.assertIn(part, cookie)
        self.now += accounts.SESSION_SECONDS  # mai usato per tutto il periodo
        self.assertEqual(browser.get("/api/inventory").status_code, 401)

    # Applicazione sul telefono

    def test_can_be_installed(self):
        browser = self.browser()
        self.assertIn('href="/homestock/manifest.json"', browser.get("/").text)
        manifest = browser.get("/manifest.json").json()
        self.assertEqual((manifest["start_url"], manifest["display"]), ("./", "standalone"))
        for icon in manifest["icons"]:
            image = browser.get("/" + icon["src"])
            self.assertEqual(image.headers["content-type"], "image/png")
            size = "x".join(str(int.from_bytes(image.content[i:i + 4], "big")) for i in (16, 20))
            self.assertEqual(size, icon["sizes"])
        policy = browser.get("/").headers["content-security-policy"]
        self.assertIn("manifest-src 'self'", policy)
        self.assertIn("img-src 'self'", policy)

    def test_old_browsers_understand_the_page(self):
        """Il tablet in cucina non conosce :has(): il menu finiva in fondo alla pagina."""
        self.assertNotIn(":has(", self.browser().get("/style.css").text.split("*/", 1)[1])

    def test_every_password_starts_hidden_and_has_an_eye(self):
        page = self.browser().get("/").text
        fields = page.split('<div class="password">')[1:]
        self.assertEqual(len(fields), 3)
        self.assertEqual(page.count('type="password"'), 3)
        for field in fields:
            field = field.split("</div>")[0]
            self.assertIn('type="password"', field)
            self.assertIn('<button type="button" class="quiet eye"', field)  # senza type il tocco invierebbe il modulo

    def test_page_works_without_the_final_slash(self):
        page = self.browser().get("/").text
        self.assertIn('src="/homestock/app.js"', page)
        self.assertIn('href="/homestock/style.css"', page)

    def test_web_app_runs_without_the_telegram_token(self):
        env = {k: v for k, v in os.environ.items() if k != "TELEGRAM_TOKEN"}
        run = subprocess.run([sys.executable, "-c", "import web, config; print(config.TOKEN)"], cwd=Path(__file__).parent,
                             env=env, capture_output=True, text=True)
        self.assertEqual(run.stdout.strip(), "None", run.stderr)


if __name__ == "__main__":
    unittest.main()
