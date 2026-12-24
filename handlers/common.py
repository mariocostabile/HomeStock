from telegram import Update
from telegram.ext import ContextTypes, ConversationHandler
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

/start apre il menu
/cancel annulla l'operazione in corso"""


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


async def unexpected_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Scrivi /start per aprire il menu, /help per sapere come funziona.")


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