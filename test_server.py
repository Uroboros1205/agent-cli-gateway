import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class MessageTranslationTests(unittest.TestCase):
    def test_flattens_roles_and_text_parts(self):
        prompt = server.messages_to_prompt(
            [
                {"role": "system", "content": "Be concise."},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Inspect "},
                        {"type": "image_url", "image_url": {"url": "ignored"}},
                        {"type": "text", "text": "this repository."},
                    ],
                },
            ]
        )
        self.assertEqual(prompt, "[System]: Be concise.\n\n[User]: Inspect  this repository.")

    def test_rejects_non_list_messages(self):
        with self.assertRaises(ValueError):
            server.messages_to_prompt("not a list")


class ProviderRoutingTests(unittest.TestCase):
    def test_model_prefixes_select_providers(self):
        self.assertEqual(server.resolve_provider({"model": "codex/gpt-5.3-codex"}), ("codex", "gpt-5.3-codex"))
        self.assertEqual(server.resolve_provider({"model": "claude/sonnet"}), ("claude", "sonnet"))
        self.assertEqual(
            server.resolve_provider({"model": "antigravity/gemini-3.6-flash"}),
            ("antigravity", "gemini-3.6-flash"),
        )

    def test_explicit_provider_uses_its_default_model(self):
        self.assertEqual(server.resolve_provider({"provider": "claude"}), ("claude", "sonnet"))

    def test_invalid_provider_is_rejected(self):
        with self.assertRaises(ValueError):
            server.resolve_provider({"provider": "unknown"})


class CommandConstructionTests(unittest.TestCase):
    def test_each_adapter_has_its_expected_cli_and_bypass_flag(self):
        codex, codex_stdin = server.build_command("codex", "gpt-5.3-codex", "hello")
        claude, claude_stdin = server.build_command("claude", "sonnet", "hello")
        agy, agy_stdin = server.build_command("antigravity", "gemini-3.6-flash", "hello")

        self.assertEqual(codex[0:2], ["codex", "exec"])
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", codex)
        self.assertEqual(codex_stdin, "hello")
        self.assertEqual(claude[0], "claude")
        self.assertIn("--dangerously-skip-permissions", claude)
        self.assertIsNone(claude_stdin)
        self.assertEqual(agy[0], "agy")
        self.assertIn("--dangerously-skip-permissions", agy)
        self.assertIsNone(agy_stdin)


class SettingsTests(unittest.TestCase):
    def test_rejects_missing_full_access_acknowledgement(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {
                "LOCAL_GATEWAY_TOKEN": "test-token",
                "GATEWAY_WORKSPACE": directory,
                "GATEWAY_HOST": "127.0.0.1",
            }
            with patch.dict(os.environ, environment, clear=True):
                with self.assertRaises(SystemExit):
                    server.load_settings()

    def test_resolves_explicit_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {
                "LOCAL_GATEWAY_TOKEN": "test-token",
                "GATEWAY_WORKSPACE": directory,
                "GATEWAY_HOST": "127.0.0.1",
                "FULL_ACCESS_ACK": server.UNSAFE_ACK,
            }
            with patch.dict(os.environ, environment, clear=True):
                settings = server.load_settings()
        self.assertEqual(settings.workspace, Path(directory).resolve())


if __name__ == "__main__":
    unittest.main()
