"""Offline checks for what the relay keeps when an app or a server changes hands."""

import unittest

from relay.store import Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.first = self.store.app_for_token(self.store.register_app())
        self.second = self.store.app_for_token(self.store.register_app())

    def waiting(self, guild_id=1):
        return [row["text"] for row in self.store.waiting(guild_id)]

    def test_moving_a_server_to_another_app_forgets_its_questions(self):
        # Questions are asked of the app that was linked at the time, so the app
        # that takes the server over must not inherit them.
        self.store.link_server(1, self.first, "Guild", "pc")
        self.store.add_question(1, 2, 3, 4, "how do I install it?")
        self.assertEqual(self.waiting(), ["how do I install it?"])

        self.store.link_server(1, self.second, "Guild", "pc")

        self.assertEqual(self.waiting(), [])

    def test_relinking_the_same_app_keeps_its_questions(self):
        self.store.link_server(1, self.first, "Guild", "pc")
        self.store.add_question(1, 2, 3, 4, "still waiting")

        self.store.link_server(1, self.first, "Guild renamed", "pc")

        self.assertEqual(self.waiting(), ["still waiting"])
