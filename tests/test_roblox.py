import unittest
from unittest.mock import AsyncMock, MagicMock

from roblox import Roblox, RobloxError


class RobloxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()
        self.client = Roblox(self.session, "test-key", "329331769")

    def response(self, status=200, body=None):
        context = MagicMock()
        context.__aenter__.return_value.status = status
        context.__aenter__.return_value.json = AsyncMock(return_value=body)
        return context

    async def test_approves_only_matching_request_on_second_page(self):
        path = "groups/329331769/join-requests/42"
        self.session.get.side_effect = [
            self.response(body={"groupJoinRequests": [
                {"user": "users/7", "path": "groups/329331769/join-requests/7"}
            ], "nextPageToken": "next"}),
            self.response(body={"groupJoinRequests": [{"user": "users/42", "path": path}]}),
        ]
        self.session.post.return_value = self.response(204)
        self.assertTrue(await self.client.approve("42"))
        self.assertEqual(self.session.get.call_args.kwargs["params"]["pageToken"], "next")
        self.session.post.assert_called_once_with(
            f"https://apis.roblox.com/cloud/v2/{path}:accept",
            headers={"x-api-key": "test-key"}, json={}, allow_redirects=False,
        )

    async def test_no_matching_request_does_not_approve(self):
        self.session.get.return_value = self.response(body={})
        self.assertFalse(await self.client.approve("42"))
        self.session.post.assert_not_called()

    async def test_wrong_group_path_does_not_approve(self):
        self.session.get.return_value = self.response(body={"groupJoinRequests": [
            {"user": "users/42", "path": "groups/99/join-requests/42"}
        ]})
        with self.assertRaises(ValueError):
            await self.client.approve("42")
        self.session.post.assert_not_called()

    async def test_forbidden_is_not_reported_as_success(self):
        self.session.get.return_value = self.response(403)
        with self.assertRaises(RobloxError) as error:
            await self.client.approve("42")
        self.assertEqual(error.exception.status, 403)
        self.session.post.assert_not_called()
