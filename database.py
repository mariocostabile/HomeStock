"""Accesso ai dati. owner_id è la chat (privata o gruppo) a cui appartiene l'inventario.

Gli ID di prodotti e categorie arrivano dai bottoni e un client modificato può falsificarli:
ogni query deve quindi filtrare anche per owner_id.

I nomi sono cifrati: si leggono con read_rows e si scrivono con crypto.encrypt.
"""
import sqlite3
import time

from cryptography.exceptions import InvalidTag

import constants
import crypto

DB_NAME = "homestock.db"

DUPLICATE_PRODUCT = "In questa categoria c'è già un prodotto con questo nome."

class Refused(Exception):
    """Modifica rifiutata. Il testo è il motivo da mostrare all'utente"""

def get_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    # Con WAL il disco si aspetta di rado. Se va via la corrente si perdono al più le ultime modifiche, non il file
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn

def read_rows(cursor):
    """Restituisce le righe come dizionari, con i nomi decifrati"""
    rows = []
    for row in cursor:
        row = dict(row)
        for column in ("nome", "nome_categoria"):
            if row.get(column) is not None:
                row[column] = crypto.decrypt(row["owner_id"], row[column])
        rows.append(row)
    return rows

def clean_name(name):
    """Senza spazi doppi o a capo"""
    return " ".join(name.split())

def find_name(rows, name):
    """La riga con lo stesso nome, senza badare a maiuscole e spazi. Non può farlo SQL, che vede solo nomi cifrati"""
    key = clean_name(name).casefold()
    return next((row for row in rows if clean_name(row["nome"]).casefold() == key), None)

def check_product_name(conn, owner_id, category_id, name, product_id=None):
    """Refused se un prodotto diverso da product_id ha già questo nome nella categoria"""
    if find_name(read_rows(conn.execute(
            "SELECT * FROM prodotti WHERE owner_id = ? AND categoria_id IS ? AND id IS NOT ?",
            (owner_id, category_id, product_id))), name):
        raise Refused(DUPLICATE_PRODUCT)

def check_limit(conn, table, owner_id, limit):
    """Refused se l'inventario è pieno"""
    if conn.execute(f"SELECT COUNT(*) FROM {table} WHERE owner_id = ?", (owner_id,)).fetchone()[0] >= limit:
        raise Refused(f"Questo inventario ha raggiunto il massimo di {limit} {table}.")

def by_category_and_name(product):
    """Prima i prodotti senza categoria. L'ordine non può farlo SQL, che vede solo nomi cifrati"""
    category = product["nome_categoria"]
    return category is not None, (category or "").casefold(), product["nome"].casefold()

def encrypt_old_names(conn):
    """Cifra i nomi rimasti in chiaro dalle versioni precedenti, dopo aver controllato la chiave"""
    tables = ("categorie", "prodotti")
    for table in tables:
        try:
            read_rows(conn.execute(f"SELECT owner_id, nome FROM {table} WHERE typeof(nome) = 'blob' LIMIT 1"))
        except InvalidTag:
            raise ValueError("ERRORE: HOMESTOCK_KEY non è la chiave con cui è stato cifrato il database") from None

    # user_version resta 0 finché il file non è stato ripulito, anche se il bot si ferma a metà
    clean = conn.execute("PRAGMA user_version").fetchone()[0] == 1
    for table in tables:
        for row in conn.execute(f"SELECT id, owner_id, nome FROM {table} WHERE typeof(nome) = 'text'").fetchall():
            conn.execute(f"UPDATE {table} SET nome = ? WHERE id = ?",
                         (crypto.encrypt(row["owner_id"], row["nome"]), row["id"]))
            clean = False
    conn.commit()
    if not clean:
        conn.execute("VACUUM")  # toglie dal file anche i vecchi nomi già cancellati
        conn.execute("PRAGMA user_version = 1")

def init_db():
    conn = get_connection()
    # Bot e web app usano lo stesso file: così chi legge non ferma chi scrive. Resta scritto nel file.
    # Per una copia serve il comando di backup di SQLite: accanto al database c'è anche il file -wal
    for _ in range(50):
        try:
            if conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal":
                break
        except sqlite3.OperationalError:  # solo la prima volta, se la web app sta usando il file. Alla peggio si riprova al riavvio
            time.sleep(0.1)
    cursor = conn.cursor()

    # Tabella Categorie
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS categorie (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL,
        nome TEXT NOT NULL,
        UNIQUE(owner_id, nome)
    )
    ''')

    # Tabella Prodotti
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS prodotti (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER NOT NULL,
        categoria_id INTEGER,
        nome TEXT NOT NULL,
        quantita REAL DEFAULT 0,
        unita_misura TEXT DEFAULT 'pz',
        soglia_minima REAL DEFAULT 1,
        tipo_scadenza TEXT, 
        FOREIGN KEY (categoria_id) REFERENCES categorie (id) ON DELETE SET NULL
    )
    ''')
    conn.commit()
    try:
        encrypt_old_names(conn)
    finally:
        conn.close()

# ==========================
# SEZIONE CHAT
# ==========================

def delete_all_data(owner_id):
    """Elimina tutto l'inventario di una chat"""
    conn = get_connection()
    conn.execute("PRAGMA secure_delete = ON")  # sovrascrive i dati, non li segna soltanto come liberi
    conn.execute("DELETE FROM prodotti WHERE owner_id = ?", (owner_id,))
    conn.execute("DELETE FROM categorie WHERE owner_id = ?", (owner_id,))
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # subito anche nel file principale
    conn.close()

def move_owner(old_id, new_id):
    """Sposta l'inventario su un altro owner_id. I nomi vanno cifrati di nuovo, perché dipendono da owner_id"""
    conn = get_connection()
    for cat in read_rows(conn.execute("SELECT * FROM categorie WHERE owner_id = ?", (old_id,))):
        same = find_name(read_rows(conn.execute("SELECT * FROM categorie WHERE owner_id = ?", (new_id,))), cat["nome"])
        if same:
            conn.execute("UPDATE prodotti SET categoria_id = ? WHERE categoria_id = ?", (same["id"], cat["id"]))
            conn.execute("DELETE FROM categorie WHERE id = ?", (cat["id"],))
        else:
            conn.execute("UPDATE categorie SET owner_id = ?, nome = ? WHERE id = ?",
                         (new_id, crypto.encrypt(new_id, cat["nome"]), cat["id"]))
    for prod in read_rows(conn.execute("SELECT * FROM prodotti WHERE owner_id = ?", (old_id,))):
        conn.execute("UPDATE prodotti SET owner_id = ?, nome = ? WHERE id = ?",
                     (new_id, crypto.encrypt(new_id, prod["nome"]), prod["id"]))
    conn.commit()
    conn.close()

# ==========================
# SEZIONE CATEGORIE
# ==========================

def add_category(owner_id, nome_categoria):
    """Restituisce False se il nome esiste già"""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")  # tra il controllo e la scrittura nessun altro può aggiungere lo stesso nome
        if find_name(read_rows(conn.execute("SELECT * FROM categorie WHERE owner_id = ?", (owner_id,))), nome_categoria):
            return False
        check_limit(conn, "categorie", owner_id, constants.MAX_CATEGORIES)
        conn.execute("INSERT INTO categorie (owner_id, nome) VALUES (?, ?)",
                     (owner_id, crypto.encrypt(owner_id, clean_name(nome_categoria))))
        conn.commit()
        return True
    finally:
        conn.close()

def get_categories(owner_id):
    conn = get_connection()
    curs = conn.execute("SELECT * FROM categorie WHERE owner_id = ?", (owner_id,))
    result = read_rows(curs)
    conn.close()
    return sorted(result, key=lambda category: category["nome"].casefold())

# --- LE FUNZIONI CHE TI MANCAVANO ---

def get_category_by_id(owner_id, cat_id):
    """Recupera una singola categoria per ID"""
    conn = get_connection()
    curs = conn.execute("SELECT * FROM categorie WHERE id = ? AND owner_id = ?", (cat_id, owner_id))
    rows = read_rows(curs)
    conn.close()
    return rows[0] if rows else None

def count_products_in_category(owner_id, cat_id):
    """Conta quanti prodotti ci sono in una categoria"""
    conn = get_connection()
    curs = conn.execute("SELECT COUNT(*) FROM prodotti WHERE categoria_id = ? AND owner_id = ?", (cat_id, owner_id))
    count = curs.fetchone()[0]
    conn.close()
    return count

def update_category_name(owner_id, cat_id, new_name):
    """Restituisce False se un'altra categoria ha già questo nome. Refused se la categoria non c'è più"""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        others = conn.execute("SELECT * FROM categorie WHERE owner_id = ? AND id IS NOT CAST(? AS INTEGER)",
                              (owner_id, cat_id))
        if find_name(read_rows(others), new_name):
            return False
        curs = conn.execute("UPDATE categorie SET nome = ? WHERE id = ? AND owner_id = ?",
                     (crypto.encrypt(owner_id, clean_name(new_name)), cat_id, owner_id))
        if not curs.rowcount:
            raise Refused("Categoria non trovata.")
        conn.commit()
        return True
    finally:
        conn.close()

def delete_category(owner_id, cat_id):
    """Elimina una categoria e imposta i suoi prodotti come 'Senza Categoria'"""
    conn = get_connection()
    # 1. Prima scolleghiamo i prodotti (li rendiamo orfani manualmente)
    conn.execute("UPDATE prodotti SET categoria_id = NULL WHERE categoria_id = ? AND owner_id = ?", (cat_id, owner_id))
    # 2. Poi cancelliamo la categoria
    conn.execute("DELETE FROM categorie WHERE id = ? AND owner_id = ?", (cat_id, owner_id))
    conn.commit()
    conn.close()

# ==========================
# SEZIONE PRODOTTI
# ==========================

def add_product(owner_id, categoria_id, nome, quantita, soglia):
    """Restituisce False se la categoria non esiste in questo inventario. Refused se il nome c'è già"""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        check_product_name(conn, owner_id, categoria_id, nome)
        check_limit(conn, "prodotti", owner_id, constants.MAX_PRODUCTS)
        curs = conn.execute('''
            INSERT INTO prodotti (owner_id, categoria_id, nome, quantita, soglia_minima)
            SELECT owner_id, id, ?, ?, ? FROM categorie WHERE id = ? AND owner_id = ?
        ''', (crypto.encrypt(owner_id, clean_name(nome)), quantita, soglia, categoria_id, owner_id))
        conn.commit()
        return curs.rowcount > 0
    finally:
        conn.close()

def get_products(owner_id):
    conn = get_connection()
    query = '''
        SELECT p.*, c.nome as nome_categoria 
        FROM prodotti p
        LEFT JOIN categorie c ON p.categoria_id = c.id AND c.owner_id = p.owner_id
        WHERE p.owner_id = ?
    '''
    curs = conn.execute(query, (owner_id,))
    result = read_rows(curs)
    conn.close()
    return sorted(result, key=by_category_and_name)

def get_low_stock_products(owner_id):
    conn = get_connection()
    query = '''
        SELECT p.*, c.nome as nome_categoria 
        FROM prodotti p
        LEFT JOIN categorie c ON p.categoria_id = c.id AND c.owner_id = p.owner_id
        WHERE p.owner_id = ? AND p.quantita <= p.soglia_minima
    '''
    curs = conn.execute(query, (owner_id,))
    result = read_rows(curs)
    conn.close()
    return sorted(result, key=by_category_and_name)

def get_orphaned_products(owner_id):
    """Recupera i prodotti che non hanno una categoria (orfani)"""
    conn = get_connection()
    curs = conn.execute("SELECT * FROM prodotti WHERE owner_id = ? AND categoria_id IS NULL", (owner_id,))
    result = read_rows(curs)
    conn.close()
    return sorted(result, key=lambda product: product["nome"].casefold())

# ==========================
# SEZIONE MODIFICA PRODOTTI
# ==========================

def get_products_by_category(owner_id, category_id):
    conn = get_connection()
    query = "SELECT * FROM prodotti WHERE categoria_id = ? AND owner_id = ?"
    curs = conn.execute(query, (category_id, owner_id))
    result = read_rows(curs)
    conn.close()
    return sorted(result, key=lambda product: product["nome"].casefold())

def get_product_by_id(owner_id, product_id):
    conn = get_connection()
    curs = conn.execute("SELECT * FROM prodotti WHERE id = ? AND owner_id = ?", (product_id, owner_id))
    rows = read_rows(curs)
    conn.close()
    return rows[0] if rows else None

def update_product_quantity(owner_id, product_id, new_quantity):
    conn = get_connection()
    curs = conn.execute("UPDATE prodotti SET quantita = ? WHERE id = ? AND owner_id = ?",
                        (new_quantity, product_id, owner_id))
    conn.commit()
    conn.close()
    return curs.rowcount > 0

def update_product_threshold(owner_id, product_id, new_threshold):
    conn = get_connection()
    curs = conn.execute("UPDATE prodotti SET soglia_minima = ? WHERE id = ? AND owner_id = ?",
                        (new_threshold, product_id, owner_id))
    conn.commit()
    conn.close()
    return curs.rowcount > 0

def step_product(owner_id, product_id, column, step):
    """Aggiunge step a 'quantita' o 'soglia_minima'. In un colpo solo, così bot e web app non si sovrascrivono"""
    conn = get_connection()
    curs = conn.execute(f"UPDATE prodotti SET {column} = MIN(MAX({column} + ?, 0), ?) WHERE id = ? AND owner_id = ?",
                        (step, constants.MAX_QUANTITY, product_id, owner_id))
    conn.commit()
    conn.close()
    return curs.rowcount > 0

def rename_product(owner_id, product_id, new_name):
    """Restituisce False se il prodotto non esiste in questo inventario. Refused se il nome c'è già"""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        product = conn.execute("SELECT id, categoria_id FROM prodotti WHERE id = ? AND owner_id = ?",
                               (product_id, owner_id)).fetchone()
        if not product:
            return False
        check_product_name(conn, owner_id, product["categoria_id"], new_name, product["id"])
        conn.execute("UPDATE prodotti SET nome = ? WHERE id = ?", (crypto.encrypt(owner_id, clean_name(new_name)), product["id"]))
        conn.commit()
        return True
    finally:
        conn.close()

def update_product_category(owner_id, product_id, new_category_id):
    """Restituisce False se il prodotto o la categoria non esistono in questo inventario.
    Refused se la nuova categoria ha già un prodotto con lo stesso nome"""
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        products = read_rows(conn.execute("SELECT * FROM prodotti WHERE id = ? AND owner_id = ?", (product_id, owner_id)))
        if not products:
            return False
        check_product_name(conn, owner_id, new_category_id, products[0]["nome"], products[0]["id"])
        curs = conn.execute('''
            UPDATE prodotti SET categoria_id = ?
            WHERE id = ? AND owner_id = ? AND EXISTS (SELECT 1 FROM categorie WHERE id = ? AND owner_id = ?)
        ''', (new_category_id, product_id, owner_id, new_category_id, owner_id))
        conn.commit()
        return curs.rowcount > 0
    finally:
        conn.close()

def delete_product(owner_id, product_id):
    """Restituisce False se il prodotto non esiste in questo inventario"""
    conn = get_connection()
    curs = conn.execute("DELETE FROM prodotti WHERE id = ? AND owner_id = ?", (product_id, owner_id))
    conn.commit()
    conn.close()
    return curs.rowcount > 0

if __name__ == '__main__':
    init_db()