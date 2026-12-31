"""Prova il bot intero senza rete e con un database temporaneo: python -m unittest"""
import asyncio
import datetime
import json
import os
import re
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

os.environ["TELEGRAM_TOKEN"] = "1:finto"
os.environ["HOMESTOCK_KEY"] = "ab" * 64
os.environ["HOMESTOCK_WEB_URL"] = "https://bots.example.ts.net/homestock/"

from telegram import CallbackQuery, Chat, ChatMemberLeft, ChatMemberMember, ChatMemberUpdated, Message, MessageEntity, Update, User
from telegram.ext import Application
from telegram.request import BaseRequest

import accounts
import constants
import crypto
import database
import utils
from handlers import webapp

USER = User(1, "Test", False)
CHAT = Chat(1, "private")


class FakeTelegram(BaseRequest):
    """Risponde al posto di Telegram e registra le chiamate del bot."""
    calls = []
    edit_error = None
    admins = []
    members = {}
    blocked_by = None
    slow = None  # (chat, evento): i messaggi a quella chat aspettano l'evento

    def __init__(self, **kwargs):
        pass

    read_timeout = 1

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kwargs):
        name = url.rsplit("/", 1)[1]
        params = request_data.parameters if request_data else {}
        self.calls.append((name, params))
        if self.slow and params.get("chat_id") == self.slow[0]:
            await self.slow[1].wait()
        if "text" in params:  # Telegram rifiuta i messaggi con HTML non valido e mostra i tag di quelli senza HTML
            tags = re.findall(r"<(b|i|pre)>[^<>]*</\1>", params["text"])
            clean = re.sub(r"</?(b|i|pre)>", "", params["text"])
            valid = params.get("parse_mode") == "HTML" and len(tags) * 2 == len(re.findall(r"</?\w+>", params["text"]))
            assert "<" not in clean and (valid or not tags) and "**" not in clean, params["text"]
        if name == "editMessageText" and self.edit_error:
            return 400, json.dumps({"ok": False, "description": self.edit_error}).encode()
        if self.blocked_by and params.get("chat_id") == self.blocked_by:
            return 403, json.dumps({"ok": False, "description": "Forbidden: bot was blocked by the user"}).encode()
        if name == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "Bot", "username": "bot"}
        elif name in ("editMessageText", "sendMessage"):
            result = {"message_id": 1, "date": 0, "chat": {"id": 1, "type": "private"}, "text": "x"}
        elif name == "getChatMember":
            status = self.members.get(params["user_id"])
            if status is None:
                return 400, json.dumps({"ok": False, "description": "Bad Request: user not found"}).encode()
            result = {"status": status, "user": {"id": params["user_id"], "is_bot": False, "first_name": "X"},
                      **dict.fromkeys(("can_be_edited", "is_anonymous", "can_manage_chat", "can_delete_messages",
                                       "can_manage_video_chats", "can_restrict_members", "can_promote_members",
                                       "can_change_info", "can_invite_users", "can_post_stories", "can_edit_stories",
                                       "can_delete_stories"), False)}
            if status == "kicked":
                result = {"status": status, "user": result["user"], "until_date": 0}
        elif name == "getChatAdministrators":
            result = [{"status": "administrator", "user": {"id": i, "is_bot": False, "first_name": "Admin"},
                       **dict.fromkeys(("can_be_edited", "is_anonymous", "can_manage_chat", "can_delete_messages",
                                        "can_manage_video_chats", "can_restrict_members", "can_promote_members",
                                        "can_change_info", "can_invite_users", "can_post_stories", "can_edit_stories",
                                        "can_delete_stories"), False)} for i in self.admins]
        else:
            result = True
        return 200, json.dumps({"ok": True, "result": result}).encode()


class BotTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        captured = []
        self.exit = mock.Mock()
        for patch in (
            mock.patch.object(database, "DB_NAME", os.path.join(folder.name, "test.db")),
            mock.patch("telegram.request.HTTPXRequest", FakeTelegram),
            mock.patch.object(Application, "run_polling", lambda app, **kwargs: captured.append(app)),
            mock.patch("os._exit", self.exit),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        FakeTelegram.calls = []
        FakeTelegram.edit_error = None
        FakeTelegram.admins = []
        FakeTelegram.members = {}
        FakeTelegram.blocked_by = None
        FakeTelegram.slow = None

        runpy.run_path(str(Path(__file__).with_name("main.py")), run_name="__main__")
        self.app = captured[0]
        await self.app.initialize()
        self.addAsyncCleanup(self.app.shutdown)

        database.add_category(1, "Cucina")
        database.add_product(1, 1, "Latte", 2, 1)

    async def send(self, update):
        FakeTelegram.calls.clear()
        await self.app.process_update(update)

    async def tap(self, data, user=USER, chat=CHAT):
        message = Message(1, datetime.datetime.now(), chat, from_user=user, text="x")
        query = CallbackQuery("1", user, "1", data=data, message=message)
        query.set_bot(self.app.bot)
        message.set_bot(self.app.bot)
        await self.send(Update(1, callback_query=query))

    async def write(self, text, user=USER, chat=CHAT, **extra):
        entities = [MessageEntity("bot_command", 0, len(text))] if text.startswith("/") else []
        message = Message(1, datetime.datetime.now(), chat, from_user=user, text=text, entities=entities,
                          **extra)
        message.set_bot(self.app.bot)
        await self.send(Update(1, message=message))

    def shown(self):
        return "\n".join(p["text"] for _, p in FakeTelegram.calls if p.get("text"))

    def buttons(self):
        markup = next(p["reply_markup"] for _, p in FakeTelegram.calls if "reply_markup" in p)
        markup = json.loads(markup) if isinstance(markup, str) else markup
        return [button.get("callback_data") or button["url"] for row in markup["inline_keyboard"] for button in row]

    # 1. Errori innocui e nomi con caratteri Markdown

    async def test_rejected_edit_does_not_stop_the_bot(self):
        FakeTelegram.edit_error = "Bad Request: message is not modified"
        with self.assertLogs(level="ERROR"):
            await self.tap("menu_prodotti")
        self.exit.assert_not_called()

    async def test_special_characters_in_names_are_escaped(self):
        name = "<b>a_b*c & d"
        escaped = "&lt;b&gt;a_b*c &amp; d"

        await self.tap("add_cat")
        await self.write(name)
        self.assertIn(escaped, self.shown())
        await self.tap("back_to_cat_menu")
        self.assertIn(escaped, self.shown())
        await self.tap("edit_cat_list")
        await self.tap("sel_edit_cat_2")
        self.assertIn(escaped, self.shown())
        await self.tap("act_cat_delete")
        self.assertIn(escaped, self.shown())
        await self.tap("back_to_cat_panel")
        await self.tap("act_cat_rename")
        await self.write(name + "2")
        self.assertIn(escaped + "2", self.shown())

        await self.tap("add_prod_start")
        await self.tap("sel_cat_2")
        await self.write(name)
        self.assertIn(escaped, self.shown())
        await self.write("0")
        await self.tap("back_to_step_3")
        self.assertIn(escaped, self.shown())
        await self.write("0")
        await self.write("1")
        self.assertIn(escaped, self.shown())
        await self.tap("show_full_inventory")
        self.assertEqual(self.shown().count(escaped), 2)
        await self.tap("show_shopping_list")
        self.assertIn(escaped, self.shown())
        database.update_product_quantity(1, 2, 1)
        await self.tap("show_shopping_list")
        self.assertIn(escaped, self.shown())
        await self.tap("mod_start")
        await self.tap("mod_prod_2")
        self.assertEqual(self.shown().count(escaped), 2)
        await self.tap("act_del_2")
        self.assertIn(escaped, self.shown())

    # 2. Bottoni morti

    async def test_start_closes_any_open_operation(self):
        for opening in (["add_prod_start", "sel_cat_1"], ["mod_start"], ["add_cat"],
                        ["edit_cat_list", "sel_edit_cat_1"]):
            for button in ("add_prod_start", "mod_start", "add_cat", "edit_cat_list"):
                with self.subTest(opening=opening, button=button):
                    for data in opening:
                        await self.tap(data)
                    await self.write("/start")
                    await self.write("testo qualsiasi")
                    self.assertIn("Scrivi /start", self.shown())
                    await self.tap(button)
                    self.assertIn("editMessageText", [name for name, _ in FakeTelegram.calls])
                    await self.write("/cancel")

    async def test_menu_buttons_close_the_open_operation(self):
        for button in ("main_menu", "menu_prodotti", "menu_categorie", "show_full_inventory", "show_shopping_list"):
            with self.subTest(button=button):
                await self.tap("add_cat")
                await self.tap(button)
                await self.write("testo qualsiasi")
                self.assertEqual(len(database.get_categories(1)), 1)

    async def test_product_name_is_not_saved_as_category(self):
        await self.tap("add_cat")
        await self.tap("add_prod_start")
        await self.tap("sel_cat_1")
        await self.write("Pane")
        self.assertEqual(len(database.get_categories(1)), 1)
        self.assertIn("Quantità attuale", self.shown())

    async def test_expired_button_answers(self):
        await self.tap("act_stock_plus_1")
        self.assertIn("/start", self.shown())
        self.assertEqual(database.get_product_by_id(1, 1)["quantita"], 2)

    # 3. Numeri

    def test_parse_quantity(self):
        for text, value in (("0", 0), ("3", 3), (" 12 ", 12), ("9999", 9999)):
            self.assertEqual(utils.parse_quantity(text), value)
        for text in ("2,5", "2.5", "1.000", "-3", "nan", "inf", "1e999", "9" * 400, "10000", "", "due"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                utils.parse_quantity(text)

    async def test_add_product_asks_again_after_a_bad_number(self):
        await self.tap("add_prod_start")
        await self.tap("sel_cat_1")
        await self.write("Pane")
        await self.write("1,5")
        self.assertIn("numero intero", self.shown())
        await self.write("3")
        await self.write("0.5")
        self.assertIn("numero intero", self.shown())
        await self.write("1")
        product = database.get_product_by_id(1, 2)
        self.assertEqual((product["quantita"], product["soglia_minima"]), (3, 1))

    # 4. Conferma prima di eliminare

    async def test_delete_product_needs_confirmation(self):
        await self.tap("mod_start")
        await self.tap("mod_prod_1")
        await self.tap("act_del_1")
        self.assertIn("Latte", self.shown())
        self.assertIsNotNone(database.get_product_by_id(1, 1))
        cancel, confirm = self.buttons()

        await self.tap(cancel)
        self.assertIn("Gestione: Latte", self.shown())
        self.assertIsNotNone(database.get_product_by_id(1, 1))

        await self.tap("act_del_1")
        await self.tap(confirm)
        self.assertIsNone(database.get_product_by_id(1, 1))

    async def test_delete_category_needs_confirmation(self):
        await self.tap("edit_cat_list")
        await self.tap("sel_edit_cat_1")
        await self.tap("act_cat_delete")
        self.assertIn("Cucina", self.shown())
        self.assertIn("Senza Categoria", self.shown())
        self.assertIsNotNone(database.get_category_by_id(1, 1))
        cancel, confirm = self.buttons()

        await self.tap(cancel)
        self.assertIn("Modifica: Cucina", self.shown())
        self.assertIsNotNone(database.get_category_by_id(1, 1))

        await self.tap("act_cat_delete")
        await self.tap(confirm)
        self.assertIsNone(database.get_category_by_id(1, 1))
        self.assertIsNone(database.get_product_by_id(1, 1)["categoria_id"])

    # Quantità scritta da tastiera

    async def test_type_quantity(self):
        await self.tap("mod_start")
        await self.tap("mod_prod_1")
        self.assertIn("act_qty_1", self.buttons())
        await self.tap("act_qty_1")
        self.assertIn("Latte", self.shown())
        await self.write("2,5")
        self.assertIn("numero intero", self.shown())
        self.assertEqual(database.get_product_by_id(1, 1)["quantita"], 2)
        await self.write("12")
        self.assertIn("Quantità: <b>12</b>", self.shown())
        self.assertEqual(database.get_product_by_id(1, 1)["quantita"], 12)

        await self.tap("act_stock_plus_1")
        self.assertEqual(database.get_product_by_id(1, 1)["quantita"], 13)

    async def test_cancel_typed_quantity(self):
        await self.tap("mod_start")
        await self.tap("mod_prod_1")
        await self.tap("act_qty_1")
        self.assertEqual(self.buttons(), ["mod_prod_1"])
        await self.tap("mod_prod_1")
        self.assertIn("Gestione: Latte", self.shown())
        await self.write("9")
        self.assertEqual(database.get_product_by_id(1, 1)["quantita"], 2)

    async def test_typed_quantity_for_a_deleted_product(self):
        await self.tap("mod_start")
        await self.tap("mod_prod_1")
        await self.tap("act_qty_1")
        database.delete_product(1, 1)
        await self.write("9")
        self.assertIn("non trovato", self.shown())

    async def test_type_minimum(self):
        await self.tap("mod_start")
        await self.tap("mod_prod_1")
        self.assertIn("act_min_1", self.buttons())
        await self.tap("act_min_1")
        self.assertIn("Minimo di Latte", self.shown())
        await self.write("10000")
        self.assertIn("da 0 a 9999", self.shown())
        await self.write("5")
        self.assertIn("Minimo: <b>5</b>", self.shown())
        product = database.get_product_by_id(1, 1)
        self.assertEqual((product["quantita"], product["soglia_minima"]), (2, 5))

    async def test_plus_and_minus_stay_within_the_limits(self):
        await self.tap("mod_start")
        await self.tap("mod_prod_1")
        await self.tap("act_stock_plus_1")
        self.assertIn("Quantità: 3", [p.get("text") for _, p in FakeTelegram.calls])
        await self.tap("act_thr_minus_1")
        self.assertIn("Minimo: 0", [p.get("text") for _, p in FakeTelegram.calls])
        await self.tap("act_thr_minus_1")
        database.update_product_quantity(1, 1, 9999)
        await self.tap("act_stock_plus_1")
        product = database.get_product_by_id(1, 1)
        self.assertEqual((product["quantita"], product["soglia_minima"]), (9999, 0))

    # Nomi

    async def test_rename_product(self):
        database.add_product(1, 1, "Pane", 1, 1)
        await self.tap("mod_start")
        await self.tap("mod_prod_1")
        self.assertIn("act_ren_1", self.buttons())
        await self.tap("act_ren_1")
        self.assertEqual(self.buttons(), ["mod_prod_1"])
        await self.write("b" * 51)
        self.assertIn("massimo 50 lettere", self.shown())
        await self.write("pane")
        self.assertIn("già", self.shown())
        self.assertEqual(self.buttons(), ["mod_prod_1"])
        await self.write("latte")  # cambiare solo le maiuscole si può
        await self.tap("act_ren_1")
        await self.write("Latte_intero")
        self.assertIn("Gestione: Latte_intero", self.shown())
        product = database.get_product_by_id(1, 1)
        self.assertEqual((product["nome"], product["quantita"], product["categoria_id"]), ("Latte_intero", 2, 1))
        self.assertNotIn(b"Latte_intero", self.raw_database())

        await self.tap("act_ren_1")
        database.delete_product(1, 1)
        await self.write("Burro")
        self.assertIn("non trovato", self.shown())

    async def test_names_are_stored_without_extra_spaces(self):
        database.add_category(1, " Bagno\n piccolo ")
        database.add_product(1, 2, "Carta  igienica", 1, 1)
        database.rename_product(1, 1, " Latte   intero")
        database.update_category_name(1, 1, "Cucina \n")
        self.assertEqual([(p["nome_categoria"], p["nome"]) for p in database.get_products(1)],
                         [("Bagno piccolo", "Carta igienica"), ("Cucina", "Latte intero")])

    def test_order_ignores_case(self):
        for name in ("bagno", "Dispensa"):
            database.add_category(1, name)
        for name in ("burro", "Pane"):
            database.add_product(1, 1, name, 1, 1)
        self.assertEqual([c["nome"] for c in database.get_categories(1)], ["bagno", "Cucina", "Dispensa"])
        for products in (database.get_products(1), database.get_products_by_category(1, 1)):
            self.assertEqual([p["nome"] for p in products], ["burro", "Latte", "Pane"])

    async def test_same_words_everywhere(self):
        await self.tap("mod_start")
        for quantity, state, title in ((0, "🔴 Da comprare", "🔴 <b>Da comprare</b>"), (1, "🟡 Al minimo", "🟡 <b>Al minimo</b>"),
                                       (2, "🟢 Ne hai abbastanza", "")):
            database.update_product_quantity(1, 1, quantity)
            await self.tap("mod_prod_1")
            self.assertIn(state, self.shown())
            await self.tap("show_shopping_list")
            self.assertIn(title, self.shown())
            await self.tap("mod_start")
        database.delete_category(1, 1)
        await self.tap("mod_prod_1")
        self.assertIn("Senza Categoria", self.shown())

    async def test_move_offers_only_other_categories(self):
        await self.tap("mod_start")
        await self.tap("act_move_start_1")
        self.assertIn("altre categorie", self.shown())
        database.add_category(1, "Bagno")
        await self.tap("act_move_start_1")
        self.assertEqual(self.buttons(), ["act_move_do_1_2", "mod_prod_1"])

    async def test_rename_a_deleted_category(self):
        await self.tap("edit_cat_list")
        await self.tap("sel_edit_cat_1")
        await self.tap("act_cat_rename")
        database.add_category(1, "Bagno")
        database.delete_category(1, 1)
        await self.write("Cantina")
        self.assertIn("non trovata", self.shown())
        self.assertNotIn("completata", self.shown())

    async def test_same_product_twice_in_a_category(self):
        await self.tap("add_prod_start")
        await self.tap("sel_cat_1")
        await self.write("LATTE")
        self.assertIn("già", self.shown())
        for text in ("Pane", "1", "1"):
            await self.write(text)
        self.assertEqual([p["nome"] for p in database.get_products(1)], ["Latte", "Pane"])

        # In un'altra categoria si può, ma poi non si possono riunire
        database.add_category(1, "Cantina")
        self.assertTrue(database.add_product(1, 2, "Latte", 1, 1))
        await self.tap("mod_start")
        await self.tap("act_move_do_3_1")
        self.assertIn("già", self.shown())
        self.assertEqual(database.get_product_by_id(1, 3)["categoria_id"], 2)

    async def test_product_added_by_someone_else_meanwhile(self):
        await self.tap("add_prod_start")
        await self.tap("sel_cat_1")
        await self.write("Pane")
        database.add_product(1, 1, "pane", 5, 5)
        await self.write("1")
        await self.write("1")
        self.assertIn("già", self.shown())
        self.assertEqual(len(database.get_products(1)), 2)

    async def test_category_names_ignore_case_and_spaces(self):
        self.assertFalse(database.add_category(1, " cucina "))
        self.assertTrue(database.add_category(1, "Bagno"))
        self.assertTrue(database.update_category_name(1, 2, "BAGNO"))
        await self.tap("edit_cat_list")
        await self.tap("sel_edit_cat_2")
        await self.tap("act_cat_rename")
        await self.write("cucina")
        self.assertIn("Esiste già", self.shown())
        self.assertEqual(self.buttons(), ["back_to_cat_panel"])
        await self.tap("back_to_cat_panel")
        self.assertIn("Modifica: BAGNO", self.shown())

    # Liste da inviare

    async def test_same_title_on_screen_and_in_chat(self):
        database.update_product_quantity(1, 1, 0)
        for view, send, title in (("show_shopping_list", "print_shopping_list", "Lista della Spesa"),
                                  ("show_full_inventory", "print_full_inventory", "Inventario Completo")):
            for button in (view, send):
                with self.subTest(button=button):
                    await self.tap(button)
                    self.assertIn(title, self.shown())
                    self.assertIn("🔴 <b>Latte</b>: 0 (Min: 1)", self.shown())

    async def test_whatsapp_button_carries_the_list(self):
        database.add_product(1, 1, "a_b*c & d", 0, 1)
        for view in ("show_shopping_list", "show_full_inventory"):
            with self.subTest(view=view):
                await self.tap(view)
                url = next(b for b in self.buttons() if "api.whatsapp.com" in b)
                self.assertEqual(urlsplit(url)[:3], ("https", "api.whatsapp.com", "/send"))
                text = parse_qs(urlsplit(url).query)["text"][0]
                self.assertIn("🔴 *a_b*c & d*: 0 (Min: 1)", text)

    async def test_long_lists_are_copied_by_hand_to_whatsapp(self):
        self.fill(100, quantity=0)
        database.add_product(1, 1, "a_b*c & d", 0, 1)
        for view, button in (("show_shopping_list", "whatsapp_shopping_list"),
                             ("show_full_inventory", "whatsapp_full_inventory")):
            with self.subTest(view=view):
                await self.tap(view)
                self.assertEqual(self.buttons()[:2], [button.replace("whatsapp", "print"), button])
                await self.tap(button)
                sent = [p["text"] for name, p in FakeTelegram.calls if name == "sendMessage"]
                self.assertIn("troppo lunga", sent[0])
                self.assertIn("menu principale", sent[-1])
                blocks = sent[1:-1]
                for block in blocks:  # un tocco copia tutto il blocco
                    self.assertRegex(block, r"\A<pre>[^<>]+</pre>\Z")
                    self.assertLessEqual(len(block), 4096)
                self.assertEqual("".join(blocks).count("Prodotto "), 100)
                self.assertIn("🔴 *a_b*c &amp; d*: 0 (Min: 1)", "".join(blocks))

    async def test_empty_lists_cannot_be_sent(self):
        database.delete_product(1, 1)
        for view in ("show_shopping_list", "show_full_inventory"):
            await self.tap(view)
            self.assertEqual(self.buttons(), ["main_menu"])

    # Ogni chat vede e modifica solo il proprio inventario

    async def test_another_chat_cannot_reach_products_or_categories(self):
        intruder = {"user": User(2, "Altro", False), "chat": Chat(2, "private")}
        database.add_category(2, "Bagno")
        database.add_product(2, 2, "Sapone", 1, 1)
        before = database.get_products(1) + database.get_categories(1)

        for data in ("mod_prod_1", "act_stock_plus_1", "act_stock_minus_1", "act_thr_plus_1", "act_qty_1",
                     "act_min_1", "act_ren_1",
                     "act_del_1", "act_delok_1", "act_move_do_1_2", "mod_cat_1"):
            with self.subTest(data=data):
                await self.tap("mod_start", **intruder)
                await self.tap(data, **intruder)
                self.assertTrue(FakeTelegram.calls)
                self.assertNotIn("Latte", self.shown() + str(FakeTelegram.calls))
        for data in ("sel_edit_cat_1", "act_cat_delok_1"):
            with self.subTest(data=data):
                await self.tap("edit_cat_list", **intruder)
                await self.tap("sel_edit_cat_2", **intruder)
                if data.startswith("sel_"):
                    await self.tap("edit_cat_list", **intruder)
                await self.tap(data, **intruder)
                self.assertNotIn("Cucina", self.shown() + str(FakeTelegram.calls))

        # Né può mettere i propri prodotti nella categoria di un altro
        await self.tap("mod_start", **intruder)
        await self.tap("act_move_do_2_1", **intruder)
        self.assertEqual(database.get_product_by_id(2, 2)["categoria_id"], 2)
        await self.tap("add_prod_start", **intruder)
        await self.tap("sel_cat_1", **intruder)
        for text in ("Intruso", "1", "1"):
            await self.write(text, **intruder)
        self.assertIn("Categoria non trovata", self.shown())

        self.assertEqual(database.get_products(1) + database.get_categories(1), before)

    def test_database_checks_the_owner(self):
        self.assertIsNone(database.get_product_by_id(2, 1))
        self.assertIsNone(database.get_category_by_id(2, 1))
        self.assertEqual(database.get_products_by_category(2, 1), [])
        self.assertEqual(database.count_products_in_category(2, 1), 0)
        database.update_product_quantity(2, 1, 99)
        database.update_product_threshold(2, 1, 99)
        with self.assertRaises(database.Refused):
            database.update_category_name(2, 1, "Rubata")
        self.assertFalse(database.rename_product(2, 1, "Rubato"))
        database.delete_category(2, 1)
        database.delete_product(2, 1)
        product = database.get_product_by_id(1, 1)
        self.assertEqual((product["nome"], product["quantita"], product["soglia_minima"], product["categoria_id"]),
                         ("Latte", 2, 1, 1))
        self.assertEqual(database.get_category_by_id(1, 1)["nome"], "Cucina")

    async def test_group_members_share_the_inventory(self):
        group = Chat(-100, "supergroup")
        anna, luca = User(10, "Anna", False), User(11, "Luca", False)
        await self.tap("add_cat", anna, group)
        await self.write("Frigo", anna, group)
        await self.tap("add_prod_start", anna, group)
        await self.tap("sel_cat_2", anna, group)
        for text in ("Uova", "6", "2"):
            await self.write(text, anna, group)

        await self.tap("show_full_inventory", luca, group)
        self.assertIn("Uova", self.shown())
        self.assertNotIn("Latte", self.shown())
        await self.tap("mod_start", luca, group)
        await self.tap("mod_prod_2", luca, group)
        await self.tap("act_stock_minus_2", luca, group)
        self.assertEqual(database.get_product_by_id(-100, 2)["quantita"], 5)
        await self.tap("act_move_do_2_2", luca, group)
        self.assertIn("Gestione: Uova", self.shown())
        await self.tap("act_delok_2", luca, group)
        self.assertEqual(database.get_products(-100), [])
        self.assertEqual(len(database.get_products(1)), 1)

    # Primo utilizzo

    async def test_first_product_leads_to_the_first_category(self):
        new = {"user": User(5, "Nuovo", False), "chat": Chat(5, "private")}
        await self.write("/start", **new)
        await self.tap("add_prod_start", **new)
        self.assertIn("crea una categoria", self.shown())
        self.assertEqual(self.buttons(), ["add_cat", "main_menu"])
        await self.tap("add_cat", **new)
        await self.write("Frigo", **new)
        self.assertEqual(len(database.get_categories(5)), 1)

    async def test_help_keeps_the_open_operation(self):
        await self.tap("add_cat")
        await self.write("/help")
        self.assertIn("Come funziona", self.shown())
        await self.write("Bagno")
        self.assertEqual(len(database.get_categories(1)), 2)

    async def test_unexpected_text_is_answered_only_in_private(self):
        for text in ("ciao", "/sconosciuto"):
            with self.subTest(text=text):
                await self.write(text)
                self.assertIn("Scrivi /start", self.shown())
                await self.write(text, chat=Chat(-100, "supergroup"))
                self.assertEqual(FakeTelegram.calls, [])
        await self.write("/help", chat=Chat(-100, "supergroup"))
        self.assertIn("Come funziona", self.shown())

    # Limiti

    async def test_product_limit(self):
        with mock.patch.object(constants, "MAX_PRODUCTS", 2):
            await self.tap("add_prod_start")
            await self.tap("sel_cat_1")
            for text in ("Pane", "1", "1"):
                await self.write(text)
            self.assertEqual(len(database.get_products(1)), 2)
            await self.tap("add_prod_start")
            self.assertIn("massimo di 2 prodotti", self.shown())
            await self.write("Uova")
            self.assertEqual(len(database.get_products(1)), 2)

    async def test_category_limit(self):
        with mock.patch.object(constants, "MAX_CATEGORIES", 2):
            await self.tap("add_cat")
            await self.write("Bagno")
            self.assertEqual(len(database.get_categories(1)), 2)
            await self.tap("add_cat")
            self.assertIn("massimo di 2 categorie", self.shown())
            await self.write("Cantina")
            self.assertEqual(len(database.get_categories(1)), 2)

    async def test_long_names_are_asked_again(self):
        self.assertEqual(constants.MAX_NAME_LENGTH, 50)
        longest, too_long = "a" * 50, "b" * 51

        await self.tap("add_cat")
        await self.write(too_long)
        self.assertIn("massimo 50 lettere", self.shown())
        await self.write(longest)
        self.assertEqual([c["nome"] for c in database.get_categories(1)], [longest, "Cucina"])

        await self.tap("edit_cat_list")
        await self.tap("sel_edit_cat_1")
        await self.tap("act_cat_rename")
        await self.write(too_long)
        self.assertIn("massimo 50 lettere", self.shown())
        await self.write("Dispensa")
        self.assertEqual(database.get_category_by_id(1, 1)["nome"], "Dispensa")

        await self.tap("add_prod_start")
        await self.tap("sel_cat_1")
        await self.write(too_long)
        self.assertIn("massimo 50 lettere", self.shown())
        for text in (longest, "1", "1"):
            await self.write(text)
        self.assertEqual(database.get_product_by_id(1, 2)["nome"], longest)

    # Elenchi a pagine

    def fill(self, count, quantity=1):
        """Aggiunge prodotti con nomi lunghi alla categoria 1"""
        conn = database.get_connection()
        conn.executemany("INSERT INTO prodotti (owner_id, categoria_id, nome, quantita, soglia_minima) "
                         "VALUES (1, 1, ?, ?, 1)", [(crypto.encrypt(1, f"Prodotto {i:03} {'x' * 37}"), quantity)
                                                    for i in range(count)])
        conn.commit()
        conn.close()

    async def test_short_lists_have_no_arrows(self):
        await self.tap("show_full_inventory")
        self.assertNotIn("pagina", self.shown())
        self.assertEqual([b for b in self.buttons() if "api.whatsapp.com" not in b], ["print_full_inventory", "main_menu"])
        await self.tap("mod_start")
        await self.tap("mod_cat_1")
        self.assertEqual(self.buttons(), ["mod_prod_1", "mod_start"])

    async def test_long_lists_are_split_into_pages(self):
        self.fill(constants.MAX_PRODUCTS - 1)
        for view in ("show_full_inventory", "show_shopping_list"):
            with self.subTest(view=view):
                pages, button = [], view
                while button:
                    await self.tap(button)
                    self.assertLessEqual(len(self.shown().encode("utf-16-le")) // 2, 4096)
                    pages.append(self.shown())
                    button = next((b for b in self.buttons() if b == f"{view}_{len(pages)}"), None)
                self.assertGreater(len(pages), 1)
                self.assertIn(f"pagina 2 di {len(pages)}", pages[1])
                self.assertIn("(continua)", pages[1])
                self.assertEqual("".join(pages).count("Prodotto "), constants.MAX_PRODUCTS - 1)
                self.assertIn(f"{view}_{len(pages) - 2}", self.buttons())

                # Una pagina che non esiste più mostra l'ultima
                await self.tap(f"{view}_99")
                self.assertEqual(self.shown(), pages[-1])

        for button in ("print_full_inventory", "print_shopping_list"):
            with self.subTest(button=button):
                await self.tap(button)
                sent = [p["text"] for name, p in FakeTelegram.calls if name == "sendMessage"]
                self.assertEqual("".join(sent).count("Prodotto "), constants.MAX_PRODUCTS - 1)
                self.assertLessEqual(max(map(len, sent)), 4096)

    async def test_product_buttons_are_split_into_pages(self):
        self.fill(constants.MAX_PRODUCTS - 1)
        await self.tap("mod_start")
        found, page = [], 0
        while True:
            await self.tap(f"mod_cat_1_{page}" if page else "mod_cat_1")
            self.assertLessEqual(len(self.buttons()), 100)
            found += [b for b in self.buttons() if b.startswith("mod_prod_")]
            if f"mod_cat_1_{page + 1}" not in self.buttons():
                break
            page += 1
        self.assertEqual(len(set(found)), constants.MAX_PRODUCTS)
        self.assertEqual(len(found), constants.MAX_PRODUCTS)

        # Dopo aver aperto o eliminato un prodotto si torna alla stessa pagina
        await self.tap("mod_cat_1_2")
        third_page = self.buttons()
        await self.tap(third_page[0])
        await self.tap("back_to_prod_list")
        self.assertEqual(self.buttons(), third_page)
        await self.tap(third_page[0].replace("mod_prod_", "act_delok_"))
        self.assertEqual(self.buttons()[0], third_page[1])

    # Nomi cifrati

    def raw_database(self):
        return Path(database.DB_NAME).read_bytes()

    def test_names_are_not_readable_in_the_file(self):
        database.add_category(1, "Bagno")
        database.update_category_name(1, 2, "Cantina")
        for name in ("Cucina", "Latte", "Bagno", "Cantina"):
            self.assertNotIn(name.encode(), self.raw_database())
        self.assertEqual([c["nome"] for c in database.get_categories(1)], ["Cantina", "Cucina"])
        self.assertEqual(database.get_products(1)[0]["nome_categoria"], "Cucina")

    def test_same_name_differs_between_chats_but_not_inside_one(self):
        self.assertNotEqual(crypto.encrypt(1, "Latte"), crypto.encrypt(2, "Latte"))
        self.assertFalse(database.add_category(1, "Cucina"))
        self.assertTrue(database.add_category(2, "Cucina"))
        database.add_category(1, "Bagno")
        self.assertFalse(database.update_category_name(1, 3, "Cucina"))

    def test_categories_are_sorted_by_name(self):
        for name in ("Zenzero", "Bagno", "Frigo", "Dispensa"):
            database.add_category(1, name)
        self.assertEqual([c["nome"] for c in database.get_categories(1)],
                         ["Bagno", "Cucina", "Dispensa", "Frigo", "Zenzero"])

    def test_products_are_sorted_by_category_and_name(self):
        database.add_category(1, "Bagno")
        for category, name in ((1, "Burro"), (2, "Sapone"), (2, "Dentifricio")):
            database.add_product(1, category, name, 0, 1)
        self.assertEqual([p["nome"] for p in database.get_products(1)], ["Dentifricio", "Sapone", "Burro", "Latte"])
        self.assertEqual([p["nome"] for p in database.get_low_stock_products(1)], ["Dentifricio", "Sapone", "Burro"])
        database.delete_category(1, 1)
        self.assertEqual([p["nome"] for p in database.get_products(1)], ["Burro", "Latte", "Dentifricio", "Sapone"])

    def test_old_database_is_converted_once(self):
        conn = sqlite3.connect(database.DB_NAME)
        conn.execute("DELETE FROM prodotti")
        conn.execute("DELETE FROM categorie")
        conn.execute("INSERT INTO categorie (id, owner_id, nome) VALUES (7, -100, 'Vecchia dispensa')")
        conn.executemany("INSERT INTO prodotti (id, owner_id, categoria_id, nome, quantita, soglia_minima) "
                         "VALUES (?, -100, ?, ?, 3, 2)", [(8, 7, "Perché_no è"), (9, None, "Senza casa"), (10, 7, "Eliminato")])
        conn.execute("DELETE FROM prodotti WHERE id = 10")
        conn.commit()
        conn.close()
        self.assertIn(b"Vecchia dispensa", self.raw_database())

        database.init_db()
        for name in ("Vecchia dispensa", "Perché_no è", "Senza casa", "Eliminato"):
            self.assertNotIn(name.encode(), self.raw_database())
        self.assertEqual([(p["id"], p["nome"], p["nome_categoria"], p["quantita"], p["soglia_minima"])
                          for p in database.get_products(-100)],
                         [(9, "Senza casa", None, 3, 2), (8, "Perché_no è", "Vecchia dispensa", 3, 2)])

        converted = self.raw_database()
        database.init_db()
        self.assertEqual(self.raw_database(), converted)

    def test_wrong_key_stops_the_bot_and_changes_nothing(self):
        conn = sqlite3.connect(database.DB_NAME)
        conn.execute("INSERT INTO prodotti (owner_id, nome) VALUES (1, 'In chiaro')")
        conn.commit()
        conn.close()
        before = self.raw_database()
        with mock.patch.object(crypto, "_cipher", crypto.AESSIV(b"x" * 64)), self.assertRaisesRegex(ValueError, "HOMESTOCK_KEY"):
            database.init_db()
        self.assertEqual(self.raw_database(), before)

    def test_missing_or_invalid_key_stops_the_bot(self):
        for key in ("", "abc", "ab" * 32):
            with self.subTest(key=key):
                run = subprocess.run([sys.executable, "-c", "import config"], cwd=Path(__file__).parent,
                                     env={**os.environ, "HOMESTOCK_KEY": key}, capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("HOMESTOCK_KEY", run.stderr)

    # Dati personali

    async def test_privacy_is_explained(self):
        await self.write("/privacy")
        self.assertIn("/cancella_dati", self.shown())
        await self.write("/help")
        self.assertIn("/privacy", self.shown())

    async def test_delete_all_data_needs_confirmation(self):
        database.add_category(2, "Altra chat")
        database.add_product(2, 2, "Pane", 1, 1)
        await self.write("/cancella_dati")
        self.assertIn("1 categorie e 1 prodotti", self.shown())
        self.assertEqual(self.buttons(), ["main_menu", "wipe_ok"])
        self.assertEqual(len(database.get_products(1)), 1)

        await self.tap("wipe_ok")
        self.assertIn("eliminato", self.shown())
        self.assertEqual(database.get_products(1) + database.get_categories(1), [])
        self.assertEqual(len(database.get_products(2) + database.get_categories(2)), 2)

        await self.write("/cancella_dati")
        self.assertIn("vuoto", self.shown())

    async def test_delete_all_data_closes_the_open_operation(self):
        await self.tap("add_cat")
        await self.write("/cancella_dati")
        await self.write("Non una categoria")
        self.assertEqual(len(database.get_categories(1)), 1)

    async def test_in_groups_only_admins_delete_everything(self):
        group = Chat(-100, "supergroup")
        admin, member = User(5, "Admin", False), User(6, "Membro", False)
        FakeTelegram.admins = [admin.id]
        database.add_category(-100, "Dispensa")

        await self.write("/cancella_dati", user=member, chat=group)
        self.assertIn("amministratore", self.shown())
        self.assertNotIn("wipe_ok", str(FakeTelegram.calls))

        # La conferma aperta da un amministratore non può essere premuta da un altro membro
        await self.write("/cancella_dati", user=admin, chat=group)
        self.assertIn("wipe_ok", self.buttons())
        await self.tap("wipe_ok", user=member, chat=group)
        self.assertIn("amministratore", self.shown())
        self.assertEqual(len(database.get_categories(-100)), 1)

        await self.tap("wipe_ok", user=admin, chat=group)
        self.assertEqual(database.get_categories(-100), [])

    async def test_anonymous_admin_can_delete(self):
        group = Chat(-100, "supergroup")
        database.add_category(-100, "Dispensa")
        await self.write("/cancella_dati", user=User(1087968824, "Group", True), chat=group, sender_chat=group)
        self.assertIn("wipe_ok", self.buttons())

    async def test_inventory_follows_the_group(self):
        old, new = Chat(-5, "group"), Chat(-1005, "supergroup")
        database.add_category(-5, "Frigo")
        database.add_category(-5, "Bagno")
        frigo, bagno = 2, 3
        database.add_product(-5, frigo, "Uova", 6, 2)
        database.add_product(-5, bagno, "Sapone", 1, 1)
        # Nel gruppo nuovo qualcuno ha già creato una categoria con lo stesso nome
        database.add_category(-1005, "frigo")
        database.add_product(-1005, 4, "Burro", 1, 1)

        # Telegram avvisa due volte: nel gruppo vecchio e in quello nuovo
        for chat, extra in ((old, {"migrate_to_chat_id": new.id}), (new, {"migrate_from_chat_id": old.id})):
            message = Message(1, datetime.datetime.now(), chat, **extra)
            message.set_bot(self.app.bot)
            await self.send(Update(1, message=message))
            self.assertEqual(database.get_products(-5) + database.get_categories(-5), [])
            self.assertEqual([c["nome"] for c in database.get_categories(-1005)], ["Bagno", "frigo"])
            self.assertEqual([(p["nome_categoria"], p["nome"], p["quantita"]) for p in database.get_products(-1005)],
                             [("Bagno", "Sapone", 1), ("frigo", "Burro", 1), ("frigo", "Uova", 6)])
        self.assertEqual(len(database.get_products(1)), 1)

    # Web app

    async def test_webapp_link_sets_the_password_of_who_asked(self):
        await self.write("/webapp")
        self.assertIn("Il tuo ID: <code>1</code>\n", self.shown())
        markup = next(p["reply_markup"] for _, p in FakeTelegram.calls if "reply_markup" in p)
        markup = json.loads(markup) if isinstance(markup, str) else markup
        (copy,), (choose,) = markup["inline_keyboard"]
        self.assertEqual(copy["copy_text"], {"text": "1"})
        self.assertNotIn("style", copy)
        url, secret = choose["url"].split("#")
        self.assertEqual(url, "https://bots.example.ts.net/homestock/")
        user_id, token = secret.split(".")
        self.assertEqual(user_id, "1")
        self.assertEqual(accounts.set_password(token, "una password lunga"), 1)

    async def test_webapp_opens_the_page_of_who_has_a_password(self):
        accounts.set_password(accounts.create_link(1), "una password lunga")
        await self.write("/webapp")
        self.assertIn("Il tuo ID: <code>1</code>\n", self.shown())
        markup = next(p["reply_markup"] for _, p in FakeTelegram.calls if "reply_markup" in p)
        markup = json.loads(markup) if isinstance(markup, str) else markup
        (copy,), (enter,), (change,) = markup["inline_keyboard"]
        self.assertEqual(copy["copy_text"], {"text": "1"})
        self.assertEqual(enter["url"], "https://bots.example.ts.net/homestock/")
        self.assertIn("Cambia password", change["text"])
        self.assertEqual(accounts.set_password(change["url"].split(".")[-1], "un'altra password"), 1)

    GROUP = Chat(-100, "supergroup", title="Coinquilini")

    async def open_group(self):
        FakeTelegram.members = {1: "administrator"}  # 1 è anche l'ID del bot finto
        await self.write("/webapp", chat=self.GROUP)

    async def test_start_says_whose_inventory_it_is(self):
        await self.write("/start")
        self.assertIn("Ciao", self.shown())
        await self.write("/start", chat=Chat(-100, "supergroup", title="Casa & <b>Amici"))
        self.assertIn("Inventario di <b>Casa &amp; &lt;b&gt;Amici</b>", self.shown())
        self.assertNotIn("Ciao", self.shown())
        await self.tap("main_menu", chat=self.GROUP)
        self.assertIn("Inventario di <b>Coinquilini</b>", self.shown())

    async def test_webapp_in_a_group_needs_an_admin_bot(self):
        FakeTelegram.members = {1: "member"}
        await self.write("/webapp", chat=self.GROUP)
        self.assertIn("amministratore", self.shown())
        self.assertFalse(accounts.has_group(-100))

        await self.open_group()
        markup = next(p["reply_markup"] for _, p in FakeTelegram.calls if "reply_markup" in p)
        markup = json.loads(markup) if isinstance(markup, str) else markup
        # Lo vedono tutti: porta al gruppo, ma non dà accesso
        self.assertEqual(markup["inline_keyboard"][0][0]["url"], "https://bots.example.ts.net/homestock/#/group/-100")
        self.assertTrue(accounts.has_group(-100))

    async def test_bot_checks_who_is_in_the_group(self):
        await self.open_group()
        FakeTelegram.members = {10: "member", 11: "creator", 12: "left", 13: "kicked"}
        for user_id in (10, 11, 12, 13, 14):
            self.assertIsNone(accounts.check_member(-100, user_id))
        await self.app.post_init(self.app)
        self.addAsyncCleanup(self.app.post_stop, self.app)
        await asyncio.sleep(0.4)
        self.assertEqual([accounts.check_member(-100, user_id) for user_id in (10, 11, 12, 13, 14)],
                         [True, True, False, False, False])

    async def moved(self, kind, user, chat, new):
        change = ChatMemberUpdated(chat, USER, datetime.datetime.now(), ChatMemberMember(user), new)
        await self.send(Update(1, **{kind: change}))

    async def test_leaving_the_group_closes_the_web_access(self):
        await self.open_group()
        for user_id in (10, 11):
            accounts.check_member(-100, user_id)
            accounts.set_member(-100, user_id, True)
        anna = User(10, "Anna", False)
        await self.moved("chat_member", anna, self.GROUP, ChatMemberLeft(anna))
        self.assertEqual([accounts.check_member(-100, user_id) for user_id in (10, 11)], [False, True])

        # Il bot non è più amministratore: non può più verificare nessuno
        me = User(1, "Bot", True)
        await self.moved("my_chat_member", me, self.GROUP, ChatMemberMember(me))
        self.assertFalse(accounts.has_group(-100))
        self.assertFalse(accounts.check_member(-100, 11))
        self.assertIn("non è più aperto sul web", self.shown())

        # Gruppo già chiuso sul web: nessun altro avviso
        FakeTelegram.calls.clear()
        await self.moved("my_chat_member", me, self.GROUP, ChatMemberMember(me))
        self.assertEqual(FakeTelegram.calls, [])

    async def test_removed_bot_closes_the_group_without_writing(self):
        await self.open_group()
        FakeTelegram.calls.clear()
        me = User(1, "Bot", True)
        await self.moved("my_chat_member", me, self.GROUP, ChatMemberLeft(me))
        self.assertFalse(accounts.has_group(-100))
        self.assertEqual(FakeTelegram.calls, [])

    async def test_web_access_follows_the_group(self):
        await self.open_group()
        accounts.check_member(-100, 10)
        accounts.set_member(-100, 10, True)
        message = Message(1, datetime.datetime.now(), self.GROUP, migrate_to_chat_id=-1005)
        message.set_bot(self.app.bot)
        await self.send(Update(1, message=message))
        self.assertEqual(accounts.user_groups(10), [(-1005, "Coinquilini")])
        self.assertFalse(accounts.has_group(-100))

    async def test_deleting_the_group_inventory_removes_its_web_access(self):
        await self.open_group()
        FakeTelegram.admins = [1]
        await self.write("/cancella_dati", chat=self.GROUP)
        self.assertIn("accesso web", self.shown())
        await self.tap("wipe_ok", chat=self.GROUP)
        self.assertFalse(accounts.has_group(-100))

    async def test_lists_requested_from_the_web_are_delivered(self):
        database.add_category(2, "Bagno")
        database.add_product(2, 2, "Sapone", 0, 1)
        accounts.request_list(3, 3, "inventory")
        accounts.request_list(1, 1, "inventory")
        accounts.request_list(2, 2, "shopping")
        FakeTelegram.blocked_by = 3  # chi ha bloccato il bot non ferma gli altri
        FakeTelegram.calls.clear()
        with self.assertLogs(level="ERROR"):
            await self.app.post_init(self.app)
            self.addAsyncCleanup(self.app.post_stop, self.app)
            await asyncio.sleep(0.3)
        sent = {p["chat_id"]: p["text"] for name, p in FakeTelegram.calls if name == "sendMessage"}
        self.assertIn("Latte", sent[1])
        self.assertIn("🔴 <b>Sapone</b>: 0 (Min: 1)", sent[2])
        self.assertNotIn("Latte", sent[2])

    async def test_long_list_does_not_delay_the_group_checks(self):
        await self.open_group()
        FakeTelegram.members = {1: "member"}
        FakeTelegram.slow = 1, asyncio.Event()
        self.addCleanup(FakeTelegram.slow[1].set)
        accounts.request_list(1, 1, "inventory")
        await self.app.post_init(self.app)
        self.addAsyncCleanup(self.app.post_stop, self.app)
        await asyncio.sleep(0.2)
        self.assertIsNone(accounts.check_member(-100, 1))
        await asyncio.sleep(1.2)
        self.assertTrue(accounts.check_member(-100, 1))
        FakeTelegram.slow[1].set()

    # Chat contemporanee

    async def test_removed_member_stays_out_despite_a_late_answer(self):
        await self.open_group()
        accounts.check_member(-100, 1)
        FakeTelegram.members = {1: "member"}
        FakeTelegram.slow = -100, asyncio.Event()
        self.addCleanup(FakeTelegram.slow[1].set)
        check = asyncio.create_task(webapp.check_member(self.app.bot, -100, 1))
        await asyncio.sleep(1.1)  # le ore di Telegram sono al secondo
        now = datetime.datetime.now(datetime.timezone.utc)
        await self.app.process_update(Update(1, chat_member=ChatMemberUpdated(
            self.GROUP, USER, now, ChatMemberMember(USER), ChatMemberLeft(USER))))
        FakeTelegram.slow[1].set()
        await check
        self.assertFalse(accounts.check_member(-100, 1))

    async def test_two_products_added_in_two_chats_do_not_mix(self):
        group = Chat(-100, "group", title="Coinquilini")
        database.add_category(-100, "Dispensa")
        await self.tap("add_prod_start")
        await self.tap("sel_cat_1")
        await self.tap("add_prod_start", chat=group)
        await self.tap("sel_cat_2", chat=group)
        for text, chat in (("Pane", group), ("Segreto", CHAT), ("3", group), ("7", CHAT), ("1", group), ("2", CHAT)):
            await self.write(text, chat=chat)
        self.assertEqual([(p["nome"], p["quantita"], p["soglia_minima"]) for p in database.get_products(-100)], [("Pane", 3, 1)])
        self.assertEqual([(p["nome"], p["quantita"], p["soglia_minima"]) for p in database.get_products(1)],
                         [("Latte", 2, 1), ("Segreto", 7, 2)])

    async def test_slow_chat_delays_only_itself(self):
        def update(user_id, text):
            chat = Chat(user_id, "private")
            message = Message(1, datetime.datetime.now(), chat, from_user=User(user_id, "X", False), text=text,
                              entities=[MessageEntity("bot_command", 0, len(text))])
            message.set_bot(self.app.bot)
            return Update(1, message=message)

        def answers(chat_id):
            return [p["text"][:20] for name, p in FakeTelegram.calls if name == "sendMessage" and p["chat_id"] == chat_id]
        await self.app.start()
        self.addAsyncCleanup(self.app.stop)
        FakeTelegram.calls.clear()
        FakeTelegram.slow = 1, asyncio.Event()
        self.addCleanup(FakeTelegram.slow[1].set)
        for user_id, text in ((1, "/help"), (1, "/privacy"), (2, "/help")):
            await self.app.update_queue.put(update(user_id, text))
        await asyncio.sleep(0.2)
        self.assertEqual((len(answers(1)), len(answers(2))), (1, 1))
        first = answers(1)
        FakeTelegram.slow[1].set()
        await asyncio.sleep(0.2)
        self.assertEqual(answers(1)[:1], first)  # nella stessa chat resta l'ordine
        self.assertEqual(len(answers(1)), 2)

    def test_reading_does_not_block_writing(self):
        """Bot e web app usano insieme lo stesso file"""
        reader = sqlite3.connect(database.DB_NAME)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM prodotti").fetchall()
        start = time.monotonic()
        self.assertTrue(database.step_product(1, 1, "quantita", 1))
        self.assertLess(time.monotonic() - start, 1)

    def test_database_changes_mode_even_while_the_web_app_uses_it(self):
        web = sqlite3.connect(database.DB_NAME, check_same_thread=False)
        self.addCleanup(web.close)
        web.execute("PRAGMA journal_mode = DELETE")
        web.execute("BEGIN")
        web.execute("SELECT * FROM prodotti").fetchall()
        timer = threading.Timer(0.3, web.rollback)
        timer.start()
        database.init_db()
        timer.join()
        conn = database.get_connection()
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        conn.close()
        self.assertEqual(database.get_products(1)[0]["nome"], "Latte")

    async def test_delete_all_data_removes_web_access(self):
        session = "sessione di 1"
        for user_id in (1, 2):
            accounts.set_password(accounts.create_link(user_id), "una password lunga", session if user_id == 1 else None)
        self.assertEqual(accounts.session_user(session), 1)
        accounts.request_list(1, 1, "inventory")
        await self.write("/cancella_dati")
        self.assertIn("accesso web", self.shown())
        await self.tap("wipe_ok")
        self.assertFalse(accounts.has_account(1))
        self.assertIsNone(accounts.session_user(session))
        self.assertEqual(accounts.take_requests(), [])
        self.assertTrue(accounts.has_account(2))


if __name__ == "__main__":
    unittest.main()
