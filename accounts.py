"""Accesso alla web app: link usa e getta, password e sessioni.

L'account è l'ID Telegram. Di password, link e sessioni si salva solo l'impronta.
"""
import hashlib
import hmac
import os
import secrets
import threading
import time

import database

LINK_SECONDS = 10 * 60
SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
SEND_SECONDS = 10  # attesa tra due liste inviate su Telegram
REQUEST_SECONDS = 5 * 60
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 200
OBVIOUS = ("password", "homestock", "telegram", "qwerty", "12345")

# Ogni impronta usa 16 MB e parecchia CPU: poche alla volta, il resto attende
_hashing = threading.BoundedSemaphore(2)


def init_db():
    conn = database.get_connection()
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS web_accounts (
        user_id INTEGER PRIMARY KEY,
        password BLOB NOT NULL,
        failures INTEGER NOT NULL DEFAULT 0,
        locked_until INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS web_links (
        user_id INTEGER PRIMARY KEY,
        token BLOB NOT NULL,
        expires INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS web_sessions (
        token BLOB PRIMARY KEY,
        user_id INTEGER NOT NULL,
        expires INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS web_requests (
        user_id INTEGER PRIMARY KEY,
        list TEXT NOT NULL,
        created INTEGER NOT NULL,
        sent INTEGER NOT NULL DEFAULT 0
    );
    ''')
    conn.close()


def _transaction():
    """Connessione già in scrittura: due richieste insieme non leggono lo stesso stato"""
    conn = database.get_connection()
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    return conn


def _token_hash(token):
    return hashlib.sha256(token.encode()).digest()


def _password_hash(password, salt=None):
    salt = salt or os.urandom(16)
    with _hashing:
        return salt + hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)


# Confronto a vuoto per gli ID sconosciuti: stessa durata, così non si scopre chi è iscritto
_NOBODY = os.urandom(16 + 64)


def password_problem(password):
    """Perché la password non va bene, oppure None"""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"La password deve avere almeno {MIN_PASSWORD_LENGTH} caratteri."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"La password può avere al massimo {MAX_PASSWORD_LENGTH} caratteri."
    missing = [name for name, found in (
        ("una maiuscola", any(c.isupper() for c in password)),
        ("una minuscola", any(c.islower() for c in password)),
        ("un numero", any(c.isdigit() for c in password)),
        ("un segno, come ! ? - _", any(not c.isalnum() for c in password)),
    ) if not found]
    if missing:
        return f"Nella password manca: {', '.join(missing)}."
    if any(word in password.lower() for word in OBVIOUS):
        return "Password troppo facile da indovinare: evita parole come \"password\" o \"homestock\"."
    return None


def create_link(user_id):
    """Segreto per scegliere la password. Annulla quello precedente"""
    token = secrets.token_urlsafe(32)
    conn = _transaction()
    conn.execute("INSERT OR REPLACE INTO web_links (user_id, token, expires) VALUES (?, ?, ?)",
                 (user_id, _token_hash(token), int(time.time()) + LINK_SECONDS))
    conn.execute("COMMIT")
    conn.close()
    return token


def set_password(token, password):
    """Consuma il link e salva la password. Restituisce l'ID, o None se il link non vale più"""
    now, link = int(time.time()), _token_hash(token)
    conn = database.get_connection()
    valid = conn.execute("SELECT 1 FROM web_links WHERE token = ? AND expires > ?", (link, now)).fetchone()
    conn.close()
    if not valid:
        return None

    password = _password_hash(password)
    conn = _transaction()
    # Il link può essere stato usato nel frattempo: vale solo per chi riesce a cancellarlo
    row = conn.execute("DELETE FROM web_links WHERE token = ? AND expires > ? RETURNING user_id", (link, now)).fetchone()
    if row:
        conn.execute("INSERT OR REPLACE INTO web_accounts (user_id, password) VALUES (?, ?)", (row["user_id"], password))
        conn.execute("DELETE FROM web_sessions WHERE user_id = ?", (row["user_id"],))
    conn.execute("COMMIT")
    conn.close()
    return row["user_id"] if row else None


def check_password(user_id, password):
    """Vero se la password è giusta e l'account non è bloccato"""
    now = int(time.time())
    conn = _transaction()
    account = conn.execute("SELECT * FROM web_accounts WHERE user_id = ?", (user_id,)).fetchone()
    allowed = account is not None and account["locked_until"] <= now
    if allowed:
        # Il tentativo si conta prima del confronto: tante richieste insieme non superano il limite
        failures = account["failures"] + 1
        locked_until = now + LOCK_SECONDS if failures >= MAX_FAILURES else 0
        conn.execute("UPDATE web_accounts SET failures = ?, locked_until = ? WHERE user_id = ?",
                     (0 if locked_until else failures, locked_until, user_id))
    conn.execute("COMMIT")
    conn.close()

    saved = account["password"] if account else _NOBODY
    correct = hmac.compare_digest(_password_hash(password, saved[:16]), saved)
    if not (allowed and correct):
        return False

    conn = _transaction()
    # Se intanto la password è cambiata, quella vecchia non vale più
    changed = conn.execute("UPDATE web_accounts SET failures = 0, locked_until = 0 WHERE user_id = ? AND password = ?",
                           (user_id, saved)).rowcount
    conn.execute("COMMIT")
    conn.close()
    return changed == 1


def create_session(user_id):
    now, token = int(time.time()), secrets.token_urlsafe(32)
    conn = _transaction()
    conn.execute("DELETE FROM web_sessions WHERE expires <= ?", (now,))
    conn.execute("INSERT INTO web_sessions (token, user_id, expires) VALUES (?, ?, ?)",
                 (_token_hash(token), user_id, now + SESSION_SECONDS))
    conn.execute("COMMIT")
    conn.close()
    return token


def session_user(token):
    """ID di chi ha la sessione, o None"""
    conn = database.get_connection()
    row = conn.execute("SELECT user_id FROM web_sessions WHERE token = ? AND expires > ?",
                       (_token_hash(token), int(time.time()))).fetchone()
    conn.close()
    return row["user_id"] if row else None


def delete_session(token):
    conn = _transaction()
    conn.execute("DELETE FROM web_sessions WHERE token = ?", (_token_hash(token),))
    conn.execute("COMMIT")
    conn.close()


def has_account(user_id):
    conn = database.get_connection()
    row = conn.execute("SELECT 1 FROM web_accounts WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row is not None


def delete_account(user_id):
    conn = _transaction()
    for table in ("web_accounts", "web_links", "web_sessions", "web_requests"):
        conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
    conn.execute("COMMIT")
    conn.close()


# La web app non ha il token di Telegram: lascia qui la richiesta e il bot invia la lista

def request_list(user_id, name):
    """Chiede al bot di inviare una lista. Restituisce False se l'ultima richiesta è troppo recente"""
    now = int(time.time())
    conn = database.get_connection()
    curs = conn.execute('''
        INSERT INTO web_requests (user_id, list, created) VALUES (?, ?, ?)
        ON CONFLICT (user_id) DO UPDATE SET list = excluded.list, created = excluded.created, sent = 0
        WHERE created <= ?
    ''', (user_id, name, now, now - SEND_SECONDS))
    conn.commit()
    conn.close()
    return curs.rowcount > 0


def take_requests():
    """Le richieste da servire, una volta sola. Quelle rimaste troppo a lungo in attesa si saltano"""
    conn = database.get_connection()
    rows = conn.execute("UPDATE web_requests SET sent = 1 WHERE sent = 0 RETURNING user_id, list, created").fetchall()
    conn.commit()
    conn.close()
    return [(row["user_id"], row["list"]) for row in rows if row["created"] > time.time() - REQUEST_SECONDS]
