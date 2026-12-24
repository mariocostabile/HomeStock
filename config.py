import os
from dotenv import load_dotenv

# Carica le variabili dal file .env
load_dotenv()

# Token di Telegram: serve solo al bot, che lo controlla in main.py. La web app non deve averlo
TOKEN = os.getenv("TELEGRAM_TOKEN")

# Indirizzo pubblico della web app, con la barra finale. Senza, il comando /webapp non esiste
WEB_URL = os.getenv("HOMESTOCK_WEB_URL")

# Chiave che cifra i nomi nel database: 64 byte in esadecimale. Se si perde, i nomi non si recuperano
try:
    ENCRYPTION_KEY = bytes.fromhex(os.getenv("HOMESTOCK_KEY", ""))
except ValueError:
    ENCRYPTION_KEY = b""
if len(ENCRYPTION_KEY) != 64:
    raise ValueError("ERRORE: HOMESTOCK_KEY manca o non è valida. Per crearne una: "
                     "python -c 'import secrets; print(secrets.token_hex(64))'")
