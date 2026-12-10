import tempfile
import unittest
from pathlib import Path
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from stats_delivery import StatsTokens, register_stats_route


class Links:
    def __init__(self): self.ids = {11: "22"}
    def linked_roblox(self, owner): return self.ids.get(owner)


class Bot:
    def __init__(self): self.messages = []
    async def send_message(self, owner, text, **kwargs): self.messages.append((owner, text))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "tokens.sqlite"
        self.links = Links()
        self.tokens = StatsTokens(self.path, b"a" * 32, self.links)
        self.bot = Bot()
        app = web.Application(client_max_size=16384)
        register_stats_route(app, self.tokens, self.bot)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def test_report_persistence_rate_limit_and_revoke(self):
        token = self.tokens.issue(11)
        self.assertEqual(StatsTokens(self.path, b"a" * 32, self.links).authenticate(token), ("11", "22"))
        h = {"Authorization": "Bearer " + token}
        response = await self.client.post('/stats/report', headers=h, json={'user_id': 23})
        self.assertEqual(response.status, 403)
        response = await self.client.post('/stats/report', headers=h, json={'user_id': 22, 'player': '<name>', 'session_honey': '12'})
        self.assertEqual(response.status, 200)
        self.assertIn('&lt;name&gt;', self.bot.messages[0][1])
        response = await self.client.post('/stats/report', headers=h, json={'user_id': 22})
        self.assertEqual(response.status, 429)
        self.tokens.revoke(11)
        self.assertIsNone(self.tokens.authenticate(token))

    async def test_empty_lua_tables_and_invalid_token(self):
        token = self.tokens.issue(11)
        response = await self.client.post('/stats/report', headers={"Authorization": "Bearer invalid"}, json={'user_id': 22})
        self.assertEqual(response.status, 401)
        response = await self.client.post('/stats/report', headers={"Authorization": "Bearer " + token}, json={'user_id': 22, 'planters': {}, 'nectars': []})
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.bot.messages), 1)

    async def test_rotation_and_unlink_disable_old_tokens(self):
        old = self.tokens.issue(11)
        new = self.tokens.issue(11)
        self.assertIsNone(self.tokens.authenticate(old))
        self.assertIsNotNone(self.tokens.authenticate(new))
        self.links.ids.clear()
        self.assertIsNone(self.tokens.authenticate(new))


if __name__ == '__main__': unittest.main()
