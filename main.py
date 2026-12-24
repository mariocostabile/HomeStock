import asyncio
import os
import logging
from telegram import Update
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler, ChatMemberHandler,
    ConversationHandler, MessageHandler, filters, ContextTypes
)
from telegram.error import NetworkError
from telegram.request import HTTPXRequest

import accounts
import config
import database
import constants
from handlers import common, categories, products, webapp

# 1. Configurazione Logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

# Zittiamo le librerie che "parlano" troppo
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Registra l'errore senza fermare il bot: se cade la rete, la libreria ritenta da sola."""
    # NetworkError comprende anche le richieste rifiutate da Telegram: basta il messaggio
    traceback = None if isinstance(context.error, NetworkError) else context.error
    logger.error(f"⚠️ Eccezione rilevata: {context.error}", exc_info=traceback)


async def start_web_requests(app):
    if config.WEB_URL:
        app.bot_data['web_requests'] = asyncio.create_task(webapp.serve_requests(app.bot))


async def stop_web_requests(app):
    if config.WEB_URL:
        app.bot_data['web_requests'].cancel()


if __name__ == '__main__':
    if not config.TOKEN:
        raise ValueError("ERRORE: Nessun Token trovato! Controlla il file .env")

    # Init Database
    database.init_db()
    accounts.init_db()

    # --- CONFIGURAZIONE RETE ---
    # Impostiamo i timeout per rendere il bot più tollerante alle reti mobili
    trequest = HTTPXRequest(
        connection_pool_size=8,
        read_timeout=30,
        write_timeout=30,
        connect_timeout=30,
        http_version='1.1'
    )

    # 2. Costruzione App
    app = (
        ApplicationBuilder()
        .token(config.TOKEN)
        .request(trequest)
        .post_init(start_web_requests)
        .post_stop(stop_web_requests)
        .build()
    )

    app.add_error_handler(global_error_handler)

    # Chiudono l'operazione in corso e funzionano anche fuori da una conversazione
    menu_handlers = [
        CommandHandler("start", common.start),
        CommandHandler("cancel", common.cancel),
        CommandHandler("cancella_dati", common.ask_delete_all),
        CallbackQueryHandler(common.delete_all, pattern='^wipe_ok$'),
        CallbackQueryHandler(common.start, pattern='^main_menu$'),
        CallbackQueryHandler(categories.menu_categorie, pattern='^menu_categorie$'),
        CallbackQueryHandler(products.menu_prodotti, pattern='^menu_prodotti$'),
        CallbackQueryHandler(products.show_full_inventory, pattern=r'^show_full_inventory(_\d+)?$'),
        CallbackQueryHandler(products.show_shopping_list, pattern=r'^show_shopping_list(_\d+)?$')
    ]

    # --- CONVERSATION UNICA ---
    # Una sola per categorie e prodotti: con due, il testo scritto per una poteva finire nell'altra
    conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(categories.ask_category_name, pattern='^add_cat$'),
            CallbackQueryHandler(categories.list_categories_for_edit, pattern='^edit_cat_list$'),
            CallbackQueryHandler(products.step_1_ask_category, pattern='^add_prod_start$'),
            CallbackQueryHandler(products.start_modify_flow, pattern='^mod_start$')
        ],
        states={
            # Categorie
            constants.INSERIMENTO_NOME_CATEGORIA: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, categories.save_category),
                CallbackQueryHandler(categories.menu_categorie, pattern='^back_to_cat_menu$')
            ],
            constants.SCELTA_DOPO_CATEGORIA: [
                CallbackQueryHandler(categories.ask_category_name, pattern='^add_cat$'),
                CallbackQueryHandler(categories.menu_categorie, pattern='^back_to_cat_menu$')
            ],
            constants.MODIFICA_CATEGORIA: [
                CallbackQueryHandler(categories.show_category_panel, pattern='^sel_edit_cat_'),
                CallbackQueryHandler(categories.menu_categorie, pattern='^back_to_cat_menu$'),
                CallbackQueryHandler(categories.list_categories_for_edit, pattern='^edit_cat_list$')
            ],
            constants.AZIONI_CATEGORIA: [
                CallbackQueryHandler(categories.handle_category_actions, pattern='^(act_cat_|edit_cat_list|back_to_cat_panel)')
            ],
            constants.RINOMINA_CATEGORIA: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, categories.save_renamed_category),
                CallbackQueryHandler(categories.handle_category_actions, pattern='^back_to_cat_panel$')
            ],
            # Prodotti
            constants.SCELTA_CATEGORIA_PRODOTTO: [
                CallbackQueryHandler(products.step_2_ask_name, pattern='^sel_cat_'),
                CallbackQueryHandler(products.menu_prodotti, pattern='^menu_prodotti$')
            ],
            constants.NOME_PRODOTTO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, products.step_3_ask_qty),
                CallbackQueryHandler(products.step_1_ask_category, pattern='^back_to_step_1$')
            ],
            constants.QUANTITA_PRODOTTO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, products.step_4_ask_threshold),
                CallbackQueryHandler(products.step_2_ask_name, pattern='^back_to_step_2$')
            ],
            constants.SOGLIA_PRODOTTO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, products.step_5_save_final),
                CallbackQueryHandler(products.step_3_ask_qty, pattern='^back_to_step_3$')
            ],
            constants.FINE_PRODOTTO: [
                CallbackQueryHandler(products.step_1_ask_category, pattern='^add_prod_start$'),
                CallbackQueryHandler(common.start, pattern='^main_menu$')
            ],
            constants.MODIFICA_PRODOTTO: [
                CallbackQueryHandler(products.manage_product_selection,
                                     pattern='^(mod_cat_|mod_prod_|act_|back_to_prod_list)'),
                CallbackQueryHandler(products.start_modify_flow, pattern='^mod_start$'),
                CallbackQueryHandler(products.menu_prodotti, pattern='^menu_prodotti$')
            ],
            constants.INSERIMENTO_QUANTITA: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, products.save_typed_quantity),
                CallbackQueryHandler(products.manage_product_selection, pattern='^mod_prod_')
            ],
            constants.RINOMINA_PRODOTTO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, products.save_renamed_product),
                CallbackQueryHandler(products.manage_product_selection, pattern='^mod_prod_')
            ]
        },
        fallbacks=[*menu_handlers, CallbackQueryHandler(common.cancel, pattern='^cancel_flow$')],
        allow_reentry=True,
        per_message=False
    )

    # Aggiunta Handlers
    app.add_handler(conv)
    app.add_handlers(menu_handlers)

    app.add_handler(CommandHandler("help", common.help_command))
    app.add_handler(CommandHandler("privacy", common.privacy))
    if config.WEB_URL:
        app.add_handler(CommandHandler("webapp", webapp.webapp))
        app.add_handler(ChatMemberHandler(webapp.member_changed, ChatMemberHandler.CHAT_MEMBER))
        app.add_handler(ChatMemberHandler(webapp.bot_changed, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, common.group_migrated))

    # Prints
    app.add_handler(CallbackQueryHandler(products.print_shopping_list_text, pattern='^print_shopping_list$'))
    app.add_handler(CallbackQueryHandler(products.print_full_inventory_text, pattern='^print_full_inventory$'))
    app.add_handler(CallbackQueryHandler(products.copy_for_whatsapp, pattern='^whatsapp_(shopping_list|full_inventory)$'))

    # Sempre per ultimi: rispondono a ciò che nessun altro ha gestito. Il testo solo in privato: nei gruppi si chiacchiera
    app.add_handler(CallbackQueryHandler(common.expired_button))
    app.add_handler(MessageHandler(filters.TEXT & filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE,
                                   common.unexpected_text))

    print("🚀 HomeStock è in esecuzione...")

    # 3. AVVIO CON GESTIONE CRASH
    # Il try/except cattura gli errori in fase di avvio iniziale.
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    except Exception as e:
        print(f"\n❌ ERRORE FATALE MAIN: {e}")
        # Uscita con errore: systemd (o start.sh) rilancia il bot
        os._exit(1)