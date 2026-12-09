from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import threading
import unittest

import test_desktop
from deva_cli.capabilities.browser import Browser
from deva_cli.infrastructure.persistence.session import Session
from deva_cli.capabilities.tools import Tools


class BrowserConfigTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def test_url_boundary_denial_and_schema(self):
        browser = Browser(Session(self.root), lambda *_: False)
        self.assertIn("Denied", browser.execute('{"action":"open","url":"example.com"}'))
        self.assertIsNone(browser.context)
        self.assertEqual(browser.url("localhost:8000"), "http://localhost:8000")
        for url in ("javascript:alert(1)", "data:text/html,x", str(self.root.parent)):
            with self.assertRaises(ValueError):
                browser.url(url)
        with self.assertRaises(ValueError):
            browser.execute('{"action":"handoff"}')
        with self.assertRaises(ValueError):
            browser.execute('{"action":"open","new_tab":"yes"}')


@unittest.skipUnless(os.environ.get("DEVA_TEST_BROWSER") == "1" and importlib.util.find_spec("playwright"),
                     "set DEVA_TEST_BROWSER=1 with browser extra and Chromium installed")
class BrowserIntegrationTests(unittest.TestCase):
    setUp = test_desktop.DesktopTests.setUp

    def server(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'''<html><head><title>Browser fixture</title></head><body>
                    <label>Name <input aria-label="name" id="name"></label>
                    <button onclick="document.querySelector('#result').innerText='hello '+document.querySelector('#name').value">Apply</button>
                    <button onclick="window.open('/popup')">Popup</button>
                    <select aria-label="choice"><option value="a">A</option><option value="b">B</option></select>
                    <div id="result">waiting</div></body></html>''')
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def stop():
            server.shutdown()
            server.server_close()
            thread.join()
        self.addCleanup(stop)
        return f"http://127.0.0.1:{server.server_port}"

    def browser(self, session):
        browser = Browser(session, lambda *_: True)
        self.addCleanup(browser.close)
        return browser

    def call(self, browser, action, **args):
        return json.loads(browser.execute(json.dumps({"action": action, **args})))

    def ref(self, snapshot, label):
        return next(line.split("]")[0][1:] for line in snapshot["controls"] if label in line)

    def test_real_page_interaction_popups_screenshot_and_stale_refs(self):
        browser = self.browser(Session(self.root))
        snapshot = self.call(browser, "open", url=self.server())
        old = self.ref(snapshot, "name")
        snapshot = self.call(browser, "type", ref=old, text="CLI")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.call(browser, "type", ref=old, text="wrong")
        snapshot = self.call(browser, "click", ref=self.ref(snapshot, "Apply"))
        self.assertIn("hello CLI", snapshot["text"])
        snapshot = self.call(browser, "select", ref=self.ref(snapshot, "choice"), values=["b"])
        selected = self.call(browser, "evaluate", script="document.querySelector('select').value")
        self.assertEqual(selected["result"], "b")
        image = self.call(browser, "screenshot")
        self.assertEqual(Path(image["path"]).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        snapshot = self.call(browser, "snapshot")
        self.call(browser, "click", ref=self.ref(snapshot, "Popup"))
        tabs = self.call(browser, "tabs")
        self.assertEqual(len(tabs), 2)
        self.call(browser, "switch_tab", tab=tabs[0]["tab"])
        self.assertEqual(len(self.call(browser, "close_tab", tab=tabs[1]["tab"])), 1)
        tools = Tools(self.root, lambda *_: True)
        tools.browser = browser
        self.assertIn("browser", [s["function"]["name"] for s in tools.specs()])
        self.assertIn("Browser fixture", tools.execute("browser", '{"action":"snapshot"}'))
        browser.close()
        self.assertIsNone(browser.context)

    def test_persistent_profile_and_concurrent_use_guard(self):
        session = Session(self.root)
        url = self.server()
        browser = self.browser(session)
        self.call(browser, "open", url=url)
        self.call(browser, "evaluate", script="localStorage.setItem('fixture', 'retained')")
        other = self.browser(session)
        with self.assertRaisesRegex(RuntimeError, "busy"):
            other.start()
        other.close()
        browser.close()
        restored = self.browser(session)
        self.call(restored, "open", url=url)
        self.assertEqual(self.call(restored, "evaluate", script="localStorage.getItem('fixture')")["result"], "retained")
