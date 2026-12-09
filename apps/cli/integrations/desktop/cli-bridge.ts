/** Local authenticated storage access. Desktop remains the only writer and cache owner. */
import { createServer } from 'node:http'
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto'
import { readFileSync, realpathSync, unlinkSync } from 'node:fs'
import { isAbsolute, join, relative } from 'node:path'
import { getConfig, getDevaHome, setConfig } from '../../../desktop/src/main/services/config'
import { ensureSession, getSession, listSessions, save, type StoredSession } from '../../../desktop/src/main/services/chat-store'
import { publishChatEvent, publishSessionsChanged, publishStepSaved } from '../../../desktop/src/main/services/chat-bus'
import { deleteMemory, writeMemory, type MemoryScope, type MemoryInput } from '../../../desktop/src/main/services/memory'
import { writeFileAtomic } from './atomic-write'
import type { Message } from '../../../desktop/src/main/providers/types'
import { isSubagentBusy, loadSubagent, saveSubagent, type SubagentRecord } from '../../../desktop/src/main/services/subagent-store'

type HistoryLocked = (id: string) => boolean
type Snapshot = { data: StoredSession; revision: string }
type Receipt = { request: string }
type SharedSession = StoredSession & { cliReceipts?: Record<string, Receipt> }

function hash(value: unknown): string {
  return createHash('sha256').update(JSON.stringify(value)).digest('hex')
}

function ident(value: unknown): string {
  if (typeof value !== 'string' || !/^[A-Za-z0-9_-]{1,120}$/.test(value)) throw new Error('invalid session ID')
  return value
}

function snapshot(id: string, historyLocked: HistoryLocked): Snapshot {
  if (historyLocked(id)) throw new Error('desktop session busy')
  const data = getSession(id)
  if (!data) throw new Error('desktop session not found')
  return { data, revision: hash(data) }
}

function checkMessages(value: unknown): asserts value is Message[] {
  if (!Array.isArray(value)) throw new Error('invalid messages')
  const pending = new Set<string>()
  const used = new Set<string>()
  for (const message of value) {
    if (!message || !['user', 'assistant'].includes(message.role)) throw new Error('invalid message role')
    if (message.role === 'assistant' && pending.size) throw new Error('incomplete tool results')
    if (typeof message.content === 'string') {
      if (pending.size) throw new Error('incomplete tool results')
      continue
    }
    if (!Array.isArray(message.content)) throw new Error('invalid content')
    for (const part of message.content) {
      if (part.type === 'tool_use' && message.role === 'assistant') {
        if (!part.id || used.has(part.id) || typeof part.name !== 'string') throw new Error('invalid tool ID')
        used.add(part.id)
        pending.add(part.id)
      } else if (part.type === 'tool_result' && message.role === 'user') {
        if (!pending.delete(part.toolUseId) || typeof part.content !== 'string') throw new Error('orphan tool result')
      } else if (part.type === 'text' && typeof part.text === 'string') {
        if (message.role === 'user' && pending.size) throw new Error('incomplete tool results')
      } else if (!['image', 'document'].includes(part.type) || typeof part.data !== 'string' || typeof part.mediaType !== 'string') {
        throw new Error('invalid content block')
      }
    }
  }
  if (pending.size) throw new Error('incomplete tool results')
}

function writeSession(input: Record<string, unknown>, historyLocked: HistoryLocked): Snapshot {
  const id = ident(input.id)
  if (historyLocked(id)) throw new Error('desktop session busy')
  const token = ident(input.token)
  if (!Array.isArray(input.messages)) throw new Error('invalid messages')
  const request = hash(input)
  if (input.members !== undefined && (!Array.isArray(input.members) || input.members.length > 100 || input.members.some(
    (member) => !member || typeof member.name !== 'string' || typeof member.duty !== 'string' || !/^[A-Za-z0-9_-]{1,120}$/.test(member.sessionId))))
    throw new Error('invalid members')
  let session = getSession(id) as SharedSession | undefined
  const receipt = session?.cliReceipts?.[token]
  if (receipt) {
    if (receipt.request !== request) throw new Error('sync token reused with different content')
    save(id)
    verifySessionSaved(id, token, request)
    return snapshot(id, historyLocked)
  }
  if (session ? hash(session) !== input.revision : input.revision !== null) throw new Error('desktop session changed')
  checkMessages([...(session?.messages ?? []), ...input.messages])
  if (!session) {
    if (typeof input.workspace !== 'string' || !isAbsolute(input.workspace)) throw new Error('invalid workspace')
    session = ensureSession(id, { focusRoot: input.workspace,
      personaId: typeof input.personaId === 'string' ? input.personaId : undefined,
      model: typeof input.model === 'string' ? input.model : undefined })
    session.title = typeof input.title === 'string' ? input.title : 'CLI conversation'
    if (input.parentId) session.parentId = ident(input.parentId)
  }
  session.messages.push(...input.messages)
  session.updatedAt = Date.now()
  session.archived = false
  session.lastInputTokens = 0
  if (input.members !== undefined) session.members = input.members as StoredSession['members']
  session.cliReceipts = { ...session.cliReceipts, [token]: { request } }
  const keys = Object.keys(session.cliReceipts)
  for (const old of keys.slice(0, -128)) delete session.cliReceipts[old]
  save(id)
  // chat-store's historical save API swallows IO errors. Verify the receipt before acknowledging.
  // Keep the receipt in memory even on IO failure. The chat may already be durable while
  // its index is not; rolling back only the cache would make the next retry duplicate/conflict.
  verifySessionSaved(id, token, request)
  publishSessionsChanged()
  publishStepSaved(id)
  // Existing clients reload history for out-of-turn member reports.
  publishChatEvent({ turnId: '', sessionId: id, event: { type: 'member_report' } })
  return snapshot(id, historyLocked)
}

function verifySessionSaved(id: string, token: string, request: string): void {
  const directory = join(getDevaHome(), 'data/chats')
  const stored = JSON.parse(readFileSync(join(directory, `${id}.json`), 'utf8'))
  const index = JSON.parse(readFileSync(join(directory, '_index.json'), 'utf8'))
  if (stored.cliReceipts?.[token]?.request !== request ||
      !Array.isArray(index) || !index.some(row => row.id === id && row.updatedAt === stored.updatedAt))
    throw new Error('session persistence failed')
}

function readData(path: unknown): unknown {
  if (path === 'config.json') return getConfig()
  if (typeof path !== 'string' || !/^(mcp\.json|tasks\.json|memory\.json|personas\/memory\/[\w.-]+\.json|projects\/[a-f0-9]+\/memory\.json)$/.test(path))
    throw new Error('unsupported data path')
  const home = realpathSync(getDevaHome())
  let file: string
  try { file = realpathSync(join(home, path)) } catch { return null }
  if (relative(home, file).startsWith('..') || isAbsolute(relative(home, file))) throw new Error('data path escapes home')
  return JSON.parse(readFileSync(file, 'utf8'))
}

export function cliStorageOperation(operation: string, input: Record<string, unknown>, historyLocked: HistoryLocked): unknown {
  if (operation === 'subagent_read' || operation === 'subagent_write') {
    const record = input.record as SubagentRecord | undefined
    const sessionId = ident(record?.sessionId ?? input.sessionId)
    const id = ident(record?.id ?? input.id)
    if (historyLocked(sessionId) || isSubagentBusy(sessionId, id)) throw new Error('desktop subagent busy')
    const current = loadSubagent(sessionId, id)
    if (!record) return current ? { data: current, revision: hash(current) } : null
    checkMessages(record.messages)
    if (!Array.isArray(record.tools) || !Array.isArray(record.toolIds) || typeof record.system !== 'string')
      throw new Error('invalid subagent record')
    // Retry after a lost response: saveSubagent updates only updatedAt in the submitted record.
    const same = current && hash({ ...current, updatedAt: 0 }) === hash({ ...record, updatedAt: 0 })
    if (!same && (current ? hash(current) : null) !== input.revision) throw new Error('desktop subagent changed')
    saveSubagent(record)
    const persisted = JSON.parse(readFileSync(join(getDevaHome(), 'data/subagents', sessionId, `${id}.json`), 'utf8'))
    const index = JSON.parse(readFileSync(join(getDevaHome(), 'data/subagents', sessionId, '_index.json'), 'utf8'))
    if (persisted.updatedAt !== record.updatedAt || !Array.isArray(index) || !index.some(row => row.id === id && row.updatedAt === persisted.updatedAt))
      throw new Error('subagent persistence failed')
    return { data: record, revision: hash(record) }
  }
  if (operation === 'snapshot') return snapshot(ident(input.id), historyLocked)
  if (operation === 'sessions') return listSessions()
  if (operation === 'write') return writeSession(input, historyLocked)
  if (operation === 'read') return readData(input.path)
  if (operation === 'config') {
    const current = getConfig()
    if (hash(current) !== input.revision) throw new Error('desktop config changed')
    if (!input.patch || typeof input.patch !== 'object' || Array.isArray(input.patch)) throw new Error('invalid config patch')
    setConfig(input.patch as Record<string, unknown>)
    return { data: getConfig(), revision: hash(getConfig()) }
  }
  if (operation === 'config_snapshot') return { data: getConfig(), revision: hash(getConfig()) }
  if (operation === 'memory') {
    const scope = input.scope as MemoryScope
    if (!scope || !['global', 'role', 'project'].includes(scope.kind)) throw new Error('invalid memory scope')
    if (scope.kind === 'role' && !/^[\w.-]+$/.test(scope.personaId)) throw new Error('invalid persona')
    if (scope.kind === 'project' && (typeof scope.root !== 'string' || !isAbsolute(scope.root))) throw new Error('invalid project root')
    const id = typeof input.id === 'string' ? input.id : undefined
    if (input.delete) return { ok: true, deleted: id ? !!deleteMemory(id, scope) : false }
    return writeMemory(input.value as MemoryInput, id, scope)
  }
  throw new Error('unsupported CLI operation')
}

export async function startCliBridge(historyLocked: HistoryLocked): Promise<() => void> {
  const home = getDevaHome()
  const file = join(home, '.cli-bridge.json')
  const token = randomBytes(32).toString('hex')
  const server = createServer(async (request, response) => {
    response.setHeader('Content-Type', 'application/json')
    response.setHeader('Cache-Control', 'no-store')
    const provided = Buffer.from(request.headers.authorization ?? '')
    const expected = Buffer.from(`Bearer ${token}`)
    if (request.method !== 'POST' || request.url !== '/' || request.headers.origin ||
        provided.length !== expected.length || !timingSafeEqual(provided, expected)) {
      response.writeHead(403).end('{"error":"forbidden"}')
      return
    }
    try {
      const chunks: Buffer[] = []
      let bytes = 0
      for await (const chunk of request) {
        bytes += chunk.length
        if (bytes > 64 * 1024 * 1024) throw new Error('request too large')
        chunks.push(chunk)
      }
      const { operation, input } = JSON.parse(Buffer.concat(chunks).toString('utf8'))
      const result = cliStorageOperation(operation, input ?? {}, historyLocked)
      response.end(JSON.stringify({ result }))
    } catch (error) {
      const message = error instanceof Error ? error.message : 'operation failed'
      response.writeHead(409).end(JSON.stringify({ error: message.startsWith('desktop ') ? message : 'CLI storage operation rejected' }))
    }
  })
  server.requestTimeout = 30_000
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('CLI bridge failed to listen')
  try {
    writeFileAtomic(file, JSON.stringify({ version: 1, port: address.port, token, pid: process.pid }), 0o600)
  } catch (error) {
    server.close()
    throw error
  }
  const close = (): void => {
    server.close()
    try { if (JSON.parse(readFileSync(file, 'utf8')).token === token) unlinkSync(file) } catch { /* already removed */ }
  }
  process.once('exit', close)
  return close
}
