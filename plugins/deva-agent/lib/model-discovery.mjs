import { normalizeBaseUrl, requestCustomModel } from './custom-model-network.mjs'
import { readCredential, resolveCustomEndpoint } from './model-selection.mjs'
import { desktopModelState } from './desktop-models.mjs'
import { validateStoredModel } from './storage-contracts.mjs'
import { MODEL_USER_AGENT } from './version.mjs'

const positive = (...values) => values.find(v => Number.isSafeInteger(v) && v > 0)
export function parseModels(value) {
  const rows = Array.isArray(value) ? value : value?.data
  if (!Array.isArray(rows)) throw new Error('模型列表格式不支持：需要 data 数组或裸数组')
  const seen = new Set()
  return rows.flatMap(row => {
    if (typeof row?.id !== 'string' || !row.id.trim() || row.id.length > 256 || /\p{Cc}/u.test(row.id) || seen.has(row.id)) return []
    seen.add(row.id)
    // Input limit is not necessarily the total context window; keep the two separate.
    const lengths = {
      contextWindow: positive(row.context_length, row.max_model_len, row.context_window, row.top_provider?.context_length),
      maxOutput: positive(row.max_output_tokens, row.max_completion_tokens, row.top_provider?.max_completion_tokens),
      maxInput: positive(row.max_input_tokens),
    }
    return [{ id: row.id, ...Object.fromEntries(Object.entries(lengths).filter(([, v]) => v !== undefined)) }]
  })
}

/**
 * 「拉模型能用、对话 401」的真实差异：`GET {base}/models` 可能允许匿名读取，
 * 列表 200 不能证明对话可用。但**不能**为了验证而额外发一条 chat/completions
 * 请求——那会在每次模型目录刷新时多打一次真实模型（常见是列表里的第一个模型，
 * 例如 gpt-6.1-sol），用户看到的就是“每轮多请求一次 gpt”。
 *
 * 这里只返回基于本次 GET 的本地结论：
 *  · 没有 Key：明确 absent；
 *  · 有 Key 且列表成功：unverified（只证明目录可读，不声称对话可用）。
 * 真正的对话鉴权由实际对话请求自己证明。
 */
function localAuthProbe(apiKey) {
  if (!apiKey) {
    return {
      sentAuthorization: false,
      chatAuthorized: 'absent',
      reason: '本次列表请求没有可用 Key（未发送 Authorization）。列表 200 只说明该地址允许匿名读取模型清单，不能证明对话可用。',
    }
  }
  return {
    sentAuthorization: true,
    chatAuthorized: 'unverified',
    reason: '列表请求已带 Authorization；为避免额外模型请求，没有发送 chat/completions 探测。列表成功只证明目录可读，不代表对话可用。',
  }
}

export async function discoverModels(run, input, { timeoutMs = 15000 } = {}) {
  const options = validateStoredModel('modelDiscoveryInput', input)
  const baseUrl = normalizeBaseUrl(options.baseUrl)
  let apiKey = options.apiKey
  if (apiKey === undefined) {
    const desktop = desktopModelState(run.config)
    const route = options.modelRef === undefined ? desktop.active : options.modelRef ? desktop.resolve(options.modelRef) : null
    apiKey = route?.baseUrl === baseUrl ? await readCredential(run, route) : ''
  }
  if (apiKey && (!/^[A-Za-z0-9._~+/-]+=*$/.test(apiKey) || baseUrl.includes(apiKey))) throw new Error('API Key 格式无效或误填入地址')
  const endpoint = resolveCustomEndpoint(run, baseUrl)
  endpoint.url = new URL(`${baseUrl}/models`)
  const timeout = AbortSignal.timeout(timeoutMs)
  const controller = new AbortController()
  const onTimeout = () => controller.abort(timeout.reason)
  const onCancel = () => controller.abort(run.signal.reason)
  timeout.addEventListener('abort', onTimeout, { once: true })
  run.signal?.addEventListener('abort', onCancel, { once: true })
  if (run.signal?.aborted) onCancel()
  const signal = controller.signal
  let abort
  const aborted = new Promise((_, reject) => {
    abort = () => reject(signal.reason)
    signal.addEventListener('abort', abort, { once: true })
    if (signal.aborted) abort()
  })
  try {
    // Bound DNS lookup as well as the socket; the shared transport rechecks signal before connecting.
    const headers = { 'user-agent': MODEL_USER_AGENT, ...(apiKey ? { authorization: `Bearer ${apiKey}` } : {}) }
    const value = await Promise.race([aborted, requestCustomModel(endpoint, { method: 'GET', json: true, signal, headers })])
    const models = parseModels(value)
    if (apiKey && JSON.stringify(models).includes(apiKey)) throw new Error('模型列表包含敏感凭据，已拒绝回传')
    // 列表成功 ≠ 对话可用：只给本地结论，绝不额外发 chat/completions 探测。
    const authProbe = localAuthProbe(apiKey)
    const safeProbe = { sentAuthorization: Boolean(authProbe.sentAuthorization), chatAuthorized: authProbe.chatAuthorized, ...(authProbe.reason ? { reason: apiKey ? String(authProbe.reason).split(apiKey).join('[redacted]') : String(authProbe.reason) } : {}) }
    return { models, authProbe: safeProbe }
  } catch (error) {
    if (run.signal?.aborted) throw new Error('获取模型列表已取消')
    if (timeout.aborted) throw Object.assign(new Error('获取模型列表超时，请检查地址或稍后重试'), { code: 'ETIMEDOUT' })
    if (/HTTP (401|403)/.test(error.message)) throw new Error('模型列表鉴权失败（HTTP ' + error.message.match(/HTTP (\d+)/)[1] + '），请检查该地址的 API Key 与访问权限')
    if (/HTTP 404/.test(error.message)) throw new Error('模型列表接口不存在（HTTP 404），请检查 Base URL 或手动输入模型名')
    throw error
  } finally {
    signal.removeEventListener('abort', abort)
    timeout.removeEventListener('abort', onTimeout)
    run.signal?.removeEventListener('abort', onCancel)
  }
}
