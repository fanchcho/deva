import { mkdirSync, readFileSync, realpathSync, rmdirSync, unlinkSync } from 'node:fs'
import { join } from 'node:path'
import { randomUUID } from 'node:crypto'
import { hostname } from 'node:os'
import { writeFileAtomic } from './atomic-write'

const held = new Map<string, { references: number; release: () => void }>()

/** Shared with Python data_lock.py. Never steal an existing lock, even after a crash. */
export function acquireDataHomeLock(home: string): () => void {
  mkdirSync(home, { recursive: true })
  const root = realpathSync(home)
  let entry = held.get(root)
  if (!entry) {
    entry = { references: 0, release: acquireDirectory(root) }
    held.set(root, entry)
  }
  entry.references++
  let released = false
  return () => {
    if (released) return
    released = true
    if (--entry.references === 0) {
      entry.release()
      held.delete(root)
    }
  }
}

function acquireDirectory(root: string): () => void {
  const directory = join(root, '.deva-writer-lock')
  try {
    mkdirSync(directory)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'EEXIST')
      throw new Error(`Deva 数据目录正在使用或遗留未释放的锁 / data directory busy or unreleased lock: ${directory}`)
    throw error
  }
  const owner = join(directory, 'owner.json')
  const token = randomUUID()
  // A partial owner write must fail closed; do not guess that it is safe to remove.
  writeFileAtomic(owner, JSON.stringify({ version: 1, token, pid: process.pid, host: hostname(), runtime: 'desktop' }))
  let released = false
  return () => {
    if (released) return
    if (JSON.parse(readFileSync(owner, 'utf8')).token !== token)
      throw new Error('Deva data directory lock ownership changed')
    unlinkSync(owner)
    rmdirSync(directory)
    released = true
  }
}
