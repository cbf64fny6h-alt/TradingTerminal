import base64
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from trading_app.profile import ProfileStore, ProfileStoreError


ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ProfileStoreTests(unittest.TestCase):
    def test_round_trip_names_and_avatar_outside_terminal_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.json"
            config.write_text('{"mode":"paper"}\n', encoding="utf-8")
            store = ProfileStore(root / "profile.json")
            data_url = (
                "data:image/png;base64,"
                + base64.b64encode(ONE_PIXEL_PNG).decode("ascii")
            )

            saved = store.save(
                first_name=" Кирилл ",
                last_name="Васюков",
                avatar_data_url=data_url,
            )
            loaded = store.load()

            self.assertEqual(loaded, saved)
            self.assertEqual(loaded.first_name, "Кирилл")
            self.assertEqual(loaded.last_name, "Васюков")
            self.assertTrue(loaded.avatar_configured)
            avatar_path, mime_type = store.avatar_file()
            self.assertEqual(mime_type, "image/png")
            self.assertEqual(avatar_path.read_bytes(), ONE_PIXEL_PNG)
            self.assertEqual(
                stat.S_IMODE(os.stat(store.path).st_mode),
                stat.S_IRUSR | stat.S_IWUSR,
            )
            self.assertEqual(
                stat.S_IMODE(os.stat(avatar_path).st_mode),
                stat.S_IRUSR | stat.S_IWUSR,
            )
            self.assertEqual(
                json.loads(config.read_text(encoding="utf-8")),
                {"mode": "paper"},
            )
            self.assertEqual(
                loaded.to_api_dict()["avatar"]["url"],
                "/api/profile/avatar",
            )

    def test_omitted_avatar_preserves_it_and_explicit_remove_deletes_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ProfileStore(Path(directory) / "profile.json")
            data_url = (
                "data:image/png;base64,"
                + base64.b64encode(ONE_PIXEL_PNG).decode("ascii")
            )
            first = store.save(
                first_name="A", last_name="B", avatar_data_url=data_url
            )
            preserved = store.save(first_name="C", last_name="D")
            self.assertEqual(
                preserved.avatar_sha256,
                first.avatar_sha256,
            )

            removed = store.save(
                first_name="C", last_name="D", remove_avatar=True
            )

            self.assertFalse(removed.avatar_configured)
            self.assertIsNone(store.avatar_file())
            self.assertEqual(list(store.avatar_directory.glob("avatar-*")), [])

    def test_rejects_mime_mismatch_and_excessive_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ProfileStore(Path(directory) / "profile.json")
            encoded = base64.b64encode(ONE_PIXEL_PNG).decode("ascii")
            with self.assertRaisesRegex(ProfileStoreError, "MIME"):
                store.save(
                    first_name="A",
                    last_name="B",
                    avatar_data_url=f"data:image/jpeg;base64,{encoded}",
                )

            oversized = bytearray(ONE_PIXEL_PNG)
            oversized[16:20] = (5000).to_bytes(4, "big")
            oversized_url = (
                "data:image/png;base64,"
                + base64.b64encode(oversized).decode("ascii")
            )
            with self.assertRaisesRegex(ProfileStoreError, "dimensions"):
                store.save(
                    first_name="A",
                    last_name="B",
                    avatar_data_url=oversized_url,
                )

    def test_rejects_tampered_avatar_metadata_and_control_characters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ProfileStore(Path(directory) / "profile.json")
            with self.assertRaisesRegex(ProfileStoreError, "control"):
                store.save(first_name="A\nB", last_name="")

            store.path.write_text(
                json.dumps(
                    {
                        "first_name": "A",
                        "last_name": "B",
                        "avatar": {
                            "filename": "../../secret.png",
                            "mime_type": "image/png",
                            "size": 1,
                            "sha256": "0" * 64,
                        },
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ProfileStoreError, "unsafe"):
                store.load()

    def test_replace_or_remove_recovers_from_a_missing_old_avatar(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = ProfileStore(Path(directory) / "profile.json")
            data_url = (
                "data:image/png;base64,"
                + base64.b64encode(ONE_PIXEL_PNG).decode("ascii")
            )
            store.save(first_name="A", last_name="B", avatar_data_url=data_url)
            avatar_path, _ = store.avatar_file()
            avatar_path.unlink()

            removed = store.save(
                first_name="A", last_name="B", remove_avatar=True
            )

            self.assertFalse(removed.avatar_configured)
            replaced = store.save(
                first_name="A", last_name="B", avatar_data_url=data_url
            )
            self.assertTrue(replaced.avatar_configured)


if __name__ == "__main__":
    unittest.main()
