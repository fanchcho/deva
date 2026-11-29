import { join, dirname, relative, sep } from 'node:path'
import { lstatSync } from 'node:fs'
import { readStrictText, writeAtomic, ensurePrivateDirectory, resolveDevaRoot } from './deva-fs.mjs'
import { markCorrupt, assertWritable } from './corrupt-files.mjs'

export function sharedMemoryPath(scope, ctx, key) {
  const root = resolveDevaRoot(ctx.config)
  if (scope === 'role') {
    const id = ctx.identityId === 'deva' ? 'general' : ctx.identityId
    if (!id) return null
    if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(id)) throw new Error('MEMORY_INVALID_PERSONA')
    return join(root, 'personas', 'memory', `${id}.json`)
  }
  if (scope === 'project') {
    if (key && !/^[a-f0-9]{24}$/.test(key)) throw new Error('MEMORY_INVALID_PROJECT')
    return key ? join(root, 'projects', key, 'memory.json') : null
  }
  return join(root, 'memory.json')
}

// 逐层检查共享根及作用域目录，不能仅检查最终文件而穿过中间软链。
function checkDirectories(path, ctx, create = false) {
  const root = resolveDevaRoot(ctx.config)
  const parts = relative(root, dirname(path)).split(sep).filter(Boolean)
  let directory = root
  for (const part of ['', ...parts]) {
    if (part) directory = join(directory, part)
    if (!create) {
      try { lstatSync(directory) } catch (error) { if (error.code === 'ENOENT') return; throw error }
    }
    ensurePrivateDirectory(directory)
  }
}

// Each operation owns its snapshot; compare under the existing file lock before rename.
export function fileMemoryStore(path, scope, ctx) {
  let raw, document
  return {
    path,
    async get() {
      checkDirectories(path, ctx)
      assertWritable(path)
      raw = readStrictText(path)?.raw ?? null
      try {
        document = raw === null ? { version: 2, ...(scope === 'project' ? { root: ctx.workspaceDir } : scope === 'role' ? { personaId: ctx.identityId === 'deva' ? 'general' : ctx.identityId } : {}), entries: [] } : JSON.parse(raw)
        if (!document || !Array.isArray(document.entries)) throw new Error('MEMORY_INVALID_FILE')
        return document.entries
      } catch (error) { throw markCorrupt(path, Object.assign(new Error('记忆文件损坏，只读保护；请恢复原文件后重启插件'), { code: 'MEMORY_CORRUPT', cause: error })) }
    },
    async set(_key, entries) {
      if (raw === undefined) await this.get()
      checkDirectories(path, ctx, true)
      writeAtomic(path, JSON.stringify({ ...document, version: 2, entries }, null, 2), { expectedRaw: raw })
    },
  }
}
