#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
"""Trusted chat ids: item missing or empty, access checks, messages sent by them and by changing items."""

import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from tests.sdp_harness import load_plugin

CHAT_ID = 4711
READER_ID = 4712
CHAT_IDS_ITEM = """
telegram:
    chat_ids:
        type: dict
        telegram_chat_ids: true
"""
SECOND_ITEM = """
    more_chat_ids:
        type: dict
        telegram_chat_ids: true
"""
SWITCH = """
    switch:
        type: bool
"""
NO_ITEM = """
other:
    type: num
"""


class RecordingBot:
    """Stands in for the connection to Telegram."""

    bot = 'recording bot'

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def sendMessage(self, chat_id: int, text: str, reply_markup=None, parse_mode=None) -> bool:
        self.sent.append((chat_id, text))
        return True

    async def getMe(self) -> str:
        return self.bot


class FailingBot(RecordingBot):
    """A bot without connection."""

    async def sendMessage(self, chat_id: int, text: str, reply_markup=None, parse_mode=None) -> bool:
        raise ConnectionError('no connection')


class TelegramTestCase(unittest.TestCase):
    def load(self, items: str) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rig = load_plugin(tmp.name, 'plugins.telegram', 'Telegram', items, params={'token': '123:abc'})
        self.plugin = self.rig.plugin
        self.bot = RecordingBot()
        self.plugin._bot = self.bot

    def load_with_trusted_ids(self) -> None:
        """Load the plugin with a chat id that may write and one that may only read."""
        self.load(CHAT_IDS_ITEM)
        self.rig.item('telegram.chat_ids')({CHAT_ID: 1, READER_ID: 0}, 'test')

    def send_queued(self) -> list[tuple[int, str]]:
        """Let the plugin send its queued messages; return them as (chat id, text)."""
        queued = []
        while not self.plugin._queue.empty():
            message = self.plugin._queue.get_nowait()
            queued.append(message)

        async def send() -> None:
            for message in queued:
                await self.plugin.async_msg_broadcast(message['msg'], message['chat_id'])

        asyncio.run(send())
        return self.bot.sent


class TestChatIdsItem(TelegramTestCase):
    def answer_to_start(self) -> str:
        """Text the plugin answers to the command /start."""
        update = SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(id=CHAT_ID)))
        asyncio.run(self.plugin.cHandler_start(update, SimpleNamespace(bot=self.bot)))
        return self.bot.sent[0][1]

    def test_start_tells_chat_id_while_no_id_is_trusted(self):
        self.load(CHAT_IDS_ITEM)
        self.rig.item('telegram.chat_ids')({}, 'test')

        self.assertIn(str(CHAT_ID), self.answer_to_start())

    def test_start_tells_chat_id_to_trusted_user(self):
        self.load(CHAT_IDS_ITEM)
        self.rig.item('telegram.chat_ids')({CHAT_ID: 1}, 'test')

        self.assertIn(str(CHAT_ID), self.answer_to_start())

    def test_empty_first_item_is_not_replaced_by_a_second(self):
        self.load(CHAT_IDS_ITEM + SECOND_ITEM)

        self.assertIs(self.rig.item('telegram.chat_ids'), self.plugin._chat_ids_item)

    def test_nobody_has_access_without_trusted_ids(self):
        for items in (CHAT_IDS_ITEM, NO_ITEM):
            with self.subTest(items=items):
                self.load(items)
                self.assertFalse(self.plugin.has_access_right(CHAT_ID))
                self.assertFalse(self.plugin.has_write_access_right(CHAT_ID))
                self.assertEqual([], self.plugin.get_chat_id_list(None))


class TestRejection(TelegramTestCase):
    def setUp(self):
        self.load_with_trusted_ids()
        self.plugin.alive = True
        self.addCleanup(setattr, self.plugin, 'alive', False)

    def test_unknown_user_is_told_that_the_chat_id_is_not_trusted(self):
        for check in (self.plugin.has_access_right, self.plugin.has_write_access_right):
            with self.subTest(check=check.__name__):
                self.bot.sent.clear()

                self.assertFalse(check(999))

                self.assertEqual([(999, self.plugin._no_access_msg)], self.send_queued())

    def test_reader_is_told_that_writing_is_not_allowed(self):
        self.assertFalse(self.plugin.has_write_access_right(READER_ID))

        self.assertEqual([(READER_ID, self.plugin._no_write_access_msg)], self.send_queued())

    def test_allowed_access_sends_nothing(self):
        self.assertTrue(self.plugin.has_access_right(READER_ID))
        self.assertTrue(self.plugin.has_write_access_right(CHAT_ID))

        self.assertEqual([], self.send_queued())


class TestStartup(TelegramTestCase):
    def connect(self) -> None:
        """Run the connection setup of the plugin against an application without network."""
        updater = SimpleNamespace(start_polling=AsyncMock(), bot=self.bot)
        self.plugin._application = SimpleNamespace(initialize=AsyncMock(), start=AsyncMock(), updater=updater)
        self.plugin.alive = True
        self.addCleanup(setattr, self.plugin, 'alive', False)
        asyncio.run(self.plugin.connect())

    def test_plugin_connects_without_chat_ids_item(self):
        self.load(NO_ITEM)

        self.connect()

        self.assertEqual([], self.send_queued())

    def test_welcome_message_goes_to_users_with_write_access(self):
        self.load_with_trusted_ids()

        self.connect()

        self.assertEqual([(CHAT_ID, self.plugin._welcome_msg)], self.send_queued())


class TestChangeItem(TelegramTestCase):
    def setUp(self):
        self.load(CHAT_IDS_ITEM + SWITCH)
        self.switch = self.rig.item('telegram.switch')

    def change(self, change_type: str) -> None:
        update = SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(id=CHAT_ID)))
        control = {'item': self.switch, 'type': change_type, 'question': '', 'timeout': 20}
        asyncio.run(self.plugin.change_item(update, SimpleNamespace(bot=self.bot), 'switch', control))

    def test_switching_on_is_confirmed(self):
        self.change('on')

        self.assertIs(self.switch(), True)
        self.assertEqual([(CHAT_ID, 'switch: True\n')], self.bot.sent)

    def test_toggling_reports_old_and_new_value(self):
        self.change('toggle')

        self.assertIs(self.switch(), True)
        self.assertEqual(
            ['switch \n change from:False to:True\n', 'switch: True\n'], [text for _, text in self.bot.sent]
        )

    def test_item_is_changed_even_if_the_answer_cannot_be_sent(self):
        self.bot = self.plugin._bot = FailingBot()

        for change_type in ('toggle', 'off', 'on'):
            with self.subTest(change_type=change_type):
                with self.assertRaises(ConnectionError):
                    self.change(change_type)

                self.assertIs(self.switch(), change_type != 'off')


if __name__ == '__main__':
    unittest.main(verbosity=2)
