import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { executeTool } from '../lib/tools.mjs'

test('read_file enforces the declared 2000 line limit at execution', async () => {
  const workspaceDir = mkdtempSync(join(tmpdir(), 'read-limit-'))
  writeFileSync(join(workspaceDir, 'lines.txt'), Array(2001).fill('x').join('\n'))
  const output = await executeTool('read_file', { path: 'lines.txt', limit: 2001 }, { workspaceDir })
  assert.match(output, /2000→x/)
  assert.doesNotMatch(output, /2001→x/)
})
