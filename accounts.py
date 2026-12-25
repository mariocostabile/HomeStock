"""Accesso alla web app: link usa e getta, password e sessioni.

L'account è l'ID Telegram. Di password, link e sessioni si salva solo l'impronta.
"""
import hashlib
import hmac
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor

import crypto
import database

LINK_SECONDS = 10 * 60
SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
SEND_SECONDS = 10  # attesa tra due liste inviate su Telegram
REQUEST_SECONDS = 5 * 60
MEMBER_SECONDS = 5 * 60  # quanto vale la verifica che un utente è in un gruppo
REFUSED_SECONDS = 30
CHECK_SECONDS = 30  # oltre, il bot non ha risposto e la verifica si chiede di nuovo
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 200
OBVIOUS = ("password", "homestock", "telegram", "qwerty", "12345")

# Ogni impronta usa 16 MB e parecchia CPU: due alla volta, il resto attende.
# Sempre gli stessi thread, perché ognuno trattiene la memoria che ha usato
_hashing = ThreadPoolExecutor(2)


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
        expires INTEGER NOT NULL,
        only_group INTEGER
    );
    CREATE TABLE IF NOT EXISTS web_requests (
        user_id INTEGER PRIMARY KEY,
        list TEXT NOT NULL,
        created INTEGER NOT NULL,
        sent INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS web_groups (
        chat_id INTEGER PRIMARY KEY,
        title BLOB NOT NULL
    );
    CREATE TABLE IF NOT EXISTS web_members (
        chat_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        member INTEGER NOT NULL DEFAULT 0,
        checked INTEGER NOT NULL DEFAULT 0,
        asked INTEGER NOT NULL,
        PRIMARY KEY (chat_id, user_id)
    );
    ''')
    conn.close()
    # Colonne aggiunte dopo. In una transazione, perché bot e web app possono partire insieme
    conn = _transaction()
    for table, name in (("web_requests", "chat_id"), ("web_sessions", "only_group")):
        if name not in [column["name"] for column in conn.execute(f"PRAGMA table_info({table})")]:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} INTEGER")
    conn.execute("COMMIT")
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
    return salt + _hashing.submit(hashlib.scrypt, password.encode(), salt=salt, n=2 ** 14, r=8, p=1).result()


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


def _add_session(conn, user_id, session):
    """Nella transazione che conferma l'account: un cambio di password o una cancellazione non può finire in mezzo"""
    now = int(time.time())
    conn.execute("DELETE FROM web_sessions WHERE expires <= ?", (now,))
    conn.execute("INSERT INTO web_sessions (token, user_id, expires) VALUES (?, ?, ?)",
                 (_token_hash(session), user_id, now + SESSION_SECONDS))


def set_password(token, password, session=None):
    """Consuma il link, salva la password e apre la sessione. Restituisce l'ID, o None se il link non vale più"""
    # La pagina manda ID.segreto: l'ID che ha mostrato deve essere quello di chi ha chiesto il link
    shown, dot, token = token.rpartition(".")
    now, link = int(time.time()), _token_hash(token)
    conn = database.get_connection()
    valid = conn.execute("SELECT user_id FROM web_links WHERE token = ? AND expires > ?", (link, now)).fetchone()
    conn.close()
    if not valid or (dot and shown != str(valid["user_id"])):
        return None

    password = _password_hash(password)
    conn = _transaction()
    # Il link può essere stato usato nel frattempo: vale solo per chi riesce a cancellarlo
    row = conn.execute("DELETE FROM web_links WHERE token = ? AND expires > ? RETURNING user_id", (link, now)).fetchone()
    if row:
        conn.execute("INSERT OR REPLACE INTO web_accounts (user_id, password) VALUES (?, ?)", (row["user_id"], password))
        conn.execute("DELETE FROM web_sessions WHERE user_id = ?", (row["user_id"],))
        if session:
            _add_session(conn, row["user_id"], session)
    conn.execute("COMMIT")
    conn.close()
    return row["user_id"] if row else None


def check_password(user_id, password, session=None):
    """Vero se la password è giusta e l'account non è bloccato. Apre anche la sessione"""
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
    else:
        # Una scrittura anche qui, altrimenti la durata rivela chi è iscritto
        conn.execute("INSERT INTO web_accounts (user_id, password) VALUES (-1, ?)", (_NOBODY,))
        conn.execute("DELETE FROM web_accounts WHERE user_id = -1")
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
    if changed and session:
        _add_session(conn, user_id, session)
    conn.execute("COMMIT")
    conn.close()
    return changed == 1


def open_session(token):
    """(ID di chi ha la sessione, unico gruppo che può aprire o None). None se la sessione non c'è"""
    conn = database.get_connection()
    row = conn.execute("SELECT user_id, only_group FROM web_sessions WHERE token = ? AND expires > ?",
                       (_token_hash(token), int(time.time()))).fetchone()
    conn.close()
    return tuple(row) if row else None


def session_user(token):
    """ID di chi ha la sessione, o None"""
    session = open_session(token)
    return session[0] if session else None


def only_group(token, chat_id):
    """Da ora la sessione apre solo questo gruppo. Per tornare indietro serve un nuovo accesso"""
    conn = _transaction()
    conn.execute("UPDATE web_sessions SET only_group = ? WHERE token = ?", (chat_id, _token_hash(token)))
    conn.execute("COMMIT")
    conn.close()


def delete_session(token):
    conn = _transaction()
    conn.execute("DELETE FROM web_sessions WHERE token = ?", (_token_hash(token),))
    conn.execute("COMMIT")
    conn.close()


def renew_session(token):
    """Chi usa la web app non deve rientrare ogni mese. True se la scadenza è stata spostata, al massimo ogni giorno"""
    now = int(time.time())
    conn = database.get_connection()
    curs = conn.execute("UPDATE web_sessions SET expires = ? WHERE token = ? AND expires > ? AND expires < ?",
                        (now + SESSION_SECONDS, _token_hash(token), now, now + SESSION_SECONDS - 24 * 60 * 60))
    conn.commit()
    conn.close()
    return curs.rowcount > 0


def has_account(user_id):
    conn = database.get_connection()
    row = conn.execute("SELECT 1 FROM web_accounts WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row is not None


def delete_account(user_id):
    conn = _transaction()
    for table in ("web_accounts", "web_links", "web_sessions", "web_requests", "web_members"):
        conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
    conn.execute("COMMIT")
    conn.close()


# La web app non ha il token di Telegram: lascia qui la richiesta e il bot invia la lista

def request_list(user_id, chat_id, name):
    """Chiede al bot di inviare una lista in una chat. Restituisce False se l'ultima richiesta è troppo recente"""
    now = int(time.time())
    conn = database.get_connection()
    curs = conn.execute('''
        INSERT INTO web_requests (user_id, chat_id, list, created) VALUES (?, ?, ?, ?)
        ON CONFLICT (user_id) DO UPDATE
        SET chat_id = excluded.chat_id, list = excluded.list, created = excluded.created, sent = 0
        WHERE created <= ?
    ''', (user_id, chat_id, name, now, now - SEND_SECONDS))
    conn.commit()
    conn.close()
    return curs.rowcount > 0


def take_requests():
    """Le richieste da servire, una volta sola. Quelle rimaste troppo a lungo in attesa si saltano"""
    conn = database.get_connection()
    rows = conn.execute("UPDATE web_requests SET sent = 1 WHERE sent = 0 "
                        "RETURNING COALESCE(chat_id, user_id) AS chat_id, list, created").fetchall()
    conn.commit()
    conn.close()
    return [(row["chat_id"], row["list"]) for row in rows if row["created"] > time.time() - REQUEST_SECONDS]


# --- GRUPPI ---
# Chi fa parte di un gruppo lo sa solo Telegram, e solo il bot può chiederlo. La web app segna la domanda in
# web_members (asked) e il bot scrive la risposta (member, checked). Senza una risposta recente non si entra.

def save_group(chat_id, title):
    conn = database.get_connection()
    conn.execute("INSERT INTO web_groups VALUES (?, ?) ON CONFLICT (chat_id) DO UPDATE SET title = excluded.title",
                 (chat_id, crypto.encrypt(chat_id, title)))
    conn.commit()
    conn.close()


def has_group(chat_id):
    conn = database.get_connection()
    row = conn.execute("SELECT 1 FROM web_groups WHERE chat_id = ?", (chat_id,)).fetchone()
    conn.close()
    return row is not None


def delete_group(chat_id):
    """Chiude l'accesso web a un gruppo. L'inventario resta"""
    conn = _transaction()
    for table in ("web_groups", "web_members"):
        conn.execute(f"DELETE FROM {table} WHERE chat_id = ?", (chat_id,))
    conn.execute("COMMIT")
    conn.close()


def move_group(old_id, new_id):
    conn = _transaction()
    row = conn.execute("SELECT title FROM web_groups WHERE chat_id = ?", (old_id,)).fetchone()
    if row:
        conn.execute("INSERT OR REPLACE INTO web_groups VALUES (?, ?)",
                     (new_id, crypto.encrypt(new_id, crypto.decrypt(old_id, row["title"]))))
        conn.execute("DELETE FROM web_groups WHERE chat_id = ?", (old_id,))
        conn.execute("UPDATE OR REPLACE web_members SET chat_id = ? WHERE chat_id = ?", (new_id, old_id))
        conn.execute("UPDATE web_sessions SET only_group = ? WHERE only_group = ?", (new_id, old_id))
    conn.execute("COMMIT")
    conn.close()


def user_groups(user_id):
    """I gruppi che l'utente ha aperto e di cui fa parte: (chat_id, titolo)"""
    conn = database.get_connection()
    rows = conn.execute("SELECT chat_id, title FROM web_members JOIN web_groups USING (chat_id) "
                        "WHERE user_id = ? AND member = 1", (user_id,)).fetchall()
    conn.close()
    for row in rows:
        check_member(row["chat_id"], user_id)  # se la risposta è vecchia il bot verifica di nuovo
    return sorted(((row["chat_id"], crypto.decrypt(row["chat_id"], row["title"])) for row in rows),
                  key=lambda group: group[1].casefold())


def check_member(chat_id, user_id):
    """True o False se si sa da poco, None se la risposta deve ancora arrivare dal bot"""
    if not has_group(chat_id):
        return False
    now = int(time.time())
    conn = database.get_connection()
    row = conn.execute("SELECT member, checked FROM web_members WHERE chat_id = ? AND user_id = ?",
                       (chat_id, user_id)).fetchone()
    lasts = MEMBER_SECONDS if row and row["member"] else REFUSED_SECONDS
    age = now - row["checked"] if row else lasts
    if age >= lasts / 2:  # si chiede in anticipo, così chi sta usando la pagina non aspetta
        conn.execute('''
            INSERT INTO web_members (chat_id, user_id, asked) VALUES (?, ?, ?)
            ON CONFLICT DO UPDATE SET asked = excluded.asked WHERE asked <= checked OR asked <= ?
        ''', (chat_id, user_id, now, now - CHECK_SECONDS))
        conn.commit()
    conn.close()
    return bool(row["member"]) if row and age < lasts else None


def take_checks():
    """Le verifiche che il bot deve ancora fare: (chat_id, user_id)"""
    conn = database.get_connection()
    rows = conn.execute("SELECT chat_id, user_id FROM web_members WHERE asked > checked AND asked > ?",
                        (time.time() - CHECK_SECONDS,)).fetchall()
    conn.close()
    return [tuple(row) for row in rows]


def set_member(chat_id, user_id, member, seen=None):
    """Risposta di Telegram, vera all'ora seen. Chi non ha mai aperto il gruppo sul web non viene salvato.

    Un sì non sostituisce una risposta più recente: chi è appena uscito rientrerebbe. Un no vale sempre."""
    now = int(time.time())
    seen = now if seen is None else seen
    conn = database.get_connection()
    conn.execute("UPDATE web_members SET member = ?, checked = ? WHERE chat_id = ? AND user_id = ? AND (NOT ? OR checked < ?)",
                 (member, seen if member else now, chat_id, user_id, member, seen))
    conn.commit()
    conn.close()
