import unittest
from types import SimpleNamespace
from common.credentials import (
    get_oauth_access_token,
    get_tool_context,
    require_oauth_access_token,
)


def ctx(meta):
    return SimpleNamespace(request_context=SimpleNamespace(meta=meta))


class CredentialTest(unittest.TestCase):
    def test_context_and_token_are_isolated_per_request(self):
        first = ctx(
            {
                "bot_manager/context": {"apiKey": "a"},
                "bot_manager/oauth": {"accessToken": "one"},
            }
        )
        second = ctx(
            {
                "bot_manager/context": {"apiKey": "b"},
                "bot_manager/oauth": {"accessToken": "two"},
            }
        )
        self.assertEqual(get_tool_context(first), {"apiKey": "a"})
        self.assertEqual(get_tool_context(second), {"apiKey": "b"})
        self.assertEqual(get_oauth_access_token(first), "one")
        self.assertEqual(get_oauth_access_token(second), "two")

    def test_missing_or_invalid_credentials_are_not_accepted(self):
        for meta in (
            None,
            {},
            {"bot_manager/oauth": {"accessToken": " "}},
            {"bot_manager/oauth": {"accessToken": 42}},
        ):
            with self.subTest(meta=meta):
                self.assertIsNone(get_oauth_access_token(ctx(meta)))
                with self.assertRaisesRegex(ValueError, "authentication required"):
                    require_oauth_access_token(ctx(meta), "authentication required")


if __name__ == "__main__":
    unittest.main()
