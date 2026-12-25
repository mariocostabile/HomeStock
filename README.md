# HomeStock

HomeStock è un bot Telegram progettato per semplificare la gestione dell'inventario domestico. Permette agli utenti di tracciare gli articoli casalinghi, organizzarli in categorie, impostare soglie di scorta minima e generare automaticamente liste della spesa.

![Python Version](https://img.shields.io/badge/python-3.10%2B-blue)
![Bot Status](https://img.shields.io/badge/status-online-green)
![License](https://img.shields.io/badge/License-CC%20BY--NC--SA%204.0-lightgrey.svg)

## Funzionalità

* **Gestione Categorie:** Creazione, rinomina ed eliminazione di categorie (es. Cucina, Bagno, Dispensa).
* **Gestione Prodotti:** Aggiunta di prodotti con nome, quantità attuale e soglia minima di allerta.
* **Lista della Spesa Intelligente:** Generazione automatica di una lista degli articoli la cui quantità è inferiore alla soglia impostata.
* **Visualizzazione Inventario Completo:** Mostra una lista completa di tutti gli articoli posseduti, raggruppati per categoria con indicatori di stato.
* **Pannello di Controllo Interattivo:** Interfaccia inline per modificare rapidamente le scorte (+/-), aggiornare le soglie, spostare articoli tra categorie o eliminarli.
* **Interfaccia Smart Grid:** L'interfaccia adatta automaticamente la disposizione dei pulsanti (lista vs griglia a due colonne) in base al numero di elementi per ottimizzare lo spazio sullo schermo.
* **Sicurezza dei Dati:** L'eliminazione di una categoria non cancella i prodotti contenuti; questi vengono spostati in un'area sicura "Senza Categoria" per essere riassegnati.

### Modalità Condivisa (Gruppi)
HomeStock supporta nativamente i gruppi Telegram.
* **Uso Privato:** Se scrivi al bot in privato, gestisci il tuo inventario personale.
* **Uso Condiviso:** Aggiungi il bot a un gruppo (es. "Coinquilini" o "Famiglia"). L'inventario sarà automaticamente condiviso tra tutti i membri del gruppo. Chiunque nel gruppo può aggiungere, modificare o visualizzare gli stessi prodotti.
* **Sul web:** Con la web app attiva, rendi il bot amministratore del gruppo e scrivi `/webapp` nel gruppo. Entra solo chi ne fa parte: lo verifica il bot con Telegram.

### Web App
* **Tablet in cucina:** Modalità per uno schermo fisso, in orizzontale o in verticale: bottoni grandi, tutti i comandi, cambio di inventario con un tocco, tastierino numerico, schermo sempre acceso e dati che si aggiornano da soli. Si attiva dal menu e vale solo per quel dispositivo.
* **Un solo gruppo sul dispositivo:** Su un tablet condiviso si può togliere il proprio inventario: resta apribile solo quello del gruppo, finché non si esce e si rientra con la password.
* **Personalizzazione:** Sette stili (Classico, Fumetto, Neon, Barattoli, Fumetto + barattoli, Caramella, Calamite), uno per il giorno e uno per la sera, ognuno con i suoi suoni, che si possono spegnere.

## Architettura Tecnica

Il progetto segue una struttura modulare per garantire manutenibilità e scalabilità:

* **Linguaggio:** Python 3.x
* **Framework:** `python-telegram-bot` (Asincrono)
* **Database:** SQLite (Supporto nativo, nessuna configurazione server richiesta)
* **Design Pattern:** Separazione delle responsabilità (Layer Database, Utility UI e Logica degli Handler sono separati).

### Struttura del Progetto

```text
HomeStock/
├── handlers/               # Logica del bot e stati della conversazione
│   ├── __init__.py
│   ├── categories.py       # Logica CRUD Categorie
│   ├── common.py           # Comandi Start e Cancel
│   └── products.py         # Gestione Prodotti e visualizzazioni
├── .env                    # TELEGRAM_TOKEN, HOMESTOCK_KEY (chiave che cifra i nomi) e HOMESTOCK_WEB_URL (facoltativo)
├── .gitignore              # Regole di esclusione Git
├── static/                 # Pagine della web app
├── accounts.py             # Accesso alla web app: link, password e sessioni
├── config.py               # Caricamento configurazioni
├── constants.py            # Definizioni degli stati per ConversationHandler
├── crypto.py               # Cifratura dei nomi nel database
├── database.py             # Connessione SQLite e query
├── main.py                 # Entry point e routing
├── utils.py                # Helper UI e funzioni di formattazione
├── web.py                  # Web app, processo separato dal bot
└── requirements.txt        # Dipendenze Python