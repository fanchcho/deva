import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, symlinkSync, existsSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { sharedMemoryPath } from '../lib/memory-file.mjs'
import { writeMemory, listMemories } from '../lib/memory.mjs'

test('memory root follows the shared resolver including AI_UPPER_HOME', () => {
  const root = mkdtempSync(join(tmpdir(), 'memory-root-'))
  const before = process.env.AI_UPPER_HOME
  try {
    process.env.AI_UPPER_HOME = root
    assert.equal(sharedMemoryPath('global', {}), join(root, 'memory.json'))
    assert.throws(() => sharedMemoryPath('project', { config: { sharedDevaHome: root } }, '../escape'), /MEMORY_INVALID_PROJECT/)
  } finally {
    if (before === undefined) delete process.env.AI_UPPER_HOME
    else process.env.AI_UPPER_HOME = before
  }
})

test('memory refuses symlinked scope ancestors before reading or writing', async () => {
  const base = mkdtempSync(join(tmpdir(), 'memory-links-'))
  const root = join(base, 'root'), outside = join(base, 'outside')
  mkdirSync(root); mkdirSync(outside); mkdirSync(join(outside, 'memory'))
  symlinkSync(outside, join(root, 'personas'), 'dir')
  const ctx = { config: { sharedDevaHome: root }, identityId: 'general' }
  await assert.rejects(listMemories('role', ctx), { code: 'DEVA_DIR_SYMLINK' })
  await assert.rejects(writeMemory({ scope: 'role', type: 'user', title: 'blocked' }, ctx), { code: 'DEVA_DIR_SYMLINK' })
  assert.equal(existsSync(join(outside, 'memory/general.json')), false)
})

test('new memory scope directories and files use private permissions', async () => {
  const root = join(mkdtempSync(join(tmpdir(), 'memory-mode-')), 'root')
  await writeMemory({ scope: 'role', type: 'user', title: 'private' }, { config: { sharedDevaHome: root }, identityId: 'general' })
  if (process.platform !== 'win32') {
    for (const path of [root, join(root, 'personas'), join(root, 'personas/memory')]) assert.equal(statSync(path).mode & 0o777, 0o700)
    assert.equal(statSync(join(root, 'personas/memory/general.json')).mode & 0o777, 0o600)
  }
})
