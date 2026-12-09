import js from '@eslint/js'
import globals from 'globals'
export default [
  { ignores: ['sdk/**', 'node_modules/**', 'out/**'] },
  js.configs.recommended,
  { files: ['**/*.mjs'], languageOptions: { ecmaVersion: 2023, globals: globals.node }, rules: {
    'no-unused-vars': ['error', { argsIgnorePattern: '^_', caughtErrors: 'none' }],
    'no-irregular-whitespace': ['error', { skipRegExps: true, skipStrings: true, skipTemplates: true }],
  } },
  { files: ['client.mjs'], languageOptions: { globals: globals.browser } },
]
