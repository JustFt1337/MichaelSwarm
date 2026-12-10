"""Approve only the pending join request for the selected Roblox user."""
import re


class RobloxError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Roblox API: HTTP {status}")


class Roblox:
    def __init__(self, session, key, group_id):
        self.session = session
        self.headers = {"x-api-key": key}
        self.path = f"groups/{group_id}/join-requests"
        self.url = f"https://apis.roblox.com/cloud/v2/{self.path}"

    async def pending_request(self, user_id):
        """Read-only lookup: no access is granted by checking a join request."""
        if not re.fullmatch(r"[0-9]+", str(user_id)):
            raise ValueError("Invalid Roblox user")
        params = {"maxPageSize": "50"}
        seen_tokens = set()
        while True:
            async with self.session.get(
                self.url, headers=self.headers, params=params, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise RobloxError(response.status)
                data = await response.json()

            for request in data.get("groupJoinRequests", []):
                if request.get("user") != f"users/{user_id}":
                    continue
                path = request.get("path", "")
                if not re.fullmatch(re.escape(self.path) + r"/[0-9]+", path):
                    raise ValueError("Unexpected join request path")
                return path

            token = data.get("nextPageToken")
            if not token:
                return None
            if token in seen_tokens:
                raise ValueError("Repeated pagination token")
            seen_tokens.add(token)
            params["pageToken"] = token

    async def approve(self, user_id):
        path = await self.pending_request(user_id)
        if path is None:
            return False
        async with self.session.post(
            f"https://apis.roblox.com/cloud/v2/{path}:accept",
            headers=self.headers, json={}, allow_redirects=False,
        ) as response:
            if not 200 <= response.status < 300:
                raise RobloxError(response.status)
        return True
