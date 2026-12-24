import asyncio
import logging
import math
from html import escape

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError
from telegram.ext import ContextTypes, ConversationHandler
import accounts
import database
import constants
import utils

logger = logging.getLogger(__name__)


# --- MENU PRODOTTI ---
async def menu_prodotti(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    buttons = [
        InlineKeyboardButton("➕ Aggiungi Prodotto", callback_data='add_prod_start'),
        InlineKeyboardButton("✏️ Modifica / Aggiorna", callback_data='mod_start')
    ]
    markup = utils.create_smart_grid(buttons, back_button_data='main_menu')

    await query.edit_message_text("🛒 <b>Gestisci Prodotti</b>\nQui puoi aggiungere o modificare le scorte.",
                                  reply_markup=markup, parse_mode='HTML')
    return ConversationHandler.END


# --- VISUALIZZAZIONE ---

async def show_page(query, text, prefix, buttons):
    """Mostra la pagina indicata nel bottone: 'prefix' è la prima, 'prefix_1' la seconda e così via"""
    pages = utils.split_pages(text)
    page = min(int(query.data.removeprefix(prefix).strip("_") or 0), len(pages) - 1)
    markup = utils.create_smart_grid(buttons, back_button_data='main_menu',
                                     arrows=utils.create_arrows(prefix, page, len(pages)))
    await query.edit_message_text(pages[page], reply_markup=markup, parse_mode='HTML')


async def show_full_inventory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # MODIFICA: Chat ID
    owner_id = update.effective_chat.id
    products = database.get_products(owner_id)

    # shopping_list_mode=False (default) -> Inventario standard
    message_text = utils.format_inventory_message(products)

    buttons = utils.create_send_buttons(message_text, 'print_full_inventory', 'whatsapp_full_inventory') if products else []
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
        message_text = "🎉 <b>Ottimo! Hai tutto quello che ti serve.</b>"
        buttons = []
    else:
        # shopping_list_mode=True -> Divide Rossi e Gialli
        message_text = utils.format_inventory_message(products, shopping_list_mode=True)
        buttons = utils.create_send_buttons(message_text, 'print_shopping_list', 'whatsapp_shopping_list')

    await show_page(query, message_text, 'show_shopping_list', buttons)
    return ConversationHandler.END


# --- FUNZIONI DI STAMPA ---

async def send_list(bot, chat_id, shopping_list_mode):
    get = database.get_low_stock_products if shopping_list_mode else database.get_products
    message_text = utils.format_inventory_message(get(chat_id), shopping_list_mode)
    for page in utils.split_pages(message_text):
        await bot.send_message(chat_id=chat_id, text=page, parse_mode='HTML')


async def send_list_to_copy(bot, chat_id, shopping_list_mode):
    """Un bot può mettere negli appunti al massimo 256 caratteri: la lista va in un blocco che si copia con un tocco"""
    get = database.get_low_stock_products if shopping_list_mode else database.get_products
    message_text = utils.format_inventory_message(get(chat_id), shopping_list_mode)
    await bot.send_message(chat_id=chat_id, text="💬 La lista è troppo lunga per il link. Tocca il testo qui sotto per "
                                                 "copiarlo, poi incollalo tu su WhatsApp.")
    for page in utils.split_pages(message_text):
        text, _ = utils.whatsapp_message(page)
        await bot.send_message(chat_id=chat_id, text=f"<pre>{escape(text, quote=False)}</pre>", parse_mode='HTML')


async def send_list_and_menu(update, context, shopping_list_mode, send=send_list):
    query = update.callback_query
    chat_id = update.effective_chat.id
    await query.answer()
    await query.message.delete()
    await send(context.bot, chat_id, shopping_list_mode)
    await context.bot.send_message(chat_id=chat_id, text="Eccoci tornati al menu principale.",
                                   reply_markup=utils.get_main_menu_keyboard())


async def print_shopping_list_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_list_and_menu(update, context, shopping_list_mode=True)


async def print_full_inventory_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_list_and_menu(update, context, shopping_list_mode=False)


async def copy_for_whatsapp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_list_and_menu(update, context, update.callback_query.data == 'whatsapp_shopping_list', send_list_to_copy)


async def send_requested_lists(bot):
    """Invia le liste chieste dalla web app. In privato la chat ha lo stesso ID dell'utente"""
    while True:
        try:
            for user_id, name in accounts.take_requests():
                try:
                    await send_list(bot, user_id, name == "shopping")
                except TelegramError as e:
                    logger.error(f"Lista chiesta dalla web app non inviata: {e}")
        except Exception:
            logger.exception("Errore nelle liste chieste dalla web app")
        await asyncio.sleep(2)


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
        await query.edit_message_text("1️⃣ <b>Scegli la categoria:</b>", reply_markup=markup, parse_mode='HTML')
    return constants.SCELTA_CATEGORIA_PRODOTTO


async def step_2_ask_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data.startswith("sel_cat_"):
        context.user_data['temp_cat_id'] = query.data.split("_")[2]

    keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_1')]]
    await query.edit_message_text("2️⃣ <b>Come si chiama il prodotto?</b>", reply_markup=InlineKeyboardMarkup(keyboard),
                                  parse_mode='HTML')
    return constants.NOME_PRODOTTO


async def step_3_ask_qty(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        if await utils.reject_long_name(update.message, back_button_data='back_to_step_1'):
            return constants.NOME_PRODOTTO
        products = database.get_products_by_category(update.effective_chat.id, context.user_data['temp_cat_id'])
        if database.find_name(products, update.message.text):
            keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_1')]]
            await update.message.reply_text(f"⚠️ {database.DUPLICATE_PRODUCT} Scrivi un altro nome:",
                                            reply_markup=InlineKeyboardMarkup(keyboard))
            return constants.NOME_PRODOTTO
        context.user_data['temp_nome'] = update.message.text
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_2')]]
        await update.message.reply_text(
            f"Ok, <b>{escape(context.user_data['temp_nome'])}</b>.\n3️⃣ <b>Quantità attuale?</b>\n(Scrivi solo il numero)",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
    elif update.callback_query:
        query = update.callback_query
        await query.answer()
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_2')]]
        await query.edit_message_text(
            f"Ok, <b>{escape(context.user_data['temp_nome'])}</b>.\n3️⃣ <b>Quantità attuale?</b>\n(Scrivi solo il numero)",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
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
                f"⚠️ <b>Devi inserire un numero intero, da 0 a {constants.MAX_QUANTITY}!</b>\n(Es: 1, 5, 10)\n\nRiprova o torna indietro:",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode='HTML'
            )
            # Rimaniamo nello stato QUANTITA_PRODOTTO finché non inserisce giusto o torna indietro
            return constants.QUANTITA_PRODOTTO

        # Se è andato tutto bene, procediamo a chiedere la soglia
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_3')]]
        await update.message.reply_text("4️⃣ <b>Minimo da tenere in casa?</b>\n(Da questo numero in giù finisce nella lista della spesa)",
                                        reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')

    # Caso callback (Tasto Indietro premuto dallo step successivo)
    elif update.callback_query:
        query = update.callback_query
        await query.answer()
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_3')]]
        await query.edit_message_text("4️⃣ <b>Minimo da tenere in casa?</b>", reply_markup=InlineKeyboardMarkup(keyboard),
                                      parse_mode='HTML')

    return constants.SOGLIA_PRODOTTO


async def step_5_save_final(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        input_soglia = utils.parse_quantity(update.message.text)
    except ValueError:
        # ERRORE: Non è un numero. Aggiungiamo il tasto indietro!
        keyboard = [[InlineKeyboardButton("🔙 Indietro", callback_data='back_to_step_3')]]
        await update.message.reply_text(
            f"⚠️ <b>Devi inserire un numero intero, da 0 a {constants.MAX_QUANTITY}!</b>\nRiprova o torna indietro:",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode='HTML'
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
    except database.Refused as e:
        await update.message.reply_text(f"⚠️ {e}", reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END
    if not added:
        await update.message.reply_text("⚠️ Categoria non trovata, prodotto non aggiunto.",
                                        reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    # --- Visualizzazione Pulita (No decimali se intero) ---
    real_qty = int(qty) if qty.is_integer() else qty
    real_soglia = int(input_soglia) if input_soglia.is_integer() else input_soglia

    msg = f"✅ <b>{escape(context.user_data['temp_nome'])}</b> aggiunto!\n(Quantità: {real_qty} | Minimo: {real_soglia})"

    keyboard = [[InlineKeyboardButton("➕ Altro", callback_data='add_prod_start')],
                [InlineKeyboardButton("🏠 Menu", callback_data='main_menu')]]

    await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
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
    text = f"<b>{title}</b>" if products else f"{title}\n\n<i>Vuoto</i>"
    await query.edit_message_text(text, reply_markup=markup, parse_mode='HTML')


async def show_move_category_selection(query, context, prod_id):
    # MODIFICA: Chat ID
    owner_id = query.message.chat_id
    prod = database.get_product_by_id(owner_id, prod_id)
    categorie = [cat for cat in database.get_categories(owner_id) if not prod or cat['id'] != prod['categoria_id']]

    if not categorie:
        await query.answer("Non ci sono altre categorie: creane prima una.", show_alert=True)
        return

    buttons = []
    for cat in categorie:
        buttons.append(InlineKeyboardButton(f"📂 {cat['nome']}", callback_data=f"act_move_do_{prod_id}_{cat['id']}"))

    markup = utils.create_smart_grid(buttons, back_button_data=f"mod_prod_{prod_id}")

    await query.edit_message_text("📍 <b>Dove vuoi spostare questo prodotto?</b>", reply_markup=markup,
                                  parse_mode='HTML')


def build_control_panel(prod):
    qty = prod['quantita']
    soglia = prod['soglia_minima']
    qty_str = f"{int(qty)}" if qty.is_integer() else f"{qty}"
    soglia_str = f"{int(soglia)}" if soglia.is_integer() else f"{soglia}"

    cat_name = "⚠️ Senza Categoria"
    if prod['categoria_id']:
        cat_info = database.get_category_by_id(prod['owner_id'], prod['categoria_id'])
        if cat_info: cat_name = cat_info['nome']

    text = (
        f"✏️ <b>Gestione: {escape(prod['nome'])}</b>\n"
        f"📂 Categoria: {escape(cat_name)}\n"
        f"----------------------------\n"
        f"📦 Quantità: <b>{qty_str}</b>\n"
        f"⚠️ Minimo: <b>{soglia_str}</b>\n"
        f"Stato: {utils.product_state(prod)}\n"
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
        await query.edit_message_text(text, reply_markup=markup, parse_mode='HTML')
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
            f"⚠️ <b>Devi inserire un numero intero, da 0 a {constants.MAX_QUANTITY}!</b>\n(Es: 1, 5, 10)\n\nRiprova o annulla:",
            reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
        return constants.INSERIMENTO_QUANTITA

    context.user_data['qty_save'](owner_id, prod_id, new_val)
    prod = database.get_product_by_id(owner_id, prod_id)
    if not prod:
        await update.message.reply_text("⚠️ Prodotto non trovato.", reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    text, markup = build_control_panel(prod)
    await update.message.reply_text(text, reply_markup=markup, parse_mode='HTML')
    return constants.MODIFICA_PRODOTTO


async def save_renamed_product(update: Update, context: ContextTypes.DEFAULT_TYPE):
    owner_id = update.effective_chat.id
    prod_id = context.user_data['rename_prod_id']
    if await utils.reject_long_name(update.message, back_button_data=f"mod_prod_{prod_id}"):
        return constants.RINOMINA_PRODOTTO
    try:
        renamed = database.rename_product(owner_id, prod_id, update.message.text)
    except database.Refused as e:
        keyboard = [[InlineKeyboardButton("🔙 Annulla", callback_data=f"mod_prod_{prod_id}")]]
        await update.message.reply_text(f"⚠️ {e} Scrivi un altro nome:",
                                        reply_markup=InlineKeyboardMarkup(keyboard))
        return constants.RINOMINA_PRODOTTO
    if not renamed:
        await update.message.reply_text("⚠️ Prodotto non trovato.", reply_markup=utils.get_main_menu_keyboard())
        return ConversationHandler.END

    text, markup = build_control_panel(database.get_product_by_id(owner_id, prod_id))
    await update.message.reply_text(text, reply_markup=markup, parse_mode='HTML')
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

    await query.edit_message_text("✏️ <b>Scegli la categoria del prodotto:</b>", reply_markup=markup,
                                  parse_mode='HTML')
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
            await query.edit_message_text(f"🗑️ <b>Eliminare {escape(prod['nome'])}?</b>",
                                          reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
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
                f"🔢 <b>{title} di {escape(prod['nome'])}?</b>\n(Scrivi solo il numero)",
                reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
            return constants.INSERIMENTO_QUANTITA

        if action_type == "ren":
            prod = database.get_product_by_id(owner_id, parts[2])
            if not prod:
                await query.answer("Errore: Prodotto non trovato.", show_alert=True)
                return constants.MODIFICA_PRODOTTO
            await query.answer()
            context.user_data['rename_prod_id'] = prod['id']
            keyboard = [[InlineKeyboardButton("🔙 Annulla", callback_data=f"mod_prod_{prod['id']}")]]
            await query.edit_message_text(f"✏️ <b>Scrivi il nuovo nome di {escape(prod['nome'])}:</b>",
                                          reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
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
            except database.Refused as e:
                await query.answer(f"⚠️ {e}", show_alert=True)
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
        column = "quantita" if target == "stock" else "soglia_minima"
        if not database.step_product(owner_id, prod_id, column, 1 if action == "plus" else -1):
            await query.answer("Errore: Prodotto non trovato.", show_alert=True)
            return constants.MODIFICA_PRODOTTO

        updated_prod = database.get_product_by_id(owner_id, prod_id)
        await query.answer(f"{'Quantità' if target == 'stock' else 'Minimo'}: {updated_prod[column]:g}")
        await show_control_panel(query, updated_prod)
        return constants.MODIFICA_PRODOTTO

    if data == "back_to_prod_list":
        cat_id = context.user_data.get('current_mod_cat_id')
        await list_products_for_category(query, context, cat_id)
        return constants.MODIFICA_PRODOTTO