import { test } from 'node:test'
import assert from 'node:assert/strict'
import { contextBreakdown, prepareContext, estimate } from '../lib/context.mjs'

test('context compacts a long tool turn without modifying history or splitting calls', async () => {
  const messages = [{ role: 'user', text: 'original request' }]
  for (let i = 0; i < 8; i++) messages.push(
    { role: 'assistant', toolCalls: [{ id: String(i), name: 'read_file', arguments: '{}' }] },
    { role: 'tool', toolCallId: String(i), text: 'evidence '.repeat(90) })
  messages.push({ role: 'assistant', text: 'finished' })
  const original = JSON.stringify(messages)
  const state = { through: 0, summary: '', requestIndex: 0, request: messages[0] }
  let count = 0
  const view = await prepareContext({ run: { model: { contextWindow: 2500 } }, system: 'sys', tools: [], messages, state,
    model: async request => {
      count++
      assert.deepEqual(request.tools, [])
      assert.ok(estimate({ system: request.system, messages: request.messages }) <= 2000)
      return { text: 'Verified progress and remaining work', toolCalls: [] }
    } })
  assert.ok(count > 0)
  assert.equal(JSON.stringify(messages), original)
  assert.equal(view[1].text, 'original request')
  assert.equal(view.at(-1).text, 'finished')
  assert.ok(estimate({ system: 'sys', tools: [], messages: view }) <= 2000)
})
test('invalid summary leaves context and durable records intact', async () => {
  const messages = [{ role: 'user', text: 'x'.repeat(1800) }, { role: 'assistant', text: 'done' }]
  const state = { through: 0, summary: '' }
  await assert.rejects(prepareContext({ run: { model: { contextWindow: 1000 } }, system: 's'.repeat(1000), tools: [], messages, state,
    model: async () => ({ text: '', toolCalls: [] }) }))
  assert.deepEqual(state, { through: 0, summary: '' })
})
test('breakdown includes system, MCP, listings and subagent results', () => {
  const tool = { name: 'remote', description: 'test', inputSchema: {} }
  const breakdown = contextBreakdown('system', [tool], [
    { role: 'user', text: '【记忆】index' },
    { role: 'assistant', toolCalls: [{ id: 'c', name: 'run_subagent' }] },
    { role: 'tool', toolCallId: 'c', text: 'child result' },
  ], [tool])
  for (const key of ['system', 'mcpTools', 'listings', 'subagents']) assert.ok(breakdown[key] > 0)
})
