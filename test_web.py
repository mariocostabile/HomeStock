"""Prova la web app con un database temporaneo: python -m unittest"""
import os
import subprocess
import sys
import tempfile
import threading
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
        self.assertEqual(len(shared), 10)
        for path in shared:
            with self.subTest(path=path):
                self.assertEqual(stranger.post(path + "?group=-100", json=fields).status_code, 403)
                self.assertEqual(self.browser().post(path + "?group=-100", json=fields).status_code, 401)
        self.assertEqual(database.get_categories(-100), before)
        self.assertEqual(stranger.get("/api/inventory").json()["groups"], [])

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
