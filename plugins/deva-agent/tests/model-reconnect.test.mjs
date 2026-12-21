import { test } from 'node:test'
import assert from 'node:assert/strict'
import { runAgentTurn } from '../lib/loop.mjs'

/**
 * 单步自动重连：断网 / 空闲僵死 / 429 / 5xx / 流中途报错，都要整步重发，而不是把整轮判死。
 * 这组用例锁的是「插件工作过程中莫名断开」这个症状不再复现。
 */

function scenario() {
  const controller = new AbortController()
  const events = []
  const run = {
    signal: controller.signal,
    model: {},
    paths: {},
    log: { warn() {} },
    output: { async emit(event) { events.push(event) } },
  }
  const options = { run, input: { input: [{ type: 'text', text: 'hi' }], history: [] }, system: 'test', maxSteps: 1 }
  return { controller, events, options }
}

const drop = (message = '无法连接自定义模型 API；未回退（ECONNRESET）', extra = {}) =>
  Object.assign(new Error(message), { retryable: true, ...extra })

test('a retryable model failure re-sends the step instead of ending the turn', async () => {
  const { events, options } = scenario()
  let attempts = 0
  const result = await runAgentTurn({
    ...options,
    model: async request => {
      attempts++
      if (attempts === 1) {
        await request.onDelta('半截回')
        throw drop('模型流读取中断：terminated', { retryAfterMs: 1 })
      }
      await request.onDelta('完整回复')
      return { text: '完整回复', toolCalls: [], finish: 'stop' }
    },
  })
  assert.equal(attempts, 2)
  // 残缺的一半不留在最终回复里（本步作废重发）。
  assert.equal(result.content[0].text, '完整回复')
  assert.equal(result.finishReason, 'stop')
  const status = events.filter(event => event.type === 'status').map(event => event.message || '')
  assert.ok(status.some(message => /重连/.test(message)), `expected a reconnect status, got ${JSON.stringify(status)}`)
})

test('a non-retryable model failure is surfaced immediately, without retrying', async () => {
  const { options } = scenario()
  let attempts = 0
  await assert.rejects(runAgentTurn({
    ...options,
    model: async () => {
      attempts++
      throw Object.assign(new Error('模型请求失败：HTTP 401'), { status: 401, retryable: false })
    },
  }), /HTTP 401/)
  assert.equal(attempts, 1)
})

test('retries stop after the reconnect budget and say why', async () => {
  const { options } = scenario()
  let attempts = 0
  await assert.rejects(runAgentTurn({
    ...options,
    model: async () => {
      attempts++
      throw drop('自定义模型 API 返回 HTTP 429；未回退', { status: 429, retryAfterMs: 1 })
    },
  }), /已重连 6 次仍失败.*429/)
  assert.equal(attempts, 7) // 首次 + 6 次重连
})

test('cancelling during the backoff stops the turn instead of sleeping it out', async () => {
  const { controller, options } = scenario()
  const started = Date.now()
  const pending = runAgentTurn({
    ...options,
    model: async () => {
      controller.abort()
      throw drop('自定义模型 API 返回 HTTP 429；未回退', { status: 429, retryAfterMs: 30_000 })
    },
  })
  await assert.rejects(pending, /取消/)
  assert.ok(Date.now() - started < 5_000, 'backoff must not outlive the cancellation')
})

test('a repetition abort is handled as repetition, never as a reconnectable drop', async () => {
  const { options } = scenario()
  let attempts = 0
  const looping = '同一句话重复很多遍。'.repeat(40)
  await runAgentTurn({
    ...options,
    model: async request => {
      attempts++
      await request.onDelta(looping)
      return { text: looping, toolCalls: [], finish: 'stop' }
    },
  })
  // 复读走「丢弃本步重试一次」：最多两次，不是无限重连。
  assert.ok(attempts <= 2, `repetition must not trigger the reconnect budget, attempts=${attempts}`)
})
