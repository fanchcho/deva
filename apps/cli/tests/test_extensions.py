import hashlib
import json
from pathlib import Path
import sys
import unittest

import test_desktop
from deva_cli.core.agent import run_turn
from deva_cli.infrastructure.desktop.extensions import Extensions, frontmatter
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.capabilities.tools import Tools


class ExtensionTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def skill(self, ident="demo", text="---\nname: Demo\ndescription: Inspect code\n---\nRead references/help.md"):
        folder = self.home / "skills" / ident
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(text)
        return folder

    def test_frontmatter_desktop_subset(self):
        data, body = frontmatter('\ufeff---\nname: "a\\\"b"\nallowed-tools: [read_file, grep]\nmetadata:\n  author: dev\nlist:\n  - one\n  - two\n---\n\nBody')
        self.assertEqual(data, {"name": 'a"b', "allowed-tools": ["read_file", "grep"],
                                "metadata": {"author": "dev"}, "list": ["one", "two"]})
        self.assertEqual(body, "Body")
        self.assertEqual(frontmatter("---\nname: open"), ({}, "---\nname: open"))

    def test_skill_visibility_and_resource_read_boundary(self):
        folder = self.skill()
        (folder / "help.md").write_text("reference")
        self.skill("off")
        self.skill("private")
        self.config["skills"] = {"enabled": {"off": False}, "roles": {"private": ["role-a"]}}
        (self.home / "config.json").write_text(json.dumps(self.config))
        workspace = self.root / "project"
        workspace.mkdir()
        ext = Extensions(self.desktop, workspace)
        tools = Tools(workspace, lambda *_: True, extensions=ext)
        self.assertEqual([s["id"] for s in ext.skills()], ["demo"])
        resource = json.dumps({"path": str(folder / "help.md")})
        self.assertIn("outside workspace", tools.execute("read_file", resource))
        self.assertIn("Read references", tools.execute("skill", '{"name":"Demo"}'))
        self.assertEqual(tools.execute("read_file", resource), "reference")
        self.assertIn("outside workspace", tools.execute("write_file", json.dumps({"path": str(folder / "help.md"), "content": "changed"})))
        (folder / "escape").symlink_to(self.home / "config.json")
        self.assertIn("outside workspace", tools.execute("read_file", json.dumps({"path": str(folder / "escape")})))
        self.assertIn("not available", tools.execute("skill", '{"name":"private"}'))

    def test_memory_index_full_read_and_project_scope(self):
        normalized = str(self.root.resolve()).rstrip("/\\")
        if sys.platform in ("darwin", "win32"):
            normalized = normalized.lower()
        key = hashlib.sha1(normalized.encode()).hexdigest()[:24]
        project = self.home / "projects" / key
        project.mkdir(parents=True)
        (project / "memory.json").write_text(json.dumps({"entries": [
            {"id": "p_1", "title": "Project", "type": "project", "body": "project body"}]}))
        memory = self.home / "memory.json"
        memory.write_text(json.dumps({"entries": [
            {"id": "m_1", "title": "Rule", "type": "feedback", "body": "Always test"}]}))
        before = memory.read_bytes()
        ext = Extensions(self.desktop, self.root)
        index = json.loads(ext.memory_read())
        self.assertEqual(index[0]["body"], "Always test")
        self.assertNotIn("body", index[1])
        self.assertEqual(json.loads(ext.memory_read(["p_1"]))[0]["body"], "project body")
        with self.assertRaises(ValueError):
            ext.memory_read(["r_private"])
        self.assertEqual(memory.read_bytes(), before)

    def test_extensions_are_injected_and_tools_execute_in_loop(self):
        self.skill()
        observed = []
        class Model:
            def complete(self, messages, specs):
                observed.append((messages, specs))
                if len(observed) == 1:
                    return {"role": "assistant", "tool_calls": [{"id": "s", "type": "function",
                        "function": {"name": "skill", "arguments": '{"name":"demo"}'}}]}
                return {"role": "assistant", "content": "done"}
        tools = Tools(self.root, lambda *_: True, extensions=Extensions(self.desktop, self.root))
        run_turn(Session(self.root), Model(), tools, "inspect", lambda _: None)
        self.assertIn("Inspect code", observed[0][0][0]["content"])
        self.assertIn("skill", [t["function"]["name"] for t in observed[0][1]])
        self.assertIn("Read references", observed[1][0][-1]["content"])

    def test_search_glob_grep_ignore_and_escape(self):
        tools = Tools(self.root, lambda *_: True)
        (self.root / "src").mkdir()
        (self.root / "src/a.py").write_text("needle\nNEEDLE\n")
        (self.root / "src/b.ts").write_text("needle")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules/hidden.py").write_text("needle")
        found = tools.execute("glob", '{"pattern":"**/*.{py,ts}"}')
        self.assertIn("src/a.py", found)
        self.assertIn("src/b.ts", found)
        self.assertNotIn("hidden.py", found)
        found = tools.execute("grep", '{"pattern":"needle","glob":"*.py","ignore_case":true}')
        self.assertIn("a.py:2:NEEDLE", found)
        self.assertNotIn("b.ts", found)
        self.assertIn("outside workspace", tools.execute("glob", '{"pattern":"*","path":".."}'))
        self.assertIn("invalid argument", tools.execute("grep", '{"pattern":"x","ignore_case":"yes"}'))
        self.assertIn("Tool error", tools.execute("grep", '{"pattern":"["}'))


if __name__ == "__main__":
    unittest.main()
