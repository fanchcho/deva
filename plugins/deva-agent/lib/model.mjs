/**
 * 模型协议适配（自定义直连仅支持 Chat Completions）：chat_completions / anthropic_messages / codex_responses。
 *
 * 为什么自己实现而不用 SDK：Agent 插件拿到的是 Studio 注入的短期代理（baseUrl + token），
 * 走的是标准协议；这里只做"发一轮请求、解析流、拼出文本与工具调用"这一件事，
 * 不引入任何依赖，出错时统一把 token 打码。
 *
 * 归一化的会话结构（loop.mjs 维护）：
 *   { role: 'user' | 'assistant' | 'tool', text, images?, toolCalls?, toolCallId?, name? }
 *
 * 正文里漏出的 DeepSeek DSML 工具调用在 callModel 这一层统一兜底（见 lib/dsml.mjs），三个适配器不各自处理。
 */

import { DsmlGuard, settleDsml } from './dsml.mjs'
import { SseParser } from './sse.mjs'
import { MODEL_USER_AGENT } from './version.mjs'

const MODEL_HEADERS = { 'content-type': 'application/json', 'user-agent': MODEL_USER_AGENT }

const ANTHROPIC_VERSION = '2023-06-01'

/**
 * 调用方主动掐断流时抛的哨兵（复读检测用）。callModel 原样透出，不包成「模型请求失败」，
 * 也不当成「本轮已被取消」——那两种文案会误导模型与用户。
 */
export class StreamAbort extends Error {
  constructor() {
    super('输出流已被调用方掐断')
    this.name = 'StreamAbort'
  }
}

/** baseUrl 可能已经带 /v1，也可能只是 host 根；两种都拼成 <base>/v1/<path> 或 <base>/<path>。 */
export function endpoint(baseUrl, suffix) {
  const base = String(baseUrl || '').trim().replace(/\/+$/, '')
  if (!base) throw new Error('scoped 模型缺少 baseUrl')
  return base.endsWith('/v1') ? `${base}${suffix}` : `${base}/v1${suffix}`
}

export function redact(message, token) {
  const text = String(message ?? '')
  return token ? text.split(String(token)).join('[redacted]') : text
}

/** 可重试的 HTTP 状态：限流、408 与 5xx 都是瞬时失败，退避后重发有意义。 */
const isRetryableStatus = status => status === 408 || status === 429 || status >= 500

/** retry-after 头（秒数或 HTTP 日期）→ 毫秒；无效返回 undefined。 */
function parseRetryAfter(headers) {
  const raw = headers?.get?.('retry-after')
  if (!raw) return undefined
  const seconds = Number(raw)
  if (Number.isFinite(seconds) && seconds >= 0) return Math.round(seconds * 1000)
  const at = Date.parse(raw)
  return Number.isNaN(at) ? undefined : Math.max(0, at - Date.now())
}

/**
 * 请求失败带上 status / 可重试标记：上层（lib/loop.mjs）据此决定重连还是直接报错。
 * 光有文案不够——401 与 502 的文案都叫「模型请求失败」，但处理方式相反。
 */
function requestError(status, body, headers) {
  const error = new Error(`模型请求失败：HTTP ${status}${body ? ` ${body}` : ''}`)
  error.status = status
  error.retryable = isRetryableStatus(status)
  const wait = parseRetryAfter(headers)
  if (wait !== undefined) error.retryAfterMs = wait
  return error
}

async function readError(response) {
  let body = ''
  try { body = (await response.text()).slice(0, 800) } catch { body = '' }
  return requestError(response.status, body, response.headers)
}

/**
 * 带内错误（HTTP 200 之后在流里报的错）：网关常把上游的断流、限流包成这样发来。
 * 认得出鉴权/参数错误的直接报错；其余按可重试处理——流已经开始又中途报错，本身就是一次被打断的
 * 回复，重发本步安全且必要。桌面端 providers/types.ts 的 inbandError 是同一套判定。
 */
const INBAND_FATAL = /unauthorized|invalid[ _-]?(api[ _-]?key|request|parameter|model)|no such model|not found|forbidden|401|403|404/i

export function inbandModelError(payload) {
  const detail = typeof payload === 'string' ? payload : payload?.message || payload?.type || payload?.code || ''
  const text = String(detail || '').slice(0, 300)
  const error = new Error(`自定义模型 API 在流中返回错误；未回退${text ? `：${text}` : ''}`)
  error.retryable = !INBAND_FATAL.test(text)
  return error
}

/**
 * 流空闲判定阈值：连续这么久收不到任何字节（含 SSE 心跳/注释帧）即判定连接已僵死
 *（半开 TCP：socket 不报错也不再吐数据）。与桌面端 providers/sse.ts 的 STREAM_IDLE_MS 一致。
 * 没有它，僵死的连接会让整轮运行一直挂着，直到宿主把这次运行掐掉——用户看到的就是「工作中莫名断开」。
 */
export const STREAM_IDLE_MS = 60_000

/** 空闲超时：名字不是 AbortError，故不会被当成用户取消，可安全重连。 */
export class StreamIdleError extends Error {
  constructor(ms) {
    super(`连接空闲超过 ${Math.round(ms / 1000)}s，判定为中断`)
    this.name = 'StreamIdleError'
    this.retryable = true
  }
}

/** reader.read() 与空闲计时器竞速：超时抛 StreamIdleError；正常返回则清除计时器。 */
async function readWithIdle(reader, idleMs) {
  if (!idleMs) return reader.read()
  let timer
  const idle = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new StreamIdleError(idleMs)), idleMs)
  })
  try {
    return await Promise.race([reader.read(), idle])
  } finally {
    if (timer) clearTimeout(timer)
  }
}

/** 读流失败一律按「连接被切」处理：socket 半路没了、被代理掐断、Readable 终止都是同一件事。 */
async function readChunk(reader, idleMs) {
  try {
    return await readWithIdle(reader, idleMs)
  } catch (error) {
    if (error?.retryable) throw error
    const broken = new Error(`模型流读取中断：${error?.message || error}`)
    broken.name = 'StreamBrokenError'
    broken.retryable = true
    broken.cause = error
    throw broken
  }
}

/**
 * 发请求这一步本身失败（连不上 / 连接在收响应头前被切）：一律算瞬时网络故障，上层重连。
 * undici 在响应头未收全时把 socket 被切报成「fetch failed」，不标就会被当成致命错误。
 */
async function sendRequest(chatRequest, url, request) {
  try {
    return await (chatRequest ? chatRequest(request) : fetch(url, request))
  } catch (error) {
    if (error?.retryable || error?.name === 'AbortError') throw error
    const failed = new Error(`模型请求未送达或被中断：${error?.message || error}`)
    failed.name = 'StreamBrokenError'
    failed.retryable = true
    failed.cause = error
    throw failed
  }
}

/** 逐帧读 SSE，容忍 CRLF、跨块截断与没有空行收尾的尾帧；idleMs>0 时启用空闲看门狗。 */
export async function* sseFrames(response, idleMs = 0) {
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const parser = new SseParser()
  const payloads = frames => frames
    .map(frame => frame.data.trim())
    .filter(data => data && data !== '[DONE]')
  try {
    while (true) {
      const { value, done } = await readChunk(reader, idleMs)
      if (done) break
      for (const data of payloads(parser.push(decoder.decode(value, { stream: true })))) yield data
    }
    for (const data of payloads(parser.push(decoder.decode()))) yield data
    for (const data of payloads(parser.flush())) yield data
  } finally {
    // 调用方提前 break（复读掐断）或空闲超时抛出时真正关掉连接，别把剩下的流读完再丢。
    try { await reader.cancel() } catch { /* 已经结束或已释放 */ }
    try { reader.releaseLock() } catch { /* 已经释放 */ }
  }
}

const number = value => (Number.isSafeInteger(value) && value >= 0 ? value : null)

/**
 * Gemini 对没有签名的工具调用认的占位签名（官方给的兜底值）：跳过校验，代价是这一步没有思考上下文可接。
 * 只用于拿不到真签名的调用——别的模型留下的历史、参数残缺的调用、本修复之前的旧对话。
 */
const GEMINI_SKIP_SIGNATURE = 'skip_thought_signature_validator'

/** 请求是否发往 Gemini（官方的 OpenAI 兼容端点，或经中转但模型名带 gemini）。 */
function isGemini(baseUrl, model) {
  return /gemini/i.test(String(model || '')) || /generativelanguage\.googleapis\.com/i.test(String(baseUrl || ''))
}

/**
 * 回放第 index 个工具调用时要带的 Gemini 思考签名。Gemini 3 起每一步的第一个工具调用必须带签名，
 * 缺了整个请求 400（issue #74）；同一步并行的其余调用本来就没有签名。故有真签名的原样带回，
 * 第一个调用没有的补占位签名。只对 Gemini 发：别家不认 extra_content 字段。
 */
function geminiSignature(gemini, call, index) {
  if (!gemini) return {}
  const signature = call.signature ?? (index === 0 ? GEMINI_SKIP_SIGNATURE : undefined)
  return signature ? { extra_content: { google: { thought_signature: signature } } } : {}
}

function chatMessages(messages, gemini = false) {
  return messages.map(message => {
    if (message.role === 'tool') return { role: 'tool', tool_call_id: message.toolCallId, content: message.text || '' }
    if (message.role === 'assistant') {
      const result = { role: 'assistant', content: message.text || '' }
      if (message.toolCalls?.length) {
        result.tool_calls = message.toolCalls.map((call, index) => ({
          id: call.id,
          type: 'function',
          function: { name: call.name, arguments: call.arguments || '{}' },
          ...geminiSignature(gemini, call, index),
        }))
        if (!message.text) result.content = null
      }
      return result
    }
    const content = []
    if (message.text) content.push({ type: 'text', text: message.text })
    for (const image of message.images || []) {
      content.push({ type: 'image_url', image_url: { url: `data:${image.mediaType || 'image/png'};base64,${image.dataBase64}` } })
    }
    return { role: 'user', content: content.length === 1 && content[0].type === 'text' ? content[0].text : content }
  })
}

async function chatCompletions({ model, messages, tools, system, token, baseUrl, signal, onDelta, onReasoning, chatRequest }) {
  const body = {
    model: model.model,
    // 身份/工具纪律/项目事实都在 system 里，必须作为首条 system 消息发出去。
    messages: [...(system ? [{ role: 'system', content: system }] : []), ...chatMessages(messages, isGemini(baseUrl, model.model))],
    stream: true,
    stream_options: { include_usage: true },
    // 仅直连自定义 API 时下发模型页选的强度；宿主代理通道的请求体保持原样。
    ...(chatRequest && model.reasoningEffort ? { reasoning_effort: model.reasoningEffort } : {}),
    ...(tools.length ? { tools: tools.map(tool => ({ type: 'function', function: { name: tool.name, description: tool.description, parameters: tool.inputSchema } })), tool_choice: 'auto' } : {}),
  }
  const request = {
    method: 'POST',
    headers: { ...MODEL_HEADERS, ...(!chatRequest || token ? { authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(body),
    signal,
  }
  const response = await sendRequest(chatRequest, endpoint(baseUrl, '/chat/completions'), request)
  if (!response.ok) throw await readError(response)
  const guard = new DsmlGuard(tools.length > 0)
  let finish = 'stop'
  let usage = null
  const calls = new Map()
  // 最近一次拼接的 tool_call 下标：增量不带 index 时据此归位。
  let lastIndex = -1
  let completed = false
  for await (const data of sseFrames(response, STREAM_IDLE_MS)) {
    let frame
    try { frame = JSON.parse(data) } catch { continue }
    if (chatRequest && frame.error) throw inbandModelError(frame.error)
    if (frame.usage) {
      usage = {
        inputTokens: number(frame.usage.prompt_tokens ?? frame.usage.inputTokens),
        outputTokens: number(frame.usage.completion_tokens ?? frame.usage.outputTokens),
        cacheReadTokens: number(frame.usage.prompt_tokens_details?.cached_tokens ?? frame.usage.cache_read_tokens),
      }
    }
    const choice = frame.choices?.[0]
    if (!choice) continue
    const delta = choice.delta || {}
    if (typeof delta.content === 'string' && delta.content) {
      const text = guard.feed(delta.content)
      if (text) await onDelta(text)
    }
    const reasoning = delta.reasoning_content ?? delta.reasoning
    if (typeof reasoning === 'string' && reasoning) await onReasoning(reasoning)
    for (const call of delta.tool_calls || []) {
      // Gemini 的兼容端点有时不给 index：id 与正在拼的那个不同就是新的一个调用，否则接着拼上一个
      //（都落到同一个键上的话，并行调用的参数会被拼成一串坏 JSON）。
      const prevId = calls.get(lastIndex)?.id
      const key = call.index ?? (call.id && prevId && call.id !== prevId ? lastIndex + 1 : Math.max(lastIndex, 0))
      lastIndex = key
      const entry = calls.get(key) || { id: '', name: '', arguments: '' }
      if (call.id) entry.id = call.id
      if (call.function?.name) entry.name += call.function.name
      if (call.function?.arguments) entry.arguments += call.function.arguments
      // Gemini 3 起每步第一个调用必须带思考签名，回放时要原样带回（见 chatMessages）。
      const signature = call.extra_content?.google?.thought_signature
      if (signature) entry.signature = signature
      calls.set(key, entry)
    }
    if (choice.finish_reason) completed = true
    if (choice.finish_reason === 'length') finish = 'length'
    else if (choice.finish_reason) finish = choice.finish_reason === 'tool_calls' ? 'tool_calls' : 'stop'
  }
  if (chatRequest && !completed) {
    // 上游把连接切在半路：整步重发是安全且必要的（流未收尾，本步本来就不完整）。
    const error = new Error('自定义模型 API 返回的流未完成；未回退')
    error.retryable = true
    throw error
  }
  return settleDsml(guard, {
    onDelta,
    toolCalls: collectCalls(calls),
    finish,
    aborted: !!signal?.aborted,
  }).then(result => ({ ...result, usage }))
}

function anthropicMessages(messages) {
  const result = []
  for (const message of messages) {
    if (message.role === 'tool') {
      result.push({ role: 'user', content: [{ type: 'tool_result', tool_use_id: message.toolCallId, content: message.text || '' }] })
      continue
    }
    if (message.role === 'assistant') {
      const content = []
      if (message.text) content.push({ type: 'text', text: message.text })
      for (const call of message.toolCalls || []) {
        let parsed = {}
        try { parsed = JSON.parse(call.arguments || '{}') } catch { parsed = {} }
        content.push({ type: 'tool_use', id: call.id, name: call.name, input: parsed })
      }
      if (content.length) result.push({ role: 'assistant', content })
      continue
    }
    const content = []
    for (const image of message.images || []) {
      content.push({ type: 'image', source: { type: 'base64', media_type: image.mediaType || 'image/png', data: image.dataBase64 } })
    }
    if (message.text) content.push({ type: 'text', text: message.text })
    result.push({ role: 'user', content: content.length === 1 && content[0].type === 'text' ? content[0].text : content })
  }
  return result
}

async function anthropic({ model, messages, tools, system, token, baseUrl, signal, onDelta, onReasoning }) {
  const url = endpoint(baseUrl, '/messages')
  const body = {
    model: model.model,
    max_tokens: model.outputLimit || 4096,
    system,
    messages: anthropicMessages(messages),
    stream: true,
    ...(tools.length ? { tools: tools.map(tool => ({ name: tool.name, description: tool.description, input_schema: tool.inputSchema })) } : {}),
  }
  const response = await sendRequest(null, url, {
    method: 'POST',
    headers: { ...MODEL_HEADERS, 'x-api-key': token, authorization: `Bearer ${token}`, 'anthropic-version': ANTHROPIC_VERSION },
    body: JSON.stringify(body),
    signal,
  })
  if (!response.ok) throw await readError(response)
  const guard = new DsmlGuard(tools.length > 0)
  let finish = 'stop'
  const usage = { inputTokens: null, outputTokens: null, cacheReadTokens: null }
  const calls = new Map()
  const partial = new Map()
  for await (const data of sseFrames(response, STREAM_IDLE_MS)) {
    let frame
    try { frame = JSON.parse(data) } catch { continue }
    if (frame.type === 'message_start' && frame.message?.usage) {
      usage.inputTokens = number(frame.message.usage.input_tokens)
      usage.cacheReadTokens = number(frame.message.usage.cache_read_input_tokens)
    } else if (frame.type === 'content_block_start' && frame.content_block?.type === 'tool_use') {
      calls.set(frame.index, { id: frame.content_block.id, name: frame.content_block.name, arguments: '' })
    } else if (frame.type === 'content_block_delta') {
      const delta = frame.delta || {}
      if (delta.type === 'text_delta' && delta.text) {
        const text = guard.feed(delta.text)
        if (text) await onDelta(text)
      } else if (delta.type === 'thinking_delta' && delta.thinking) await onReasoning(delta.thinking)
      else if (delta.type === 'input_json_delta' && delta.partial_json) {
        partial.set(frame.index, (partial.get(frame.index) || '') + delta.partial_json)
      }
    } else if (frame.type === 'content_block_stop') {
      const call = calls.get(frame.index)
      if (call && partial.has(frame.index)) call.arguments = partial.get(frame.index)
    } else if (frame.type === 'message_delta') {
      if (frame.usage) usage.outputTokens = number(frame.usage.output_tokens)
      const reason = frame.delta?.stop_reason
      if (reason === 'max_tokens') finish = 'length'
      else if (reason) finish = reason === 'tool_use' ? 'tool_calls' : 'stop'
    } else if (frame.type === 'error') {
      // 流中途报错：同带内错误，可重连重发本步。
      throw inbandModelError(frame.error || 'anthropic 流返回错误')
    }
  }
  return settleDsml(guard, {
    onDelta,
    toolCalls: collectCalls(calls),
    finish,
    aborted: !!signal?.aborted,
  }).then(result => ({ ...result, usage }))
}

function responsesInput(messages) {
  const input = []
  for (const message of messages) {
    if (message.role === 'tool') {
      input.push({ type: 'function_call_output', call_id: message.toolCallId, output: message.text || '' })
      continue
    }
    if (message.role === 'assistant') {
      if (message.text) input.push({ role: 'assistant', content: [{ type: 'output_text', text: message.text }] })
      for (const call of message.toolCalls || []) {
        input.push({ type: 'function_call', call_id: call.id, name: call.name, arguments: call.arguments || '{}' })
      }
      continue
    }
    const content = []
    if (message.text) content.push({ type: 'input_text', text: message.text })
    for (const image of message.images || []) {
      content.push({ type: 'input_image', image_url: `data:${image.mediaType || 'image/png'};base64,${image.dataBase64}` })
    }
    input.push({ role: 'user', content: content.length === 1 && content[0].type === 'input_text' ? content[0].text : content })
  }
  return input
}

function responsesTools(tools) {
  return tools.length ? { tools: tools.map(tool => ({ type: 'function', name: tool.name, description: tool.description, parameters: tool.inputSchema })), tool_choice: 'auto' } : {}
}

async function codexResponses({ model, messages, tools, system, token, baseUrl, signal, onDelta, onReasoning }) {
  const url = endpoint(baseUrl, '/responses')
  const body = {
    model: model.model,
    instructions: system,
    input: responsesInput(messages),
    stream: true,
    store: false,
    ...(model.reasoningEffort ? { reasoning: { effort: model.reasoningEffort } } : {}),
    ...responsesTools(tools),
  }
  const response = await sendRequest(null, url, {
    method: 'POST',
    headers: { ...MODEL_HEADERS, authorization: `Bearer ${token}` },
    body: JSON.stringify(body),
    signal,
  })
  if (!response.ok) throw await readError(response)
  const guard = new DsmlGuard(tools.length > 0)
  let finish = 'stop'
  const usage = { inputTokens: null, outputTokens: null, cacheReadTokens: null }
  const calls = new Map()
  for await (const data of sseFrames(response, STREAM_IDLE_MS)) {
    let frame
    try { frame = JSON.parse(data) } catch { continue }
    if (frame.type === 'response.output_text.delta' && typeof frame.delta === 'string') {
      const text = guard.feed(frame.delta)
      if (text) await onDelta(text)
    } else if (frame.type === 'response.reasoning_summary_text.delta' && typeof frame.delta === 'string') await onReasoning(frame.delta)
    else if (frame.type === 'response.output_item.added' && frame.item?.type === 'function_call') {
      calls.set(frame.item.id || frame.item.call_id, { id: frame.item.call_id || frame.item.id, name: frame.item.name, arguments: frame.item.arguments || '' })
    } else if (frame.type === 'response.function_call_arguments.delta' && typeof frame.delta === 'string') {
      const key = frame.item_id
      const call = calls.get(key)
      if (call) call.arguments += frame.delta
    } else if (frame.type === 'response.output_item.done' && frame.item?.type === 'function_call') {
      const key = frame.item.id || frame.item.call_id
      calls.set(key, { id: frame.item.call_id || frame.item.id, name: frame.item.name, arguments: frame.item.arguments || calls.get(key)?.arguments || '{}' })
    } else if (frame.type === 'response.completed' && frame.response) {
      const responseUsage = frame.response.usage
      if (responseUsage) {
        usage.inputTokens = number(responseUsage.input_tokens)
        usage.outputTokens = number(responseUsage.output_tokens)
        usage.cacheReadTokens = number(responseUsage.input_tokens_details?.cached_tokens)
      }
      if (frame.response.status === 'incomplete') finish = 'length'
    } else if (frame.type === 'error') throw inbandModelError(frame.error || 'responses 流返回错误')
  }
  return settleDsml(guard, {
    onDelta,
    toolCalls: collectCalls(calls),
    finish,
    aborted: !!signal?.aborted,
  }).then(result => ({ ...result, usage }))
}

function collectCalls(calls) {
  const list = []
  for (const [key, call] of calls) {
    if (!call.name) continue
    list.push({
      id: call.id || `call_${key}`,
      name: call.name,
      arguments: call.arguments || '{}',
      ...(call.signature ? { signature: call.signature } : {}),
    })
  }
  return list
}

/** 一轮模型调用：按 apiMode 选协议，流式回调文本/推理。 */
export async function callModel(options) {
  const mode = options.apiMode || options.model?.apiMode || 'chat_completions'
  const token = options.token
  try {
    if (mode === 'anthropic_messages') return await anthropic(options)
    if (mode === 'codex_responses') return await codexResponses(options)
    return await chatCompletions(options)
  } catch (error) {
    // 调用方主动掐断（复读检测）不算模型错误：原样透出，调用方据此区分。
    if (error instanceof StreamAbort) throw error
    if (options.signal?.aborted) throw new Error('本轮已被取消')
    // 打码会换掉 message，但重连判定靠的是这些标记，必须原样带过去。
    const wrapped = new Error(redact(error?.message || error, token))
    wrapped.status = error?.status
    wrapped.retryable = error?.retryable === true
    if (error?.retryAfterMs !== undefined) wrapped.retryAfterMs = error.retryAfterMs
    throw wrapped
  }
}

/**
 * 本步失败是否可以整步重发：网络中断、空闲僵死、429 / 5xx、流中途报错或未收尾。
 * 判据是适配器打上的 retryable 标记，不是文案（401 与 502 的文案同形，处理方式相反）。
 * 前提：本步还没执行任何工具调用——工具卡已经画出去，整步丢弃会留下孤卡。
 */
export function isRetryableModelError(error) {
  return error?.retryable === true && error?.name !== 'StreamAbort'
}
