import math

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, ConversationHandler
from telegram.helpers import escape_markdown
import database
import constants
import utils

SHOPPING_LIST_TITLE = "🚨 Lista della spesa"
INVENTORY_TITLE = "📋 Inventario completo"
DUPLICATE_TEXT = "⚠️ In questa categoria c'è già un prodotto con questo nome."


# --- MENU PRODOTTI ---
async def menu_prodotti(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    buttons = [
        InlineKeyboardButton("➕ Aggiungi Prodotto", callback_data='add_prod_start'),
        InlineKeyboardButton("✏️ Modifica / Aggiorna", callback_data='mod_start')
    ]
    markup = utils.create_smart_grid(buttons, back_button_data='main_menu')

    await query.edit_message_text("🛒 **Gestione Prodotti**\nQui puoi aggiungere o modificare le scorte.",
                                  reply_markup=markup, parse_mode='Markdown')
    return ConversationHandler.END


# --- VISUALIZZAZIONE ---

async def show_page(query, text, prefix, buttons):
    """Mostra la pagina indicata nel bottone: 'prefix' è la prima, 'prefix_1' la seconda e così via"""
    pages = utils.split_pages(text)
    page = min(int(query.data.removeprefix(prefix).strip("_") or 0), len(pages) - 1)
    markup = utils.create_smart_grid(buttons, back_button_data='main_menu',
                                     arrows=utils.create_arrows(prefix, page, len(pages)))
    await query.edit_message_text(pages[page], reply_markup=markup, parse_mode='Markdown')


async def show_full_inventory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # MODIFICA: Chat ID
    owner_id = update.effective_chat.id
    products = database.get_products(owner_id)

    # shopping_list_mode=False (default) -> Inventario standard
    message_text = utils.format_inventory_message(products, title=INVENTORY_TITLE, shopping_list_mode=False)

    buttons = utils.create_send_buttons(message_text, 'print_full_inventory') if products else []
    await show_page(query, message_text, 'show_full_inventory', buttons)
    return ConversationHandler.END


async def show_shopping_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # MODIFICA: Chat ID
    owner_id = update.effective_chat.id
    # Nota: get_low_stock_products restituisce tutto ciò che è <= soglia (quindi Rossi e Gialli)
    products = database.get_low_stock_products(owner_id)

    if not products:
        message_text = "🎉 **Ottimo! Hai tutto quello che ti serve.**"
        buttons = []
    else:
        # shopping_list_mode=True -> Divide Rossi e Gialli
        message_text = utils.format_inventory_message(products, title=SHOPPING_LIST_TITLE, shopping_list_mode=True)
        buttons = utils.create_send_buttons(message_text, 'print_shopping_list')

    await show_page(query, message_text, 'show_shopping_list', buttons)
    return ConversationHandler.END


# --- FUNZIONI DI STAMPA ---

async def print_shopping_list_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # MODIFICA: Chat ID per recuperare i dati
    chat_id = update.effective_chat.id
    products = database.get_low_stock_products(chat_id)

    if not products: return

    # shopping_list_mode=True -> Divide Rossi e Gialli
    message_text = utils.format_inventory_message(products, title=SHOPPING_LIST_TITLE, shopping_list_mode=True)

    await query.message.delete()
    for page in utils.split_pages(message_text):
        await context.bot.send_message(chat_id=chat_id, text=page, parse_mode='Markdown')

    menu_text = f"Eccoci tornati al menu principale."
    menu_markup = utils.get_main_menu_keyboard()
    await context.bot.send_message(chat_id=chat_id, text=menu_text, reply_markup=menu_markup)


async def print_full_inventory_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # MODIFICA: Chat ID
    chat_id = update.effective_chat.id
    products = database.get_products(chat_id)

    message_text = utils.format_inventory_message(products, title=INVENTORY_TITLE)

    await query.message.delete()
    for page in utils.split_pages(message_text):
        await context.bot.send_message(chat_id=chat_id, text=page, parse_mode='Markdown')

    menu_text = f"Eccoci tornati al menu principale."
    menu_markup = utils.get_main_menu_keyboard()
    await context.bot.send_message(chat_id=chat_id, text=menu_text, reply_markup=menu_markup)


# --- INSERIMENTO PRODOTTI ---
async def step_1_ask_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # MODIFICA: Chat ID
    owner_id = update.effective_chat.id
    categorie = database.get_categories(owner_id)

    if not categorie:
        buttons = [InlineKeyboardButton("➕ Nuova Categoria", callback_data='add_cat')]
        await query.edit_message_text('Per iniziare crea una categoria, ad esempio "Frigo" o "Bagno".',
                                      reply_markup=utils.create_smart_grid(buttons, back_button_data='main_menu'))
        return ConversationHandler.END

    if len(database.get_products(owner_id)) >= constants.MAX_PRODUCTS:
        await query.edit_message_text(
            f"⚠️ Questo inventario ha raggiunto il massimo di {constants.MAX_PRODUCTS} prodotti.\n"
            "Eliminane qualcuno per aggiungerne altri.", reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    buttons = []
    for cat in categorie:
        buttons.append(InlineKeyboardButton(cat['nome'], callback_data=f"sel_cat_{cat['id']}"))

    markup = utils.create_smart_grid(buttons, back_button_data='menu_prodotti')

    if query.message:
        await query.edit_message_text("1️⃣ **Scegli la categoria:**", reply_markup=markup, parse_mode='Markdown')
    return constants.SCELTA_CATEGORIA_PRODOTTO


async def step_2_ask_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data.startswith("sel_cat_"):
        context.user_data['temp_cat_id'] = query.data.split("_")[2]

    keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_1')]]
    await query.edit_message_text("2️⃣ **Come si chiama il prodotto?**", reply_markup=InlineKeyboardMarkup(keyboard),
                                  parse_mode='Markdown')
    return constants.NOME_PRODOTTO


async def step_3_ask_qty(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        if await utils.reject_long_name(update.message, back_button_data='back_to_step_1'):
            return constants.NOME_PRODOTTO
        products = database.get_products_by_category(update.effective_chat.id, context.user_data['temp_cat_id'])
        if database.find_name(products, update.message.text):
            keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_1')]]
            await update.message.reply_text(f"{DUPLICATE_TEXT} Scrivi un altro nome:",
                                            reply_markup=InlineKeyboardMarkup(keyboard))
            return constants.NOME_PRODOTTO
        context.user_data['temp_nome'] = update.message.text
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_2')]]
        await update.message.reply_text(
            f"Ok, **{escape_markdown(context.user_data['temp_nome'])}**.\n3️⃣ **Quantità attuale?**\n(Scrivi solo il numero)",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    elif update.callback_query:
        query = update.callback_query
        await query.answer()
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_2')]]
        await query.edit_message_text(
            f"Ok, **{escape_markdown(context.user_data['temp_nome'])}**.\n3️⃣ **Quantità attuale?**\n(Scrivi solo il numero)",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    return constants.QUANTITA_PRODOTTO


async def step_4_ask_threshold(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Caso input testuale (Utente ha appena scritto la Quantità)
    if update.message:
        try:
            # Proviamo a convertire in numero
            context.user_data['temp_qty'] = utils.parse_quantity(update.message.text)
        except ValueError:
            # ERRORE: Non è un numero. Aggiungiamo il tasto indietro!
            keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_2')]]
            await update.message.reply_text(
                f"⚠️ **Devi inserire un numero intero, da 0 a {constants.MAX_QUANTITY}!**\n(Es: 1, 5, 10)\n\nRiprova o torna indietro:",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode='Markdown'
            )
            # Rimaniamo nello stato QUANTITA_PRODOTTO finché non inserisce giusto o torna indietro
            return constants.QUANTITA_PRODOTTO

        # Se è andato tutto bene, procediamo a chiedere la soglia
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_3')]]
        await update.message.reply_text("4️⃣ **Quantità Minima?**\n(Da questo numero in giù finisce nella lista della spesa)",
                                        reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')

    # Caso callback (Tasto Indietro premuto dallo step successivo)
    elif update.callback_query:
        query = update.callback_query
        await query.answer()
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_3')]]
        await query.edit_message_text("4️⃣ **Quantità Minima?**", reply_markup=InlineKeyboardMarkup(keyboard),
                                      parse_mode='Markdown')

    return constants.SOGLIA_PRODOTTO


async def step_5_save_final(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        input_soglia = utils.parse_quantity(update.message.text)
    except ValueError:
        # ERRORE: Non è un numero. Aggiungiamo il tasto indietro!
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_3')]]
        await update.message.reply_text(
            f"⚠️ **Devi inserire un numero intero, da 0 a {constants.MAX_QUANTITY}!**\nRiprova o torna indietro:",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode='Markdown'
        )
        return constants.SOGLIA_PRODOTTO

    owner_id = update.effective_chat.id

    # Recuperiamo la quantità inserita prima
    qty = context.user_data['temp_qty']

    # Salvataggio nel DB
    try:
        added = database.add_product(
            owner_id,
            context.user_data['temp_cat_id'],
            context.user_data['temp_nome'],
            qty,
            input_soglia
        )
    except database.DuplicateName:
        await update.message.reply_text(DUPLICATE_TEXT, reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END
    if not added:
        await update.message.reply_text("⚠️ Categoria non trovata, prodotto non aggiunto.",
                                        reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    # --- Visualizzazione Pulita (No decimali se intero) ---
    real_qty = int(qty) if qty.is_integer() else qty
    real_soglia = int(input_soglia) if input_soglia.is_integer() else input_soglia

    msg = f"✅ **{escape_markdown(context.user_data['temp_nome'])}** aggiunto!\n(Quantità: {real_qty} | Minimo: {real_soglia})"

    keyboard = [[InlineKeyboardButton("➕ Altro", callback_data='add_prod_start')],
                [InlineKeyboardButton("🏠 Menu", callback_data='main_menu')]]

    await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
    return constants.FINE_PRODOTTO


# --- MODIFICA PRODOTTI ---

async def list_products_for_category(query, context, cat_id):
    # MODIFICA: Chat ID (da query.message per i callback)
    owner_id = query.message.chat_id

    if cat_id == 'orphan':
        products = database.get_orphaned_products(owner_id)
        title = "⚠️ Prodotti Senza Categoria"
    else:
        products = database.get_products_by_category(owner_id, cat_id)
        title = "📦 Scegli il prodotto:"

    # La pagina resta in memoria, per tornarci dopo aver aperto un prodotto
    per_page = constants.PRODUCTS_PER_PAGE
    total_pages = max(1, math.ceil(len(products) / per_page))
    page = min(context.user_data.get('current_mod_page', 0), total_pages - 1)

    buttons = []
    for p in products[page * per_page:(page + 1) * per_page]:
        buttons.append(InlineKeyboardButton(f"{p['nome']}", callback_data=f"mod_prod_{p['id']}"))

    markup = utils.create_smart_grid(buttons, back_button_data='mod_start',
                                     arrows=utils.create_arrows(f"mod_cat_{cat_id}", page, total_pages))

    if total_pages > 1:
        title += f" (pagina {page + 1} di {total_pages})"
    text = f"**{title}**" if products else f"{title}\n\n_Vuoto_"
    await query.edit_message_text(text, reply_markup=markup, parse_mode='Markdown')


async def show_move_category_selection(query, context, prod_id):
    # MODIFICA: Chat ID
    owner_id = query.message.chat_id
    categorie = database.get_categories(owner_id)

    if not categorie:
        await query.answer("Crea prima delle categorie!", show_alert=True)
        return

    buttons = []
    for cat in categorie:
        buttons.append(InlineKeyboardButton(f"📂 {cat['nome']}", callback_data=f"act_move_do_{prod_id}_{cat['id']}"))

    markup = utils.create_smart_grid(buttons, back_button_data=f"mod_prod_{prod_id}")

    await query.edit_message_text("📍 **Dove vuoi spostare questo prodotto?**", reply_markup=markup,
                                  parse_mode='Markdown')


def build_control_panel(prod):
    qty = prod['quantita']
    soglia = prod['soglia_minima']
    qty_str = f"{int(qty)}" if qty.is_integer() else f"{qty}"
    soglia_str = f"{int(soglia)}" if soglia.is_integer() else f"{soglia}"

    cat_name = "⚠️ Nessuna"
    if prod['categoria_id']:
        cat_info = database.get_category_by_id(prod['owner_id'], prod['categoria_id'])
        if cat_info: cat_name = cat_info['nome']

    # --- LOGICA STATI NEL PANNELLO ---
    if qty < soglia:
        status = "🔴 SCORTA BASSA"
    elif qty == soglia:
        status = "🟡 IN ESAURIMENTO"
    else:
        status = "🟢 OK"

    text = (
        f"✏️ **Gestione: {escape_markdown(prod['nome'])}**\n"
        f"📂 Categoria: {escape_markdown(cat_name)}\n"
        f"----------------------------\n"
        f"📦 Quantità: **{qty_str}**\n"
        f"⚠️ Minimo: **{soglia_str}**\n"
        f"Stato: {status}\n"
    )

    keyboard = [
        [InlineKeyboardButton("➖ Quantità", callback_data=f"act_stock_minus_{prod['id']}"),
         InlineKeyboardButton("Quantità ➕", callback_data=f"act_stock_plus_{prod['id']}")],
        [InlineKeyboardButton("🔢 Inserisci quantità", callback_data=f"act_qty_{prod['id']}")],
        [InlineKeyboardButton("➖ Minimo", callback_data=f"act_thr_minus_{prod['id']}"),
         InlineKeyboardButton("Minimo ➕", callback_data=f"act_thr_plus_{prod['id']}")],
        [InlineKeyboardButton("🔢 Inserisci minimo", callback_data=f"act_min_{prod['id']}")],
        [InlineKeyboardButton("✏️ Rinomina", callback_data=f"act_ren_{prod['id']}")],
        [InlineKeyboardButton("📂 Sposta in Categoria", callback_data=f"act_move_start_{prod['id']}")],
        [InlineKeyboardButton("🗑️ Elimina Prodotto", callback_data=f"act_del_{prod['id']}")],
        [InlineKeyboardButton("🔙 Indietro", callback_data="back_to_prod_list")]
    ]
    return text, InlineKeyboardMarkup(keyboard)


async def show_control_panel(query, prod):
    text, markup = build_control_panel(prod)
    try:
        await query.edit_message_text(text, reply_markup=markup, parse_mode='Markdown')
    except Exception:
        pass


async def save_typed_quantity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    owner_id = update.effective_chat.id
    prod_id = context.user_data['qty_prod_id']
    try:
        new_val = utils.parse_quantity(update.message.text)
    except ValueError:
        keyboard = [[InlineKeyboardButton("🔙 Annulla", callback_data=f"mod_prod_{prod_id}")]]
        await update.message.reply_text(
            f"⚠️ **Devi inserire un numero intero, da 0 a {constants.MAX_QUANTITY}!**\n(Es: 1, 5, 10)\n\nRiprova o annulla:",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
        return constants.INSERIMENTO_QUANTITA

    context.user_data['qty_save'](owner_id, prod_id, new_val)
    prod = database.get_product_by_id(owner_id, prod_id)
    if not prod:
        await update.message.reply_text("⚠️ Prodotto non trovato.", reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    text, markup = build_control_panel(prod)
    await update.message.reply_text(text, reply_markup=markup, parse_mode='Markdown')
    return constants.MODIFICA_PRODOTTO


async def save_renamed_product(update: Update, context: ContextTypes.DEFAULT_TYPE):
    owner_id = update.effective_chat.id
    prod_id = context.user_data['rename_prod_id']
    if await utils.reject_long_name(update.message, back_button_data=f"mod_prod_{prod_id}"):
        return constants.RINOMINA_PRODOTTO
    try:
        renamed = database.rename_product(owner_id, prod_id, update.message.text)
    except database.DuplicateName:
        keyboard = [[InlineKeyboardButton("🔙 Annulla", callback_data=f"mod_prod_{prod_id}")]]
        await update.message.reply_text(f"{DUPLICATE_TEXT} Scrivi un altro nome:",
                                        reply_markup=InlineKeyboardMarkup(keyboard))
        return constants.RINOMINA_PRODOTTO
    if not renamed:
        await update.message.reply_text("⚠️ Prodotto non trovato.", reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    text, markup = build_control_panel(database.get_product_by_id(owner_id, prod_id))
    await update.message.reply_text(text, reply_markup=markup, parse_mode='Markdown')
    return constants.MODIFICA_PRODOTTO


async def start_modify_flow(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # MODIFICA: Chat ID
    owner_id = update.effective_chat.id
    categorie = database.get_categories(owner_id)
    orphans = database.get_orphaned_products(owner_id)

    buttons = []

    if orphans:
        buttons.append(InlineKeyboardButton(f"⚠️ Senza Categoria ({len(orphans)})", callback_data="mod_cat_orphan"))

    if not categorie and not orphans:
        await query.edit_message_text("⚠️ Non hai categorie né prodotti!", reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    for cat in categorie:
        buttons.append(InlineKeyboardButton(f"📂 {cat['nome']}", callback_data=f"mod_cat_{cat['id']}"))

    markup = utils.create_smart_grid(buttons, back_button_data='menu_prodotti')

    await query.edit_message_text("✏️ **Scegli la categoria del prodotto:**", reply_markup=markup,
                                  parse_mode='Markdown')
    return constants.MODIFICA_PRODOTTO


async def manage_product_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    owner_id = update.effective_chat.id

    if data.startswith("mod_cat_"):
        cat_id, *page = data.split("_")[2:]
        context.user_data['current_mod_cat_id'] = cat_id
        context.user_data['current_mod_page'] = int(page[0]) if page else 0
        await list_products_for_category(query, context, cat_id)
        return constants.MODIFICA_PRODOTTO

    if data.startswith("mod_prod_"):
        prod_id = data.split("_")[2]
        prod = database.get_product_by_id(owner_id, prod_id)
        if not prod:
            await query.answer("Errore: Prodotto non trovato.", show_alert=True)
            return constants.MODIFICA_PRODOTTO
        if prod['categoria_id'] is None:
            context.user_data['current_mod_cat_id'] = 'orphan'
        else:
            context.user_data['current_mod_cat_id'] = prod['categoria_id']
        await show_control_panel(query, prod)
        return constants.MODIFICA_PRODOTTO

    if data.startswith("act_"):
        parts = data.split("_")
        action_type = parts[1]

        if action_type == "del":
            prod = database.get_product_by_id(owner_id, parts[2])
            if not prod:
                await query.answer("Errore: Prodotto non trovato.", show_alert=True)
                return constants.MODIFICA_PRODOTTO
            await query.answer()
            keyboard = [[InlineKeyboardButton("🔙 Annulla", callback_data=f"mod_prod_{prod['id']}")],
                        [InlineKeyboardButton("🗑️ Sì, elimina", callback_data=f"act_delok_{prod['id']}")]]
            await query.edit_message_text(f"🗑️ **Eliminare {escape_markdown(prod['nome'])}?**",
                                          reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
            return constants.MODIFICA_PRODOTTO

        if action_type == "delok":
            prod_id = parts[2]
            deleted = database.delete_product(owner_id, prod_id)
            await query.answer("🗑️ Prodotto eliminato!" if deleted else "Errore: Prodotto non trovato.")
            cat_id = context.user_data.get('current_mod_cat_id')
            await list_products_for_category(query, context, cat_id)
            return constants.MODIFICA_PRODOTTO

        if action_type in ("qty", "min"):
            prod = database.get_product_by_id(owner_id, parts[2])
            if not prod:
                await query.answer("Errore: Prodotto non trovato.", show_alert=True)
                return constants.MODIFICA_PRODOTTO
            await query.answer()
            context.user_data['qty_prod_id'] = prod['id']
            if action_type == "qty":
                title, save = "Quantità attuale", database.update_product_quantity
            else:
                title, save = "Minimo", database.update_product_threshold
            context.user_data['qty_save'] = save
            keyboard = [[InlineKeyboardButton("🔙 Annulla", callback_data=f"mod_prod_{prod['id']}")]]
            await query.edit_message_text(
                f"🔢 **{title} di {escape_markdown(prod['nome'])}?**\n(Scrivi solo il numero)",
                reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
            return constants.INSERIMENTO_QUANTITA

        if action_type == "ren":
            prod = database.get_product_by_id(owner_id, parts[2])
            if not prod:
                await query.answer("Errore: Prodotto non trovato.", show_alert=True)
                return constants.MODIFICA_PRODOTTO
            await query.answer()
            context.user_data['rename_prod_id'] = prod['id']
            keyboard = [[InlineKeyboardButton("🔙 Annulla", callback_data=f"mod_prod_{prod['id']}")]]
            await query.edit_message_text(f"✏️ **Scrivi il nuovo nome di {escape_markdown(prod['nome'])}:**",
                                          reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
            return constants.RINOMINA_PRODOTTO

        if action_type == "move" and parts[2] == "start":
            prod_id = parts[3]
            await show_move_category_selection(query, context, prod_id)
            return constants.MODIFICA_PRODOTTO

        if action_type == "move" and parts[2] == "do":
            prod_id = parts[3]
            new_cat_id = parts[4]
            try:
                moved = database.update_product_category(owner_id, prod_id, new_cat_id)
            except database.DuplicateName:
                await query.answer(DUPLICATE_TEXT, show_alert=True)
                return constants.MODIFICA_PRODOTTO
            if not moved:
                await query.answer("Errore: Prodotto o categoria non trovati.", show_alert=True)
                return constants.MODIFICA_PRODOTTO
            await query.answer("✅ Prodotto spostato!")
            prod = database.get_product_by_id(owner_id, prod_id)
            context.user_data['current_mod_cat_id'] = new_cat_id
            context.user_data['current_mod_page'] = 0
            await show_control_panel(query, prod)
            return constants.MODIFICA_PRODOTTO

        target, action, prod_id = parts[1], parts[2], parts[3]
        prod = database.get_product_by_id(owner_id, prod_id)
        if not prod:
            await query.answer("Errore: Prodotto non trovato.", show_alert=True)
            return constants.MODIFICA_PRODOTTO

        if target == "stock":
            new_val = prod['quantita'] + 1 if action == "plus" else prod['quantita'] - 1
            new_val = min(max(new_val, 0), constants.MAX_QUANTITY)
            database.update_product_quantity(owner_id, prod_id, new_val)
            await query.answer(f"Quantità: {new_val:g}")
        elif target == "thr":
            new_val = prod['soglia_minima'] + 1 if action == "plus" else prod['soglia_minima'] - 1
            new_val = min(max(new_val, 0), constants.MAX_QUANTITY)
            database.update_product_threshold(owner_id, prod_id, new_val)
            await query.answer(f"Minimo: {new_val:g}")

        updated_prod = database.get_product_by_id(owner_id, prod_id)
        await show_control_panel(query, updated_prod)
        return constants.MODIFICA_PRODOTTO

    if data == "back_to_prod_list":
        cat_id = context.user_data.get('current_mod_cat_id')
        await list_products_for_category(query, context, cat_id)
        return constants.MODIFICA_PRODOTTO