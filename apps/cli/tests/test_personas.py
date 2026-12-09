import json
import unittest
from unittest.mock import patch

import test_desktop
from deva_cli.interfaces.cli import main
from deva_cli.infrastructure.desktop.desktop import Desktop, import_chat
from deva_cli.infrastructure.desktop.extensions import Extensions
from deva_cli.infrastructure.desktop.personas import bind_persona, list_personas, load_persona, selected_desktop_model
from deva_cli.infrastructure.models.provider import Provider
from deva_cli.infrastructure.persistence.session import Session


class PersonaTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def persona(self, ident="engineer", prompt="Verify evidence before answering", model="p:model:variant"):
        folder = self.home / "personas"
        folder.mkdir(exist_ok=True)
        file = folder / (ident + ".md")
        file.write_text(f"---\nname: {ident}\nmodel: {model}\ndescription: Technical role\n---\n{prompt}")
        return file

    def test_bind_and_restore_identity_and_model_snapshot(self):
        file = self.persona()
        session = Session(self.root)
        record = bind_persona(session, self.desktop, "engineer")
        self.assertEqual(record["name"], "engineer")
        session.save()
        self.persona(model="p:other-model", prompt="Updated prompt")
        restored = Session(self.root, session.id)
        self.assertEqual(bind_persona(restored, self.desktop)["prompt"], "Updated prompt")
        self.assertEqual(selected_desktop_model(self.desktop, None, restored)["model"], "model:variant")
        with self.assertRaisesRegex(ValueError, "cannot change"):
            bind_persona(restored, self.desktop, "other")
        with self.assertRaisesRegex(ValueError, "original"):
            bind_persona(restored, None)
        file.unlink()
        with self.assertRaises(FileNotFoundError):
            bind_persona(restored, self.desktop)

    def test_role_skill_and_memory_isolation(self):
        self.persona("engineer")
        self.persona("writer")
        for ident in ("engineering", "writing", "public", "off"):
            folder = self.home / "skills" / ident
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(f"---\nname: {ident}\n---\nInstructions")
        self.config["skills"] = {"roles": {"engineering": ["engineer"], "writing": ["writer"]},
                                 "enabled": {"off": False}}
        (self.home / "config.json").write_text(json.dumps(self.config))
        memory_dir = self.home / "personas/memory"
        memory_dir.mkdir()
        for ident in ("engineer", "writer"):
            (memory_dir / (ident + ".json")).write_text(json.dumps({"entries": [
                {"id": "r_" + ident, "title": ident, "type": "reference", "body": "private " + ident}]}))
        engineer = Extensions(self.desktop, self.root, load_persona(self.desktop, "engineer"))
        self.assertEqual({s["id"] for s in engineer.skills()}, {"engineering", "public"})
        self.assertIn("private engineer", engineer.memory_read(["r_engineer"]))
        self.assertNotIn("private writer", engineer.context())
        with self.assertRaises(ValueError):
            engineer.memory_read(["r_writer"])
        with self.assertRaises(ValueError):
            engineer.load_skill("writing")

    def test_persona_import_and_member_rejection(self):
        self.persona()
        data = {"id": "chat1", "personaId": "engineer", "focusRoot": str(self.root),
                "model": "p:model:variant", "messages": [{"role": "user", "content": "hello"}]}
        file = self.home / "data/chats/chat1.json"
        file.write_text(json.dumps(data))
        before = file.read_bytes()
        session = Session(self.root)
        import_chat(self.desktop, "chat1", session)
        self.assertEqual(session.persona["id"], "engineer")
        self.assertEqual(file.read_bytes(), before)
        other = self.root / "other-home"
        other.mkdir()
        with self.assertRaisesRegex(ValueError, "original"):
            bind_persona(session, Desktop(other))
        data["parentId"] = "parent"
        file.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "member"):
            import_chat(self.desktop, "chat1", Session(self.root))

    def test_invalid_paths_and_external_symlinks(self):
        self.persona()
        with self.assertRaises(ValueError):
            load_persona(self.desktop, "../escape")
        external = self.root / "external.md"
        external.write_text("private")
        (self.home / "personas/escape.md").symlink_to(external)
        with self.assertRaisesRegex(ValueError, "escapes"):
            load_persona(self.desktop, "escape")

    def test_cli_default_role_and_explicit_role_prompt(self):
        self.persona("general", "Default persona instruction")
        self.persona("engineer", "Engineer instruction")
        before = (self.home / "personas/engineer.md").read_bytes()
        self.assertEqual({p["id"] for p in list_personas(self.desktop)}, {"general", "engineer"})
        for extra, expected in (([], "Default persona instruction"), (["--persona", "engineer"], "Engineer instruction")):
            with patch.dict("os.environ", {}, clear=True), patch.object(Provider, "complete",
                    return_value={"role": "assistant", "content": "ok"}) as complete:
                self.assertEqual(main(["--deva-home", str(self.home), "--workspace", str(self.root), *extra, "hi"]), 0)
                self.assertIn(expected, complete.call_args.args[0][0]["content"])
        self.assertEqual((self.home / "personas/engineer.md").read_bytes(), before)

    def test_removed_preferred_model_falls_back(self):
        self.persona(model="missing:model")
        session = Session(self.root)
        bind_persona(session, self.desktop, "engineer")
        self.assertEqual(selected_desktop_model(self.desktop, None, session)["model"], "model:variant")
        with self.assertRaises(ValueError):
            selected_desktop_model(self.desktop, "missing:explicit", session)


if __name__ == "__main__":
    unittest.main()
