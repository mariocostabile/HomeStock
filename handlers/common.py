from telegram import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes, ConversationHandler
import database
import utils

HELP_TEXT = """📖 Come funziona HomeStock

1️⃣ Crea una categoria, ad esempio "Frigo" o "Bagno".
2️⃣ Aggiungi i prodotti, con la quantità che hai e il minimo che vuoi tenere in casa.
3️⃣ Quando compri o finisci qualcosa, aggiorna la quantità da "Modifica / Aggiorna".

🟢 ne hai abbastanza
🟡 sei al minimo
🔴 da comprare

La lista della spesa si prepara da sola con i prodotti 🟡 e 🔴.

👥 In un gruppo l'inventario è di tutti i membri.

/start avvia il bot
/privacy quali dati vengono salvati"""

PRIVACY_TEXT = """🔒 I tuoi dati

Salvo solo quello che serve all'inventario:
• il numero di questa chat
• categorie, prodotti, quantità e minimi

I nomi di categorie e prodotti sono cifrati nel database. Non salvo il tuo nome, il tuo telefono o gli altri messaggi.

Chi gestisce il bot non guarda gli inventari. Tecnicamente potrebbe accedervi, solo per risolvere un problema.

/cancella_dati elimina tutto l'inventario di questa chat"""


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = f"Ciao {user.first_name}! 👋\nBenvenuto su HomeStock.\nCosa vuoi fare?"

    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=utils.get_main_menu_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=utils.get_main_menu_keyboard())
    return ConversationHandler.END


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(HELP_TEXT)


async def privacy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(PRIVACY_TEXT)


async def can_delete_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """In privato chiunque, sui propri dati. Nei gruppi solo gli amministratori"""
    chat, message = update.effective_chat, update.effective_message
    if chat.type == Chat.PRIVATE:
        return True
    # Un amministratore anonimo scrive a nome del gruppo
    if not update.callback_query and message.sender_chat == chat:
        return True
    return update.effective_user.id in [admin.user.id for admin in await context.bot.get_chat_administrators(chat.id)]


async def ask_delete_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message, owner_id = update.effective_message, update.effective_chat.id
    categories, products = len(database.get_categories(owner_id)), len(database.get_products(owner_id))

    if not await can_delete_all(update, context):
        await message.reply_text("⛔ Solo un amministratore del gruppo può eliminare tutto l'inventario.")
    elif not categories and not products:
        await message.reply_text("L'inventario è già vuoto.")
    else:
        await message.reply_text(
            f"🗑️ Eliminare tutto l'inventario?\n{categories} categorie e {products} prodotti. Non si può annullare.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Annulla", callback_data='main_menu')],
                [InlineKeyboardButton("🗑️ Sì, elimina tutto", callback_data='wipe_ok')]
            ]))
    return ConversationHandler.END


async def delete_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await can_delete_all(update, context):
        await query.answer("⛔ Solo un amministratore del gruppo può farlo.", show_alert=True)
        return ConversationHandler.END

    database.delete_all_data(update.effective_chat.id)
    await query.answer()
    await query.edit_message_text("🗑️ Inventario eliminato.", reply_markup=utils.get_main_menu_keyboard())
    return ConversationHandler.END


async def group_migrated(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Un gruppo diventato supergruppo cambia numero: l'inventario lo segue"""
    message = update.effective_message
    if message.migrate_to_chat_id:
        database.move_owner(message.chat_id, message.migrate_to_chat_id)
    else:
        database.move_owner(message.migrate_from_chat_id, message.chat_id)


async def unexpected_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Scrivi /start per avviare il bot, /help per sapere come funziona.")


async def expired_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer("Menu non più attivo, scrivi /start")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text("❌ Operazione annullata.",
                                                      reply_markup=utils.get_main_menu_keyboard())
    else:
        await update.message.reply_text("❌ Operazione annullata.", reply_markup=utils.get_main_menu_keyboard())
    return ConversationHandler.END