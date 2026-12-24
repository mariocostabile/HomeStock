import os
from dotenv import load_dotenv

# Carica le variabili dal file .env
load_dotenv()

# Legge il token
TOKEN = os.getenv("TELEGRAM_TOKEN")

# Se non lo trova, ferma tutto e ti avvisa
if not TOKEN:
    raise ValueError("ERRORE: Nessun Token trovato! Controlla il file .env")

# Chiave che cifra i nomi nel database: 64 byte in esadecimale. Se si perde, i nomi non si recuperano
try:
    ENCRYPTION_KEY = bytes.fromhex(os.getenv("HOMESTOCK_KEY", ""))
except ValueError:
    ENCRYPTION_KEY = b""
if len(ENCRYPTION_KEY) != 64:
    raise ValueError("ERRORE: HOMESTOCK_KEY manca o non è valida. Per crearne una: "
                     "python -c 'import secrets; print(secrets.token_hex(64))'")
