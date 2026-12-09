"""Prevent imports from eroding the package's responsibility boundaries."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'deva_cli'
ALLOWED = {
    'core': {'core'},
    'infrastructure': {'infrastructure', 'core'},
    'capabilities': {'capabilities', 'infrastructure', 'core'},
    'application': {'application', 'capabilities', 'infrastructure', 'core'},
    'interfaces': {'interfaces', 'application', 'capabilities', 'infrastructure', 'core'},
}


class ArchitectureTests(unittest.TestCase):
    def test_imports_follow_layers_including_deferred_imports(self):
        for path in ROOT.rglob('*.py'):
            relative = path.relative_to(ROOT)
            if len(relative.parts) == 1:
                continue
            layer = relative.parts[0]
            self.assertIn(layer, ALLOWED)
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom):
                    self.assertEqual(node.level, 0, f'{relative}: use explicit absolute imports')
                    modules = [node.module or '']
                elif isinstance(node, ast.Import):
                    modules = [item.name for item in node.names]
                else:
                    continue
                for module in modules:
                    if module.startswith('deva_cli.'):
                        self.assertIn(module.split('.')[1], ALLOWED[layer], f'{relative}: {module}')

    def test_package_root_contains_only_launchers(self):
        self.assertEqual({p.name for p in ROOT.glob('*.py')}, {'__init__.py', '__main__.py'})
