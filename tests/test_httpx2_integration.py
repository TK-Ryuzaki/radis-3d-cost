from __future__ import annotations

import unittest

import httpx2
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.integrations.httpx_client import _compat
from authlib.integrations.starlette_client.apps import StarletteOAuth2App


class AuthlibHttpx2IntegrationTests(unittest.TestCase):
    def test_authlib_uses_httpx2_instead_of_legacy_httpx(self) -> None:
        self.assertIs(_compat.httpx2, httpx2)
        self.assertIn(httpx2.AsyncClient, AsyncOAuth2Client.__mro__)
        self.assertIs(StarletteOAuth2App.client_cls, AsyncOAuth2Client)


if __name__ == "__main__":
    unittest.main()
