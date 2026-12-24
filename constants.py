# --- STATI CATEGORIE ---
# Prima avevi solo range(2), ora dobbiamo gestire anche la modifica, le azioni e la rinomina
INSERIMENTO_NOME_CATEGORIA, SCELTA_DOPO_CATEGORIA, MODIFICA_CATEGORIA, AZIONI_CATEGORIA, RINOMINA_CATEGORIA = range(5)

# --- STATI PRODOTTI ---
# Partiamo da 10 per non accavallarci con le categorie
SCELTA_CATEGORIA_PRODOTTO, NOME_PRODOTTO, QUANTITA_PRODOTTO, SOGLIA_PRODOTTO, FINE_PRODOTTO, MODIFICA_PRODOTTO, INSERIMENTO_QUANTITA, RINOMINA_PRODOTTO = range(10, 18)

# --- LIMITI (il bot è aperto a tutti) ---
MAX_NAME_LENGTH = 50
MAX_CATEGORIES = 50  # per chat: Telegram accetta al massimo 100 bottoni per schermata
MAX_PRODUCTS = 500  # per chat
MAX_QUANTITY = 9999

# --- PAGINE ---
PAGE_LENGTH = 3800  # Telegram accetta 4096 caratteri per messaggio: il resto è per titolo e intestazione
PRODUCTS_PER_PAGE = 40
WHATSAPP_URL_LENGTH = 2000  # oltre, il link potrebbe essere rifiutato o tagliato
