"""Prova l'accesso alla web app con un database temporaneo: python -m unittest"""
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

os.environ["HOMESTOCK_KEY"] = "ab" * 64
os.environ["HOMESTOCK_WEB_URL"] = "https://bots.example.ts.net/homestock/"

from starlette.testclient import TestClient

import accounts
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
            for path in ("/api/logout", "/api/login", "/api/password"):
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

    def test_web_app_runs_without_the_telegram_token(self):
        env = {k: v for k, v in os.environ.items() if k != "TELEGRAM_TOKEN"}
        run = subprocess.run([sys.executable, "-c", "import web, config; print(config.TOKEN)"], cwd=Path(__file__).parent,
                             env=env, capture_output=True, text=True)
        self.assertEqual(run.stdout.strip(), "None", run.stderr)


if __name__ == "__main__":
    unittest.main()
