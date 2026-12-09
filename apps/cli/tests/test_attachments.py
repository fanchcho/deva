import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import unittest

import test_desktop
import test_cli
from deva_cli.core.attachments import attach_prompt, binary_part
from deva_cli.infrastructure.desktop.desktop import import_chat
from deva_cli.infrastructure.desktop.desktop_sync import desktop_messages, sync_session
from deva_cli.infrastructure.models.protocols import request_body
from deva_cli.infrastructure.persistence.session import Session

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6kKkAAAAASUVORK5CYII=")
PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF"


class AttachmentTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp
    server = test_cli.CliTests.server
    run_cli = test_cli.CliTests.run_cli

    def test_cli_attachment_reaches_model_and_persists(self):
        self.workspace = self.root
        (self.root / "picture.png").write_bytes(PNG)
        url, requests = self.server([(200, {"choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": "image received"}}]})])
        result = self.run_cli(url, "--attach", "picture.png", "inspect image")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests[0]["messages"][-1]["content"][1]["type"], "image_url")
        path = next((self.root / ".deva/cli/sessions").glob("*.json"))
        session = Session(self.root, path.stem)
        self.assertEqual(session.messages[0]["content"][1]["data"], base64.b64encode(PNG).decode())

    def test_image_text_folder_and_binary_path(self):
        (self.root / "picture.png").write_bytes(PNG)
        (self.root / "notes.md").write_text("notes 中文")
        (self.root / "data.bin").write_bytes(b"\0\1\2")
        parts = attach_prompt(self.root, "inspect", ["picture.png", "notes.md", "data.bin", "desktop"])
        self.assertEqual(parts[1]["type"], "image")
        self.assertIn("notes 中文", parts[2]["text"])
        self.assertIn("[附件文件路径]", parts[3]["text"])
        self.assertIn("[附件文件夹]", parts[4]["text"])
        for adapter in ("openai", "anthropic", "responses"):
            body = request_body(adapter, "model", [{"role": "user", "content": parts}], [], None)
            if adapter == "openai":
                self.assertIn("data:image/png;base64,", body["messages"][0]["content"][1]["image_url"]["url"])
            elif adapter == "anthropic":
                self.assertEqual(body["messages"][0]["content"][1]["source"]["data"], base64.b64encode(PNG).decode())
            else:
                self.assertEqual(body["input"][0]["content"][1]["type"], "input_image")

    def test_pdf_supported_protocols_and_rejected_chat(self):
        (self.root / "doc.pdf").write_bytes(PDF)
        messages = [{"role": "user", "content": attach_prompt(self.root, "", ["doc.pdf"])}]
        body = request_body("responses", "model", messages, [], None)
        self.assertEqual(body["input"][0]["content"][1]["filename"], "doc.pdf")
        body = request_body("anthropic", "model", messages, [], None)
        self.assertEqual(body["messages"][0]["content"][1]["type"], "document")
        with self.assertRaisesRegex(ValueError, "PDF input requires"):
            request_body("openai", "model", messages, [], None)

    def test_desktop_blob_import_resume_and_media_append(self):
        encoded = base64.b64encode(PNG).decode()
        blob = hashlib.sha256(encoded.encode()).hexdigest()
        directory = self.home / "data/media"
        directory.mkdir()
        (directory / blob).write_bytes(PNG)
        source = self.home / "data/chats/media.json"
        source.write_text(json.dumps({"id": "media", "messages": [{"role": "user", "content": [
            {"type": "text", "text": "inspect"}, {"type": "image", "mediaType": "image/png", "blob": blob}]}]}))
        original = source.read_bytes()
        session = Session(self.root)
        import_chat(self.desktop, "media", session)
        session.save()
        session = Session(self.root, session.id)
        self.assertEqual(session.messages[0]["content"][1]["data"], encoded)
        self.assertEqual(source.read_bytes(), original)
        session.messages.append({"role": "user", "content": [binary_part({"type": "document", "mediaType": "application/pdf",
            "data": base64.b64encode(PDF).decode(), "name": "doc.pdf"})]})
        session.save()
        self.assertEqual(sync_session(self.desktop, session, True)["appended"], 1)
        new = json.loads(source.read_text())
        self.assertEqual(new["messages"][0]["content"][1]["blob"], blob)
        self.assertEqual(new["messages"][-1]["content"][0]["data"], base64.b64encode(PDF).decode())
        imported = Session(self.root)
        import_chat(self.desktop, "media", imported)
        self.assertEqual(imported.messages, session.messages)
        script = ("import {getSession} from './apps/desktop/src/main/services/chat-store.ts';"
                  "console.log(JSON.stringify(getSession('media').messages));")
        run = subprocess.run(["node", "--experimental-strip-types", "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON",
            "--import", "./apps/desktop/test/support/register.mjs", "--input-type=module", "-e", script],
            cwd=Path(__file__).resolve().parents[3], env=dict(os.environ, DEVA_HOME=str(self.home)),
            capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        loaded = json.loads(run.stdout)
        self.assertEqual(loaded[0]["content"][1]["data"], encoded)
        self.assertEqual(loaded[-1]["content"][0]["data"], base64.b64encode(PDF).decode())

    def test_corrupt_blob_mime_escape_and_size_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "media type"):
            binary_part({"type": "image", "mediaType": "image/jpeg", "data": base64.b64encode(PNG).decode()})
        blob = "a" * 64
        folder = self.home / "data/media"
        folder.mkdir()
        (folder / blob).write_bytes(PNG)
        with self.assertRaisesRegex(ValueError, "corrupt"):
            binary_part({"type": "image", "mediaType": "image/png", "blob": blob}, self.desktop)
        with self.assertRaisesRegex(ValueError, "reference"):
            binary_part({"type": "image", "blob": "../config.json"}, self.desktop)
        (self.root / "escape").symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "outside"):
            attach_prompt(self.root, "", ["escape"])
        with self.assertRaisesRegex(ValueError, "size limit"):
            binary_part({"type": "image", "mediaType": "image/png", "data": base64.b64encode(PNG + b"x" * (5 * 1024 * 1024)).decode()})

    def test_attachment_sync_rejects_unsupported_content(self):
        with self.assertRaises(ValueError):
            desktop_messages([{"role": "user", "content": [{"type": "audio", "data": "x"}]}])
