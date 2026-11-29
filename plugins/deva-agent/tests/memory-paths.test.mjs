import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, symlinkSync, existsSync, statSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { join } from 'node:path'
import { resolveDevaRoot } from '../lib/deva-home.mjs'
import { desktopDiagnostics } from '../lib/desktop-diagnostics.mjs'
import { sharedMemoryPath } from '../lib/memory-file.mjs'
import { writeMemory, listMemories } from '../lib/memory.mjs'

test('memory root follows the shared resolver and ignores AI_UPPER_HOME', () => {
  const root = mkdtempSync(join(tmpdir(), 'memory-root-'))
  const ignored = mkdtempSync(join(tmpdir(), 'ignored-home-'))
  const before = process.env.AI_UPPER_HOME
  const beforeDeva = process.env.DEVA_HOME
  try {
    process.env.AI_UPPER_HOME = ignored
    process.env.DEVA_HOME = root
    assert.equal(sharedMemoryPath('global', {}), join(root, 'memory.json'))
    assert.equal(resolveDevaRoot(), root)
    assert.equal(JSON.parse(desktopDiagnostics()).source, 'DEVA_HOME')
    assert.equal(sharedMemoryPath('global', { config: { sharedDevaHome: ignored } }), join(ignored, 'memory.json'))
    delete process.env.DEVA_HOME
    assert.equal(sharedMemoryPath('global', {}), join(homedir(), '.deva', 'memory.json'))
    assert.equal(resolveDevaRoot(), join(homedir(), '.deva'))
    assert.throws(() => sharedMemoryPath('project', { config: { sharedDevaHome: root } }, '../escape'), /MEMORY_INVALID_PROJECT/)
  } finally {
    if (beforeDeva === undefined) delete process.env.DEVA_HOME
    else process.env.DEVA_HOME = beforeDeva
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
