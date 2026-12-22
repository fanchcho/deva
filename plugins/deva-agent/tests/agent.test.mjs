import fs from 'node:fs'
import { syncBuiltinESMExports } from 'node:module'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createServer } from 'node:http'
import { runAgentTurn } from '../lib/loop.mjs'
import { createAgentDefinition } from '../lib/agent.mjs'
import { saveModelSelection } from '../lib/model-selection.mjs'
import { writeMemory } from '../lib/memory.mjs'
import { isolatedDevaHome } from './support/deva-home.mjs'

// 这些用例跑真实 Agent：身份文件要落在临时根，不能写进真实 ~/.deva。
isolatedDevaHome()

async function workspace() {
  const dir = await mkdtemp(join(tmpdir(), 'deva-agent-'))
  await writeFile(join(dir, 'package.json'), JSON.stringify({ name: 'deva-workspace', version: '0.1.15', scripts: { typecheck: 'pnpm typecheck' } }))
  await writeFile(join(dir, 'README.md'), '# deva\n')
  return { dir, cleanup: () => rm(dir, { recursive: true, force: true }) }
}

/** 内存版 PluginStorage，够 createAgentDefinition 读身份选择即可。 */
function memoryStorage(records = new Map(), prefix = 'root') {
  return {
    namespace: (...parts) => memoryStorage(records, `${prefix}/${parts.join('/')}`),
    get: async key => records.get(`${prefix}#${key}`),
    set: async (key, value) => { records.set(`${prefix}#${key}`, value) },
    async delete(key) { records.delete(`${prefix}#${key}`) },
    keys: async () => [...records.keys()],
  }
}

function memoryState() {
  const records = new Map()
  return { plugin: memoryStorage(records, 'plugin'), user: memoryStorage(records, 'user'), profile: memoryStorage(records, 'profile') }
}

function fakeRun(dir, { aborted = false } = {}) {
  const events = []
  const controller = new AbortController()
  if (aborted) controller.abort()
  return {
    events,
    run: {
      mode: 'scoped',
      model: { apiMode: 'chat_completions', baseUrl: 'http://127.0.0.1:1', token: 'tk', model: 'test' },
      paths: { workspaceDir: dir, runtimeDir: dir },
      state: memoryState(),
      signal: controller.signal,
      log: { info() {}, warn() {}, error() {} },
      identity: { userId: 1, profile: 'default', agentId: 'plugin:deva/deva', sessionId: 's1', runId: 'r1' },
      output: { emit: async event => { events.push(event) } },
      attachments: { resolve: async () => ({ localPath: join(dir, 'x'), mediaType: 'text/plain', name: 'x' }), read: async () => new Uint8Array() },
    },
  }
}

test('loop runs a tool call then answers, streaming events in order', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run, events } = fakeRun(dir)
    const scripted = [
      { text: '先读一下 package.json', toolCalls: [{ id: 'c1', name: 'read_file', arguments: '{"path":"package.json"}' }], finish: 'tool_calls', usage: { inputTokens: 3, outputTokens: 2, cacheReadTokens: 0 } },
      { text: '版本是 0.1.15', toolCalls: [], finish: 'stop', usage: { inputTokens: 10, outputTokens: 4, cacheReadTokens: 0 } },
    ]
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {},
      input: { input: [{ type: 'text', text: '版本多少' }], history: [], instructions: [], options: {} },
      model: async request => {
        // 系统提示词 = 传入的正文 + 记忆规则段（只放规则，不放条目）。
        assert.ok(request.system.startsWith('sys'))
        assert.match(request.system, /【长期记忆】/)
        assert.equal(request.messages[0].role, 'user')
        const next = scripted.shift()
        await request.onDelta(next.text)
        return next
      },
    })
    assert.equal(result.finishReason, 'stop')
    assert.equal(result.content[0].text, '先读一下 package.json版本是 0.1.15')
    assert.deepEqual(result.usage, { inputTokens: 13, outputTokens: 6, cacheReadTokens: 0, costUsd: null, isEstimated: false })
    const kinds = events.map(event => event.type)
    assert.deepEqual(kinds, ['status', 'text.delta', 'tool.started', 'tool.completed', 'status', 'text.delta'])
    const started = events.find(event => event.type === 'tool.started')
    assert.equal(started.name, 'read_file')
    assert.deepEqual(started.input, { path: 'package.json' })
    const completed = events.find(event => event.type === 'tool.completed')
    assert.match(String(completed.result), /deva-workspace/)
  } finally { await cleanup() }
})

test('bad tool arguments become a tool result instead of failing the turn', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run, events } = fakeRun(dir)
    const seen = []
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {},
      input: { input: [{ type: 'text', text: 'x' }], history: [], instructions: [], options: {} },
      model: async request => {
        seen.push(request.messages.at(-1))
        if (seen.length === 1) return { text: '', toolCalls: [{ id: 'c1', name: 'read_file', arguments: '{oops' }], finish: 'tool_calls' }
        return { text: '已修正', toolCalls: [], finish: 'stop' }
      },
    })
    assert.equal(result.content[0].text, '已修正')
    assert.ok(events.some(event => event.type === 'tool.failed'))
    assert.match(String(seen[1].text), /不是合法 JSON/)
  } finally { await cleanup() }
})

test('tool limit performs a final synthesis request without tools and never executes its tool calls', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run } = fakeRun(dir)
    let calls = 0
    const executed = []
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {}, maxSteps: 2,
      input: { input: [{ type: 'text', text: 'investigate' }], history: [], instructions: [], options: {} },
      model: async request => {
        calls++
        if (calls <= 2) {
          return { text: '', toolCalls: [{ id: `c${calls}`, name: 'list_dir', arguments: '{}' }], finish: 'tool_calls' }
        }
        assert.match(request.messages.at(-1).text, /达到工具调用上限 2 步/)
        // 收尾步不给工具：只让模型写结论。
        assert.equal(request.tools.length, 0)
        await request.onDelta('结论：检查已完成，原因是工具步数上限。')
        // 端点若无视「不带工具」仍返回工具调用，也绝不能执行。
        return { text: '结论：检查已完成，原因是工具步数上限。', toolCalls: [{ id: 'extra', name: 'list_dir', arguments: '{}' }], finish: 'tool_calls' }
      },
      execute: async name => { executed.push(name); return 'inspected' },
    })
    assert.equal(calls, 3)
    assert.equal(executed.length, 2)
    assert.match(result.content[0].text, /结论：检查已完成/)
    assert.equal(result.finishReason, 'tool_limit')
  } finally { await cleanup() }
})

test('progress checks continue the run and never cap it', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run } = fakeRun(dir)
    let calls = 0
    const executed = []
    const nudges = []
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {}, progressEvery: 2,
      input: { input: [{ type: 'text', text: 'big investigation' }], history: [], instructions: [], options: {} },
      model: async request => {
        calls++
        // 第 3 次（第 3 步）与第 5 次（第 5 步）是进度检查发出的那一步：带提醒、工具照旧可用。
        if (calls === 3 || calls === 5) {
          nudges.push(String(request.messages.at(-1).text))
          assert.ok(request.tools.length > 0)
        }
        // 每次调用换参数，避免触发「同工具同参数同结果」守卫。
        if (calls <= 6) return { text: '', toolCalls: [{ id: `c${calls}`, name: 'list_dir', arguments: `{"path":"d${calls}"}` }], finish: 'tool_calls' }
        return { text: '全部检查完成。', toolCalls: [], finish: 'stop' }
      },
      execute: async name => { executed.push(name); return 'inspected' },
    })
    // 没有步数上限：模型说完了才结束，没有被任何硬上限截断。
    assert.equal(calls, 7)
    assert.equal(executed.length, 6)
    assert.equal(nudges.length, 2)
    assert.match(nudges[0], /没有步数上限/)
    assert.equal(result.finishReason, 'stop')
    assert.match(result.content[0].text, /全部检查完成/)
  } finally { await cleanup() }
})

test('an unlimited run keeps going past 24 steps instead of being cut off', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run, events } = fakeRun(dir)
    let calls = 0
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {},
      input: { input: [{ type: 'text', text: 'very long job' }], history: [], instructions: [], options: {} },
      model: async () => {
        calls++
        // 每次调用都换参数，避免触发「原地打转」守卫。
        if (calls <= 30) return { text: '', toolCalls: [{ id: `c${calls}`, name: 'list_dir', arguments: `{"path":"d${calls}"}` }], finish: 'tool_calls' }
        return { text: '三十步后才收尾。', toolCalls: [], finish: 'stop' }
      },
      execute: async () => 'inspected',
    })
    assert.equal(calls, 31)
    assert.equal(result.finishReason, 'stop')
    assert.match(result.content[0].text, /三十步后才收尾/)
    // 默认每 24 步一次进度检查：第 25 步那次请求前应有提醒与 status 事件。
    assert.ok(events.some(event => event.type === 'status' && /无步数上限/.test(String(event.message))))
  } finally { await cleanup() }
})

test('memory events show existing and new titles while executing the original arguments', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run, events } = fakeRun(dir)
    run.config = { sharedDevaHome: dir, sharedDevaUserId: 1 }
    const { entry } = await writeMemory({ type: 'user', title: '已有记忆标题', body: 'PRIVATE_BODY' },
      { state: run.state, config: run.config, workspaceDir: dir })
    const calls = [
      { name: 'memory_read', args: { ids: [entry.id] } },
      { name: 'memory_write', args: { type: 'user', title: '新增记忆标题', body: 'PRIVATE_BODY' } },
      { name: 'memory_delete', args: { id: entry.id } },
    ]
    let step = 0
    const executed = []
    await runAgentTurn({ run, workspaceDir: dir, system: 'sys', facts: {},
      input: { input: [{ type: 'text', text: 'test memory titles' }], history: [] },
      model: async () => {
        const call = calls[step++]
        return call ? { toolCalls: [{ id: `c${step}`, name: call.name, arguments: JSON.stringify(call.args) }] } : { text: 'done' }
      },
      execute: async (name, args) => { executed.push({ name, args }); return 'ok' },
    })
    assert.deepEqual(executed, calls)
    const statuses = events.filter(e => e.type === 'status' && e.phase === 'working')
    assert.deepEqual(statuses.map(e => e.message), ['待读取记忆：已有记忆标题', '待写入记忆：新增记忆标题', '待删除记忆：已有记忆标题'])
    assert.doesNotMatch(JSON.stringify(statuses), /PRIVATE_BODY/)
    assert.deepEqual(events.filter(e => e.type === 'tool.started').map(e => e.input.titles), [['已有记忆标题'], ['新增记忆标题'], ['已有记忆标题']])
  } finally { await cleanup() }
})

test('cancellation aborts before any model call', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run } = fakeRun(dir, { aborted: true })
    await assert.rejects(runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {}, model: async () => { throw new Error('should not run') },
      input: { input: [{ type: 'text', text: 'x' }], history: [], instructions: [], options: {} },
    }), /取消/)
  } finally { await cleanup() }
})

test('agent definition exposes scoped and global modes and rejects runs it cannot serve', async () => {
  const definition = createAgentDefinition({ log: { info() {}, warn() {} } })
  assert.equal(definition.id, 'deva')
  assert.equal(definition.agentApiVersion, 1)
  assert.deepEqual(definition.modes.scoped.protocols, ['chat_completions', 'anthropic_messages', 'codex_responses'])
  assert.equal(typeof definition.modes.global.listModels, 'function')
  await assert.rejects(definition.modes.global.listModels({ identity: { userId: 1, profile: 'default' } }), /插件上下文/)
  assert.deepEqual(definition.features.surfaces, ['chat', 'group-chat', 'workflow', 'api'])
  assert.equal(definition.features.streaming, true)
  assert.equal(definition.features.resume, true)
  const status = await definition.getStatus({})
  const pkg = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))
  assert.deepEqual(status, { installed: true, version: pkg.version, source: 'plugin' })
  const dir = await mkdtemp(join(tmpdir(), 'deva-def-'))
  try {
    const session = await definition.runtime.createSession({ identity: { userId: 1, profile: 'default', agentId: 'plugin:deva/deva', sessionId: 's' }, paths: { runtimeDir: dir, workspaceDir: dir } })
    // global 模式没有直连配置：停下并说明去哪里配置，不回退。
    await assert.rejects(session.run({ input: [{ type: 'text', text: 'hi' }], history: [], instructions: [], options: {} }, {
      ...fakeRun(dir).run, mode: 'global', model: {},
    }), /sharedDevaUserId=1/)
    await assert.rejects(session.run({ input: [], history: [], instructions: [], options: {} }, {
      mode: 'scoped', model: {}, paths: { runtimeDir: dir, workspaceDir: dir }, signal: new AbortController().signal,
      output: { emit: async () => {} }, attachments: {}, log: { info() {} },
    }), /scoped/)
    await session.dispose()
    await assert.rejects(session.run({ input: [], history: [], instructions: [], options: {} }, {
      mode: 'scoped', model: { baseUrl: 'http://x', token: 't' }, paths: { runtimeDir: dir, workspaceDir: dir },
      signal: new AbortController().signal, output: { emit: async () => {} }, attachments: {}, log: { info() {} },
    }), /已释放/)
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('definition end-to-end over a scoped Deva direct model', async () => {
  const { dir, cleanup } = await workspace()
  const server = createServer((request, response) => {
    let body = ''
    request.on('data', chunk => { body += chunk })
    request.on('end', () => {
      const parsed = JSON.parse(body)
      response.writeHead(200, { 'content-type': 'text/event-stream' })
      if (parsed.messages.some(message => message.role === 'tool')) {
        response.write('data: {"choices":[{"delta":{"content":"README 已读"},"finish_reason":"stop"}]}\n\n')
        response.end('data: {"choices":[],"usage":{"prompt_tokens":9,"completion_tokens":3}}\n\ndata: [DONE]\n\n')
        return
      }
      response.write('data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"read_file","arguments":"{\\"path\\":\\"README.md\\"}"}}]},"finish_reason":"tool_calls"}]}\n\n')
      response.end('data: [DONE]\n\n')
    })
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  try {
    const definition = createAgentDefinition({ log: { info() {} } })
    const session = await definition.runtime.createSession({ identity: { userId: 1, profile: 'default', agentId: 'plugin:deva/deva', sessionId: 's' }, paths: { runtimeDir: dir, workspaceDir: dir } })
    const { run, events } = fakeRun(dir)
    run.model = { apiMode: 'chat_completions', baseUrl: `http://127.0.0.1:${port}`, token: 'tk', model: 'test' }
    run.config = { sharedDevaHome: join(dir, '.deva'), sharedDevaUserId: 1, modelTrustedBases: [`http://127.0.0.1:${port}/v1`] }
    await saveModelSelection(run, { baseUrl: `http://127.0.0.1:${port}/v1`, modelName: 'test' })
    const result = await session.run({ input: [{ type: 'text', text: '读 README' }], history: [], instructions: [{ kind: 'system', text: '额外指令' }], options: {} }, run)
    assert.equal(result.finishReason, 'stop')
    assert.match(result.content[0].text, /README 已读/)
    assert.equal(result.usage.inputTokens, null)
    assert.ok(events.some(event => event.type === 'tool.completed' && String(event.result).includes('# deva')))
    await session.dispose()
  } finally {
    await new Promise(resolve => server.close(resolve))
    await cleanup()
  }
})

test('the same call repeated with the same result stops the loop and asks for a wrap-up', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run, events } = fakeRun(dir)
    const prompts = []
    let calls = 0
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {},
      input: { input: [{ type: 'text', text: '反复读同一个文件会怎样' }], history: [], instructions: [], options: {} },
      model: async request => {
        prompts.push(request.messages)
        calls++
        // 一直用同一参数调用同一工具：结果永远一样，属于原地打转。
        return { text: '', toolCalls: [{ id: `c${calls}`, name: 'read_file', arguments: '{"path":"README.md"}' }], finish: 'tool_calls' }
      },
    })
    // 第 5 次达到 REPEAT_STOP：这一次之后不再执行工具，下一步改发收尾请求。
    // 收尾那一步模型仍然调工具（脚本如此），调用不执行，整轮到此为止。
    assert.ok(calls <= 7, `应在打转判定后停下，实际调用 ${calls} 次`)
    assert.equal(result.finishReason, 'stop')
    // 第 3 次起工具结果后附提醒。
    const warned = prompts.find(messages => messages.some(message => message.role === 'tool' && /连续 \d+ 次调用 read_file/.test(String(message.text))))
    assert.ok(warned, 'REPEAT_WARN 次后应附提醒')
    // 收尾请求本身以 user 消息回灌，说明工具已停止。
    assert.ok(prompts.some(messages => messages.some(message => message.role === 'user' && /工具调用已停止/.test(String(message.text)))))
    const stopped = events.filter(event => event.type === 'tool.failed' && /原地打转/.test(String(event.error)))
    assert.ok(stopped.length >= 1, '收尾请求里带来的调用要如实标成未执行')
  } finally { await cleanup() }
})

test('a broken DSML call is reported as failed and never executed', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run, events } = fakeRun(dir)
    let seenResult
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {},
      input: { input: [{ type: 'text', text: 'x' }], history: [], instructions: [], options: {} },
      model: async () => {
        if (!seenResult) {
          seenResult = true
          // broken=true 表示参数残缺（适配器从漏出的 DSML 里恢复、但没写完）：不执行，只回灌说明。
          return { text: '', toolCalls: [{ id: 'cb', name: 'write_file', arguments: '{"path":"a.txt"}', broken: true }], finish: 'tool_calls' }
        }
        return { text: '已改用完整参数重发', toolCalls: [], finish: 'stop' }
      },
    })
    assert.equal(result.finishReason, 'stop')
    assert.ok(events.some(event => event.type === 'tool.failed' && /参数残缺/.test(String(event.error))))
    assert.doesNotMatch(events.map(event => event.type).join(','), /tool\.completed/, '残缺调用不该被执行')
  } finally { await cleanup() }
})

test('definition end-to-end: a memory written mid-turn reaches the next step and never rewrites the system prefix', async () => {  const { dir, cleanup } = await workspace()
  const seen = []
  const server = createServer((request, response) => {
    let body = ''
    request.on('data', chunk => { body += chunk })
    request.on('end', () => {
      const parsed = JSON.parse(body)
      seen.push({ system: parsed.messages[0].content, messages: parsed.messages })
      response.writeHead(200, { 'content-type': 'text/event-stream' })
      if (parsed.messages.some(message => message.role === 'tool')) {
        response.write('data: {"choices":[{"delta":{"content":"记住了"},"finish_reason":"stop"}]}\n\n')
        response.end('data: [DONE]\n\n')
        return
      }
      const args = JSON.stringify({ type: 'feedback', title: '先跑测试再交付', body: '规则：改完先跑相关测试。' })
      response.write(`data: ${JSON.stringify({ choices: [{ delta: { tool_calls: [{ index: 0, id: 'c1', function: { name: 'memory_write', arguments: args } }] }, finish_reason: 'tool_calls' }] })}\n\n`)
      response.end('data: [DONE]\n\n')
    })
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const { port } = server.address()
  try {
    const definition = createAgentDefinition({ log: { info() {} } })
    const session = await definition.runtime.createSession({ identity: { userId: 1, profile: 'default', agentId: 'plugin:deva/deva', sessionId: 's' }, paths: { runtimeDir: dir, workspaceDir: dir } })
    const { run } = fakeRun(dir)
    run.model = { apiMode: 'chat_completions', baseUrl: `http://127.0.0.1:${port}`, token: 'tk', model: 'test' }
    run.config = { sharedDevaHome: join(dir, '.deva'), sharedDevaUserId: 1, modelTrustedBases: [`http://127.0.0.1:${port}/v1`] }
    await saveModelSelection(run, { baseUrl: `http://127.0.0.1:${port}/v1`, modelName: 'test' })
    const result = await session.run({ input: [{ type: 'text', text: '以后改完先跑测试' }], history: [], instructions: [], options: {} }, run)
    assert.equal(result.finishReason, 'stop')
    assert.equal(seen.length, 2)

    // 系统提示词只放规则：两次请求一字不差（写记忆不会作废提示缓存前缀），且不含条目内容。
    assert.equal(seen[0].system, seen[1].system)
    assert.match(seen[0].system, /【长期记忆】/)
    assert.doesNotMatch(seen[0].system, /先跑测试再交付/)

    // 第一步还没有记忆索引；第二步带上了刚写入的那条（做事方式类附正文）。
    assert.ok(!seen[0].messages.some(message => String(message.content).startsWith('【记忆】')))
    const index = seen[1].messages.find(message => String(message.content).startsWith('【记忆】'))
    assert.ok(index, '第二步应带上记忆索引')
    assert.match(index.content, /先跑测试再交付/)
    assert.match(index.content, /规则：改完先跑相关测试。/)
    await session.dispose()
  } finally {
    await new Promise(resolve => server.close(resolve))
    await cleanup()
  }
})

test('the memory index is re-read only after a successful memory write or delete', async t => {
  const { dir, cleanup } = await workspace()
  try {
    const records = new Map()
    let entriesReads = 0
    let fileReads = 0
    const originalStat = fs.lstatSync
    t.mock.method(fs, 'lstatSync', function(path, ...args) {
      if (String(path).endsWith('/memory.json')) fileReads++
      return originalStat.call(this, path, ...args)
    })
    syncBuiltinESMExports()
    t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports() })
    const countingStorage = (prefix = 'root') => ({
      namespace: (...parts) => countingStorage(`${prefix}/${parts.join('/')}`),
      get: async key => {
        if (key === 'entries') entriesReads++
        return records.get(`${prefix}#${key}`)
      },
      set: async (key, value) => { records.set(`${prefix}#${key}`, value) },
      async delete(key) { records.delete(`${prefix}#${key}`) },
      keys: async () => [...records.keys()],
    })
    const { run } = fakeRun(dir)
    run.state = { plugin: countingStorage('plugin'), user: countingStorage('user'), profile: countingStorage('profile') }

    let step = 0
    const result = await runAgentTurn({
      run, workspaceDir: dir, system: 'sys', facts: {},
      input: { input: [{ type: 'text', text: '做点事' }], history: [], instructions: [], options: {} },
      execute: async name => (name === 'read_file' ? '文件内容' : '已记录'),
      model: async () => {
        step++
        if (step === 1) return { text: '', toolCalls: [{ id: 'c1', name: 'read_file', arguments: '{"path":"a.txt"}' }], finish: 'tool_calls' }
        if (step === 2) return { text: '', toolCalls: [{ id: 'c2', name: 'memory_write', arguments: '{"type":"user","title":"t","body":"b"}' }], finish: 'tool_calls' }
        return { text: '完成', toolCalls: [], finish: 'stop' }
      },
    })
    assert.equal(result.finishReason, 'stop')
    // 开场读一次（全局 + 项目两层）；普通工具步不重读；写入后下一步再读一次（两层）。
    assert.equal(entriesReads, 0, '共享记忆不再读取宿主 entries')
    assert.equal(fileReads, 4, '开场与成功写后各读全局、项目；普通工具后不重读')
  } finally { await cleanup() }
})

test('scoped runs follow the Studio session model on every turn and never read Desktop defaults', async t => {
  const { dir, cleanup } = await workspace()
  const seen = []
  const upstream = createServer((req, res) => {
    let body = ''
    req.on('data', chunk => { body += chunk })
    req.on('end', () => {
      const json = JSON.parse(body)
      seen.push({ path: req.url, model: json.model, auth: req.headers.authorization })
      res.writeHead(200, { 'content-type': 'text/event-stream' })
      res.end(`data: ${JSON.stringify({ choices: [{ delta: { content: `model=${json.model}` }, finish_reason: 'stop' }] })}\n\ndata: [DONE]\n\n`)
    })
  })
  await new Promise(resolve => upstream.listen(0, '127.0.0.1', resolve))
  try {
    const { run } = fakeRun(dir)
    const base = `http://127.0.0.1:${upstream.address().port}/v1`
    run.config = { modelTrustedBases: [base], sharedDevaUserId: 1, sharedDevaHome: join(dir, '.deva') }
    // 桌面默认故意设成另一个模型：scoped 不允许使用它。
    await saveModelSelection(run, { baseUrl: base, modelName: 'desktop-default', apiKey: 'desktop-key' })
    run.model = { provider: 'custom:magpie', apiMode: 'chat_completions', baseUrl: base, token: 'scoped-token', model: 'gemini-3.1-flash-image' }
    const def = createAgentDefinition({ log: { info() {}, warn() {} } })
    const session = await def.runtime.createSession(run)
    const turn = () => session.run({ input: [{ type: 'text', text: 'hello' }], history: [], instructions: [], options: {} }, run)
    try {
      assert.equal((await turn()).content[0].text, 'model=gemini-3.1-flash-image')
      assert.deepEqual(seen.map(item => item.model), ['gemini-3.1-flash-image'])
      assert.equal(seen[0].path, '/v1/chat/completions')
      assert.equal(seen[0].auth, 'Bearer scoped-token')
      // 同一会话换模型：下一轮必须就是新模型。
      run.model.model = 'agnes-2.5-flash'
      assert.equal((await turn()).content[0].text, 'model=agnes-2.5-flash')
      assert.deepEqual(seen.map(item => item.model), ['gemini-3.1-flash-image', 'agnes-2.5-flash'])
      // 会话选择无法解析：明确报错，绝不发请求或退回桌面默认。
      run.model.model = ''
      await assert.rejects(turn(), /scoped.*没有选择模型.*未发送模型请求/)
      assert.equal(seen.length, 2)
      t.diagnostic(JSON.stringify(seen))
    } finally { session.dispose() }
  } finally {
    await new Promise(resolve => upstream.close(resolve))
    await cleanup()
  }
})

test('global session switches model and reasoning effort each turn and lists models for Studio', async () => {
  const { dir, cleanup } = await workspace()
  const seen = []
  const upstream = createServer((req, res) => {
    if (req.url === '/v1/models') { res.setHeader('content-type', 'application/json'); res.end(JSON.stringify({ data: [{ id: 'remote-only' }, { id: 'mine' }] })); return }
    let body = ''
    req.on('data', chunk => { body += chunk })
    req.on('end', () => {
      const json = JSON.parse(body)
      seen.push({ path: req.url, model: json.model, reasoning_effort: json.reasoning_effort ?? null, authPresent: Boolean(req.headers.authorization) })
      res.writeHead(200, { 'content-type': 'text/event-stream' })
      res.end(`data: ${JSON.stringify({ choices: [{ delta: { content: 'global-ok' }, finish_reason: 'stop' }] })}\n\ndata: [DONE]\n\n`)
    })
  })
  await new Promise(resolve => upstream.listen(0, '127.0.0.1', resolve))
  try {
    const { run } = fakeRun(dir)
    // global 模式下宿主不注入代理地址与令牌。
    const globalRun = model => ({ ...run, mode: 'global', model, host: { models: { async respond() { assert.fail('host gateway must not be used') } } } })
    const baseUrl = `http://127.0.0.1:${upstream.address().port}/v1`
    run.config = { sharedDevaUserId: 1, sharedDevaHome: join(dir, '.deva'), modelTrustedBases: [baseUrl] }
    const def = createAgentDefinition({ log: { info() {}, warn() {} }, plugin: { state: run.state, config: run.config } })
    const management = { identity: { userId: 1, profile: 'default', agentId: 'plugin:deva/deva' } }
    assert.equal(def.features.modelSwitching, true)
    assert.equal((await def.modes.global.listModels(management)).status, 'empty')
    await saveModelSelection(run, { baseUrl, modelName: 'mine', allowNonPublic: true, reasoningEffort: 'medium' })
    const catalog = await def.modes.global.listModels(management)
    assert.equal(catalog.models.find(m => m.id === 'default').isDefault, true)
    assert.ok(catalog.models.some(m => m.name === 'remote-only'))
    // 改模型名后目录 id 不变，已记住该 id 的会话不会被宿主判为「模型已不可用」。
    await saveModelSelection(run, { baseUrl, modelName: 'renamed', allowNonPublic: true })
    assert.equal((await def.modes.global.listModels(management)).models.find(m => m.id === 'deva-direct').name, 'renamed')
    await saveModelSelection(run, { baseUrl, modelName: 'mine', allowNonPublic: true })
    const session = await def.runtime.createSession(run)
    const turn = model => session.run({ input: [{ type: 'text', text: 'hello' }], history: [], instructions: [], options: {} }, globalRun(model))
    try {
      assert.equal((await turn({})).content[0].text, 'global-ok')
      assert.equal((await turn({ model: 'deva-direct', reasoningEffort: 'high' })).content[0].text, 'global-ok')
      assert.equal((await turn({ model: catalog.models.find(m => m.name === 'remote-only').id, reasoningEffort: 'low' })).content[0].text, 'global-ok')
      await assert.rejects(turn({ model: 'deva-direct', reasoningEffort: 'ultra' }), /模型强度 ultra 不受支持/)
      assert.deepEqual(seen, [
        { path: '/v1/chat/completions', model: 'mine', reasoning_effort: 'medium', authPresent: false },
        { path: '/v1/chat/completions', model: 'mine', reasoning_effort: 'high', authPresent: false },
        { path: '/v1/chat/completions', model: 'remote-only', reasoning_effort: 'low', authPresent: false },
      ])
    } finally { await session.dispose() }
  } finally {
    await new Promise(resolve => upstream.close(resolve))
    await cleanup()
  }
})

test('runtime applies configured context budget before the model call', async () => {
  const { dir, cleanup } = await workspace()
  try {
    const { run, events } = fakeRun(dir)
    run.model.contextWindow = 10000
    const messages = [{ role: 'user', text: 'original goal' }, ...Array.from({ length: 45 }, (_, i) => ({ role: i % 2 ? 'assistant' : 'user', text: 'history '.repeat(200) })), { role: 'user', text: 'continue' }]
    const original = JSON.stringify(messages)
    let summarized = false
    await runAgentTurn({ run, system: 'sys', workspaceDir: dir, facts: {}, depth: 1,
      initialMessages: messages, tools: [], input: {}, model: async request => {
        if (request.system.startsWith('Summarize records')) { summarized = true; return { text: 'Verified history summary', toolCalls: [] } }
        assert.ok(summarized)
        assert.ok(request.messages.length < 10)
        assert.equal(request.messages.at(-1).text, 'continue')
        return { text: 'done', toolCalls: [] }
      } })
    assert.equal(JSON.stringify(messages.slice(0, -1)), original)
    const statuses = events.filter(e => e.type === 'status')
    assert.deepEqual(statuses.map(e => e.phase), ['compressing', 'thinking'])
    assert.match(statuses[1].message, /MCP/)
    assert.match(statuses[1].message, /10000 tokens/)
  } finally { await cleanup() }
})
