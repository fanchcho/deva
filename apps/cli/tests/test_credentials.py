import base64
import contextlib
import io
from importlib.util import find_spec
import json
import subprocess
import unittest
from unittest.mock import patch

import test_desktop
from deva_cli.interfaces.cli import main
from deva_cli.infrastructure.desktop.credentials import Credentials, CredentialError, system_password
from deva_cli.infrastructure.mcp_client import configured_servers
from deva_cli.infrastructure.models.provider import Provider


@unittest.skipUnless(find_spec('cryptography'),
                     "install the credentials extra for cipher integration tests")
class CredentialTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def ciphertext(self, prefix="v11", password="fixture-key", rounds=1):
        # Independent Node crypto implementation of Chromium 130's PBKDF2/CBC wire format.
        script = """
const {pbkdf2Sync,createCipheriv}=require('node:crypto');
const [prefix,password,rounds]=process.argv.slice(1);
const c=createCipheriv('aes-128-cbc',pbkdf2Sync(password,'saltysalt',Number(rounds),16,'sha1'),Buffer.alloc(16,32));
process.stdout.write(Buffer.concat([Buffer.from(prefix),c.update('fixture-token-中文','utf8'),c.final()]).toString('base64'));
"""
        return subprocess.check_output(["node", "-e", script, prefix, password, str(rounds)], text=True).strip()

    def secrets(self, value, key="p"):
        (self.home / "secrets.json").write_text(json.dumps({key: value}))

    def test_linux_and_mac_ciphertext_matches_chromium_parameters(self):
        for platform, prefix, password, rounds in (("linux", "v11", "fixture-key", 1),
                ("linux", "v10", "peanuts", 1), ("darwin", "v10", "fixture-key", 1003)):
            self.secrets(self.ciphertext(prefix, password, rounds))
            with patch("deva_cli.infrastructure.desktop.credentials.sys.platform", platform), patch(
                    "deva_cli.infrastructure.desktop.credentials.system_password", return_value=password.encode()):
                self.assertEqual(Credentials(self.desktop).get("p"), "fixture-token-中文")

    def test_windows_profile_key_is_unwrapped_then_aes_gcm_decrypted(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key, nonce = bytes(range(32)), bytes(range(12))
        (self.home / "Local State").write_text(json.dumps({"os_crypt": {
            "encrypted_key": base64.b64encode(b"DPAPIwrapped-key").decode()}}))
        self.secrets(base64.b64encode(b"v10" + nonce + AESGCM(key).encrypt(nonce, b"test-token", None)).decode())
        with patch("deva_cli.infrastructure.desktop.credentials.sys.platform", "win32"), patch(
                "deva_cli.infrastructure.desktop.credentials.unprotect", return_value=key) as unwrap:
            self.assertEqual(Credentials(self.desktop, self.home).get("p"), "test-token")
            unwrap.assert_called_once_with(b"wrapped-key")

    def test_cli_auth_and_mcp_secret_refs_use_same_store_without_plaintext_files(self):
        encrypted = self.ciphertext()
        (self.home / "secrets.json").write_text(json.dumps({"p": encrypted, "mcp:s:key": encrypted}))
        (self.home / "mcp.json").write_text(json.dumps({"mcpServers": {"s": {"transport": "http",
            "url": "http://localhost", "headers": {"Authorization": {"secretRef": "key"}}}}}))
        self.config["mcp"] = {"enabled": {"s": True}}
        (self.home / "config.json").write_text(json.dumps(self.config))
        observed = []
        def complete(instance, *_):
            observed.append(instance.api_key)
            return {"role": "assistant", "content": "ok"}
        output = io.StringIO()
        with patch.dict("os.environ", {}, clear=True), patch("deva_cli.infrastructure.desktop.credentials.system_password", return_value=b"fixture-key"), \
                patch.object(Provider, "complete", complete), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            self.assertEqual(main(["--deva-home", str(self.home), "--workspace", str(self.root), "hi"]), 0)
            self.assertEqual(configured_servers(self.desktop, None)[0]["headers"]["Authorization"], "fixture-token-中文")
        self.assertEqual(observed, ["fixture-token-中文"])
        self.assertNotIn("fixture-token", output.getvalue())
        for p in self.root.rglob("*.json"):
            self.assertNotIn("fixture-token", p.read_text())

    def test_invalid_or_wrong_password_fails_closed_and_refreshes_secret_file(self):
        self.secrets(self.ciphertext())
        with patch("deva_cli.infrastructure.desktop.credentials.system_password", return_value=b"wrong"):
            with self.assertRaises(CredentialError):
                Credentials(self.desktop).get("p")
        reader = Credentials(self.desktop)
        self.secrets("not-ciphertext")
        with self.assertRaises(CredentialError):
            reader.get("p")
        self.secrets("")
        self.assertIsNone(reader.get("p"))

    def test_os_lookup_is_targeted_and_macos_only_falls_back_for_missing_entry(self):
        with patch("deva_cli.infrastructure.desktop.credentials.sys.platform", "linux"), patch(
                "deva_cli.infrastructure.desktop.credentials.command_output", return_value=b"fixture-key") as command:
            system_password("@deva/desktop", "gnome_libsecret")
            command.assert_called_once_with(["secret-tool", "lookup", "application", "@deva/desktop"])
        with patch("deva_cli.infrastructure.desktop.credentials.sys.platform", "darwin"), patch(
                "deva_cli.infrastructure.desktop.credentials.command_output", side_effect=[None, b"legacy-key"]) as command:
            self.assertEqual(system_password("Deva", ""), b"legacy-key")
            self.assertEqual(command.call_count, 2)
        with patch("deva_cli.infrastructure.desktop.credentials.sys.platform", "darwin"), patch(
                "deva_cli.infrastructure.desktop.credentials.command_output", side_effect=CredentialError("denied")) as command:
            with self.assertRaises(CredentialError):
                system_password("Deva", "")
            self.assertEqual(command.call_count, 1)
