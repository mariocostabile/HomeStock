import html
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import constants


SHOPPING_LIST_TITLE = "🚨 Lista della Spesa"
INVENTORY_TITLE = "📋 Inventario Completo"


# --- KEYBOARD GENERATORS ---

def create_smart_grid(buttons, back_button_data=None, cols=None, arrows=None):
    """
    Prende una lista piatta di bottoni.
    - Se cols=1: Forza 1 colonna (Bottoni Larghi).
    - Se cols=2: Forza 2 colonne (Griglia).
    - Se cols=None (Auto): Se bottoni >= 2 fa 2 colonne, altrimenti 1.
    Le frecce delle pagine (arrows) e il tasto indietro vanno sempre in fondo, su righe a parte.
    """
    keyboard = []

    # Logica decisione colonne
    use_grid = False

    if cols == 1:
        use_grid = False  # Forza lista verticale
    elif cols == 2:
        use_grid = True  # Forza griglia
    else:
        # Logica Automatica (Default)
        if len(buttons) >= 2:
            use_grid = True
        else:
            use_grid = False

    # Costruzione Layout
    if use_grid:
        for i in range(0, len(buttons), 2):
            keyboard.append(buttons[i:i + 2])
    else:
        for btn in buttons:
            keyboard.append([btn])

    if arrows:
        keyboard.append(arrows)

    # Aggiungi tasto indietro se richiesto
    if back_button_data:
        keyboard.append([InlineKeyboardButton("🔙 Indietro", callback_data=back_button_data)])

    return InlineKeyboardMarkup(keyboard)


def create_arrows(prefix, page, total):
    """Frecce per cambiare pagina, con callback_data 'prefix_numero'. Lista vuota se la pagina è unica."""
    arrows = []
    if page > 0:
        arrows.append(InlineKeyboardButton("◀", callback_data=f"{prefix}_{page - 1}"))
    if page < total - 1:
        arrows.append(InlineKeyboardButton("▶", callback_data=f"{prefix}_{page + 1}"))
    return arrows


def get_main_menu_keyboard():
    # Nomi corti: nei gruppi Telegram taglia quelli lunghi. Gli stessi del menu in static/app.js
    buttons = [
        InlineKeyboardButton("🛒 Prodotti", callback_data='menu_prodotti'),
        InlineKeyboardButton("📂 Categorie", callback_data='menu_categorie'),
        InlineKeyboardButton("🚨 Lista Spesa", callback_data='show_shopping_list'),
        InlineKeyboardButton("📋 Inventario", callback_data='show_full_inventory')
    ]
    # Smart grid automatica
    return create_smart_grid(buttons)


def product_state(product):
    if product['quantita'] < product['soglia_minima']:
        return "🔴 Da comprare"
    if product['quantita'] == product['soglia_minima']:
        return "🟡 Al minimo"
    return "🟢 Ne hai abbastanza"


# --- INPUT ---

def parse_quantity(text):
    """Converte in numero ciò che scrive l'utente. ValueError se non è un numero intero da 0 al massimo."""
    value = float(text)
    if not text.strip().isdecimal() or value > constants.MAX_QUANTITY:
        raise ValueError(f"quantità non valida: {text}")
    return value


async def reject_long_name(message, back_button_data):
    """Se il nome è troppo lungo lo dice all'utente e restituisce True"""
    if len(message.text) <= constants.MAX_NAME_LENGTH:
        return False
    await message.reply_text(f"⚠️ Nome troppo lungo: massimo {constants.MAX_NAME_LENGTH} lettere. Scrivine uno più corto:",
                             reply_markup=create_smart_grid([], back_button_data=back_button_data))
    return True


# --- FORMATTING ---

def whatsapp_message(message_text):
    """Testo di una lista per WhatsApp e link che lo apre, None se è troppo lungo per un link"""
    # Su WhatsApp il grassetto si scrive con gli asterischi
    text = html.unescape(message_text.replace("<b>", "*").replace("</b>", "*")).strip()
    url = f"https://api.whatsapp.com/send?text={quote(text)}"  # wa.me rovina le emoji
    return text, url if len(url) <= constants.WHATSAPP_URL_LENGTH else None


def create_send_buttons(message_text, print_data, whatsapp_data):
    """Bottoni per inviare una lista. Se è troppo lunga per il link di WhatsApp, il bot manda il testo da copiare"""
    _, url = whatsapp_message(message_text)
    return [InlineKeyboardButton("📤 Invia in Chat", callback_data=print_data),
            InlineKeyboardButton("💬 Invia su WhatsApp", url=url, callback_data=None if url else whatsapp_data)]


def split_pages(text):
    """Divide un elenco in pagine che Telegram accetta. Ogni pagina ripete il titolo e l'intestazione interrotta."""
    title, *lines = text.split("\n")
    pages, page, size, heading = [], [], 0, None
    for i, line in enumerate(lines):
        after_blank = i > 0 and lines[i - 1] == ""
        if page and size + len(line) + 1 > constants.PAGE_LENGTH:
            pages.append(page)
            page = [""] if not line or after_blank else ["", f"{heading} (continua)"]
            size = 0
        if after_blank:
            heading = line
        page.append(line)
        size += len(line) + 1
    pages.append(page)

    return ["\n".join([title if len(pages) == 1 else f"{title} (pagina {n} di {len(pages)})", *page])
            for n, page in enumerate(pages, 1)]


def format_inventory_message(products, shopping_list_mode=False):
    """
    Formatta la lista dei prodotti.
    shopping_list_mode=True: Separa 'Da comprare' (Rosso) da 'Al minimo' (Giallo).
    shopping_list_mode=False: Mostra tutto raggruppato per categoria con icone R/G/V.
    """
    title = SHOPPING_LIST_TITLE if shopping_list_mode else INVENTORY_TITLE
    if not products:
        if shopping_list_mode:
            return f"{title}\n\n🎉 <b>Ottimo! Hai tutto quello che ti serve.</b>\nLa dispensa è piena."
        else:
            return f"{title}\n\n📦 <b>Nessun prodotto trovato.</b>\nInizia ad aggiungere qualcosa!"

    text = f"<b>{title}</b>\n"

    # --- LOGICA LISTA DELLA SPESA (SEPARATA) ---
    if shopping_list_mode:
        red_list = []  # Quantità < Soglia
        yellow_list = []  # Quantità == Soglia

        for p in products:
            if p['quantita'] < p['soglia_minima']:
                red_list.append(p)
            elif p['quantita'] == p['soglia_minima']:
                yellow_list.append(p)

        # 1. Sezione Da comprare (Rossi)
        if red_list:
            text += "\n🔴 <b>Da comprare</b>\n"
            grouped_red = {}
            for p in red_list:
                cat = p['nome_categoria'] if p['nome_categoria'] else "Altro"
                if cat not in grouped_red: grouped_red[cat] = []
                grouped_red[cat].append(p)

            for category, items in grouped_red.items():
                for item in items:
                    # Rimuove .0 se è intero
                    qty_str = f"{int(item['quantita'])}" if item['quantita'].is_integer() else f"{item['quantita']}"
                    # FORMATO: "🔴 Nome: Quantità (Min: Minimo)"
                    text += f"🔴 <b>{html.escape(item['nome'])}</b>: {qty_str} (Min: {item['soglia_minima']:g})\n"

        # 2. Sezione Al minimo (Gialli)
        if yellow_list:
            text += "\n🟡 <b>Al minimo</b>\n"
            grouped_yellow = {}
            for p in yellow_list:
                cat = p['nome_categoria'] if p['nome_categoria'] else "Altro"
                if cat not in grouped_yellow: grouped_yellow[cat] = []
                grouped_yellow[cat].append(p)

            for category, items in grouped_yellow.items():
                for item in items:
                    # Rimuove .0 se è intero
                    qty_str = f"{int(item['quantita'])}" if item['quantita'].is_integer() else f"{item['quantita']}"
                    # FORMATO: "🟡 Nome: Quantità (Min: Minimo)"
                    text += f"🟡 <b>{html.escape(item['nome'])}</b>: {qty_str} (Min: {item['soglia_minima']:g})\n"

        return text

    # --- LOGICA INVENTARIO COMPLETO (STANDARD) ---
    grouped = {}
    for p in products:
        cat = p['nome_categoria'] if p['nome_categoria'] else "Senza Categoria"
        if cat not in grouped:
            grouped[cat] = []
        grouped[cat].append(p)

    for category, items in grouped.items():
        text += f"\n📂 <b>{html.escape(category)}</b>\n"
        for item in items:
            qty = item['quantita']
            soglia = item['soglia_minima']

            # Logica Icone a 3 stati
            if qty < soglia:
                icon = "🔴"  # Sotto soglia
            elif qty == soglia:
                icon = "🟡"  # Al limite
            else:
                icon = "🟢"  # Ok

            qty_str = f"{int(qty)}" if qty.is_integer() else f"{qty}"
            soglia_str = f"{int(soglia)}" if soglia.is_integer() else f"{soglia}"

            # FORMATO INVENTARIO: "🔴 Nome: Quantità (Min: Soglia)"
            text += f"{icon} <b>{html.escape(item['nome'])}</b>: {qty_str} (Min: {soglia_str})\n"

    return text