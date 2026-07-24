import json
import subprocess
import unittest
from unittest.mock import patch

from trading_app.credentials import (
    CredentialStoreError,
    KeychainCredentialStore,
    MemoryCredentialStore,
)


class CredentialStoreTests(unittest.TestCase):
    def test_keychain_save_passes_secret_via_stdin_not_process_arguments(self) -> None:
        store = KeychainCredentialStore.for_bingx(
            "live", security_binary="/mock/security"
        )
        completed = subprocess.CompletedProcess(
            args=["/mock/security"], returncode=0, stdout="", stderr=""
        )

        with patch("trading_app.credentials.subprocess.run", return_value=completed) as run:
            store.set_credentials("api-key-value", "api-secret-value")

        command = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertEqual(command[0], "/mock/security")
        self.assertIn("add-generic-password", command)
        self.assertIn("-w", command)
        self.assertNotIn("api-key-value", " ".join(command))
        self.assertNotIn("api-secret-value", " ".join(command))
        payload = json.loads(options["input"])
        self.assertEqual(payload["first"], "api-key-value")
        self.assertEqual(payload["second"], "api-secret-value")
        self.assertTrue(options["text"])
        self.assertFalse(options["check"])

    def test_memory_store_delete_removes_both_values(self) -> None:
        store = MemoryCredentialStore()
        store.set_credentials("first", "second")
        self.assertTrue(store.has_credentials())
        self.assertEqual(store.get_credentials(), ("first", "second"))

        store.delete_credentials()

        self.assertFalse(store.has_credentials())
        with self.assertRaises(CredentialStoreError):
            store.get_credentials()

    def test_bingx_keychain_accounts_are_separated_by_mode(self) -> None:
        self.assertEqual(KeychainCredentialStore.for_bingx("testnet").account, "bingx:testnet")
        self.assertEqual(KeychainCredentialStore.for_bingx("live").account, "bingx:live")
        self.assertEqual(
            KeychainCredentialStore.for_cryptet_premium().account,
            "cryptet:premium",
        )


if __name__ == "__main__":
    unittest.main()
