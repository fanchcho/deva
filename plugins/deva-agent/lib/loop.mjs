import { formatContextUsage, prepareContext } from './context.mjs'
import { approveTool } from './approval.mjs'
/**
 * Agent 的一轮运行：模型 ↔ 工具循环。
 *
 * 设计要点：
 *  · 只做一件事——把 Studio 给的输入、历史、模型代理和本插件的工具接成一轮完整运行，
 *    文本增量实时回传（text.delta），工具起止逐个回传，最后返回完整结果；
 *  · 步数默认不设上限：模型自己决定何时收尾；每 24 步发一次进度检查（不收尾，只提醒），
 *    防死循环靠「同工具同参数同结果连续 REPEAT_STOP 次」与复读检测，而不是砍步数；
 *  · 工具参数解析失败不炸整轮：把错误当作工具结果交回模型，让它自己改；
 *  · 回复陷入逐字复读时掐断本步、丢弃重试一次；再复读就截到第一次重复处结束本轮（见 lib/repetition.mjs）；
 *  · 取消由 run.signal 传到 fetch 与子进程，取消后不再发事件。
 */
import { normalizeStoredTodos } from './storage-contracts.mjs'
import { createAttachmentReader, convertContent, convertHistory, refreshAttachments } from './attachments.mjs'
import { createHash } from 'node:crypto'
import { executeTool, TOOL_DEFINITIONS } from './tools.mjs'
import { formatTodos } from './interact.mjs'
import { memoryLayers, listMemories, formatMemoryIndex, scopeOfId } from './memory.mjs'
import { memoryPromptSection } from './memory-prompt.mjs'
import { callModel, isRetryableModelError, StreamAbort } from './model.mjs'
import { watchRepetition, cutTrailingRepetition } from './repetition.mjs'


/**
 * 原地打转（同一工具同一参数连续得到完全相同的结论）：到的次数与桌面端 shared/limits.ts 一致。
 * 到 WARN 次起在工具结果后附一句提醒；到 STOP 次就不再执行工具，改发收尾请求让模型说明卡在哪里。
 * 与复读检测不同：复读看的是「文字逐字相同」，这里看的是「反复做同一件事、结果毫无变化」。
 */
const REPEAT_WARN = 3
const REPEAT_STOP = 5

/**
 * 进度检查的间隔：一轮默认不设步数上限，每 PROGRESS_EVERY 步追加一次提醒——界面看得到还在跑，
 * 模型也被提示「做完就收尾、没做完就接着做」。它不是硬上限：不收尾就继续，只有硬上限才收尾。
 */
const PROGRESS_EVERY = 24

/**
 * 单步因可重试错误自动重连的最大次数：退避 1s→2s→4s… 封顶 RECONNECT_MAX_DELAY_MS，服务端给了
 * retry-after 则以它为准（同样封顶）。合计约 1.5 分钟的耐心，足以扛过网关抖动与短时限流，
 * 而不必让用户回来发「继续」。桌面端 services/loop-support.ts 的 MAX_RECONNECT 是同一组值。
 */
const MAX_RECONNECT = 6
const RECONNECT_MAX_DELAY_MS = 30_000

/** 可被取消打断的等待：被取消时提前返回，由下一次 checkCancelled 抛「本轮已被取消」。 */
function delay(ms, signal) {
  return new Promise(resolve => {
    if (signal?.aborted) return resolve(false)
    const finish = value => {
      clearTimeout(timer)
      signal?.removeEventListener?.('abort', onAbort)
      resolve(value)
    }
    const onAbort = () => finish(false)
    const timer = setTimeout(() => finish(true), ms)
    signal?.addEventListener?.('abort', onAbort, { once: true })
  })
}

/** 一次工具调用的指纹：工具名 + 参数 + 结果（含错误标记）。取哈希，免得大结果在内存里多留一份。 */
function callFingerprint(name, args, result, isError) {
  return createHash('sha1')
    .update(name).update('\0')
    .update(JSON.stringify(args ?? null) ?? '').update('\0')
    .update(isError ? '1' : '0').update(String(result))
    .digest('hex')
}

function repeatReminder(tool, count) {
  return (
    `\n\n（系统提示）你已用相同参数连续 ${count} 次调用 ${tool}，结果都没有变化。` +
    `请换个做法，或直接基于已有结果给出结论；连续 ${REPEAT_STOP} 次将停止调用工具。`
  )
}

/** 原地打转到 REPEAT_STOP 次后的收尾请求：不再执行工具，让模型说明卡在哪里。 */
function repeatStopNudge(tool, count) {
  return (
    `（系统提示）你已用相同参数连续 ${count} 次调用 ${tool}，结果都没有变化，工具调用已停止，即使调用也不会执行。` +
    '请基于目前已有的结果直接给出回复：说明已完成的部分、卡在哪里，以及建议的下一步。'
  )
}

/** 进度检查：不是收尾指令——任务没做完就接着做，已经能下结论就直接回答。 */
function progressNudge(done) {
  return (
    `（系统提示）本轮已执行 ${done} 步，没有步数上限，够用就继续做完。` +
    '请接着推进还缺的部分，别重复已经做过的检查；如果已有的结果足够回答，就直接给出结论。'
  )
}

/** 复读截断后追加在回复末尾的说明（插件没有单独的结束原因通道，只落进正文）。 */
const DEGENERATE_NOTE = '（模型输出陷入逐字重复，重试后仍如此，已截断到第一次重复处。上下文过长常会导致这种情况，可压缩上下文或换个模型再试。）'

/**
 * 同一步里可以并发跑的工具：只读、无副作用、彼此无先后依赖。
 * 子智能体也在此列——每个都在自己的隔离上下文里，互不共享可变状态；
 * 但它们的结论要按调用顺序回灌，且不能与写类工具混在同一步并发。
 */
const PARALLEL_SAFE = new Set(['read_file', 'list_dir', 'glob', 'grep', 'web_fetch', 'memory_read', 'run_subagent'])

/** 会改变记忆索引的工具：只有它们成功后，下一步才需要重读索引。子智能体看不到写删工具。 */
const MEMORY_MUTATORS = new Set(['memory_write', 'memory_delete'])

/**
 * 并行子智能体的并发上限：一次响应里模型可能同时派发十几个 run_subagent，
 * 每个都是一条完整的模型循环。没有上限就会同时打出十几条请求、抢占连接与上下文。
 */
const SUBAGENT_CONCURRENCY = 3

/** 极简信号量：先到先得，release 时把名额直接交给下一个等待者。 */
function createSemaphore(limit) {
  let active = 0
  const waiting = []
  return {
    async acquire() {
      if (active < limit) {
        active++
        return
      }
      await new Promise(resolve => waiting.push(resolve))
    },
    release() {
      const next = waiting.shift()
      if (next) next()
      else active--
    },
  }
}

function checkCancelled(signal) {
  if (signal?.aborted) throw new Error('本轮已被取消')
}

function parseArguments(raw) {
  const value = String(raw ?? '').trim() || '{}'
  try {
    const parsed = JSON.parse(value)
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return { ok: true, value: parsed }
    return { ok: false, error: '工具参数必须是 JSON 对象' }
  } catch (error) {
    return { ok: false, error: `工具参数不是合法 JSON：${error.message}` }
  }
}

function summarize(value) {
  const text = typeof value === 'string' ? value : JSON.stringify(value ?? null)
  return text.length > 100000 ? { truncated: true, text: text.slice(0, 100000) } : text
}

/**
 * 跑一轮。run 为 Studio 的 AgentRunContext；system 为系统提示词；workspaceDir 为工作区根。
 * extraTools 是运行期才发现的工具（MCP）；execute 可替换工具执行器（默认走本插件的工具集）。
 * 子智能体复用同一函数：tools 覆盖工具表、initialMessages 用自己的隔离历史、depth>0 表示子轮，
 * silent 表示不回传事件（Studio 没有子任务卡片，子轮的调用 id 与事件没有归属通道）。
 * 返回值即 AgentRunResult：content / finishReason / usage。
 */
export async function runAgentTurn({
  run, input, system, workspaceDir, facts, model = callModel, maxSteps = 0, progressEvery = PROGRESS_EVERY,
  extraTools = [], execute = null, identityId = null, identityName = null,
  tools: toolsOverride = null, initialMessages = null, depth = 0, silent = false, runTurn = runAgentTurn, checkpoint = null,
}) {
  checkCancelled(run.signal)
  // 子智能体传入自己的记录消息数组：原地追加，跑完后记录里就有完整上下文（续聊要用）。
  const attachmentReader = await createAttachmentReader(run)
  let messages = initialMessages || await convertHistory(input.history, attachmentReader)
  if (!initialMessages) messages.push(await convertContent('user', input.input, attachmentReader))
  const restored = checkpoint ? await checkpoint.begin(run, messages) : null
  if (restored?.completed) return { content: [{ type: 'text', text: restored.reply }], finishReason: restored.finishReason }
  if (restored) messages = restored.messages
  if (restored?.resumed) await refreshAttachments(messages, attachmentReader)
  const tools = toolsOverride || [...TOOL_DEFINITIONS, ...extraTools]
  const emit = async event => {
    checkCancelled(run.signal)
    if (!silent) await run.output?.emit?.(event)
  }
  const isChild = depth > 0
  // 记忆的规则段只组装一次：条目索引随消息下发（下面 pushMemoryIndex），记忆增删改不动 system 前缀。
  // 子智能体只看自己的系统提示词：主对话的待办与记忆属于另一条上下文，不注入。
  const memoryCtx = !isChild
    ? { state: run.state, config: run.config, workspaceDir, identityId, identityName }
    : null
  if (memoryCtx) {
    const layers = await memoryLayers(memoryCtx)
    const notes = layers.length ? memoryPromptSection({ layers, identityName }) : []
    if (notes.length) system = `${system}\n\n${notes.join('\n')}`
  }
  /** 记忆索引：紧跟在用户消息之后下发一次；本轮中模型自己写入的条目在下一步补发。 */
  let memoryDirty = false
  const pushMemoryIndex = async ({ force = false } = {}) => {
    if (!memoryCtx) return
    // 只有本轮的写/删改过记忆才需要重读；否则整步都在重复读同一份索引。
    if (!force && !memoryDirty) return
    memoryDirty = false
    const layers = []
    for (const layer of await memoryLayers(memoryCtx)) layers.push({ ...layer, entries: await listMemories(layer.scope, memoryCtx) })
    const text = formatMemoryIndex(layers)
    if (!text && !lastMemoryIndex) return
    if (!force && text === lastMemoryIndex) return
    lastMemoryIndex = text
    messages.push({ role: 'user', text: `【记忆】${force ? '' : '更新后的'}记忆索引（方括号里是 id，用于 memory_read 读正文、memory_write 更新、memory_delete 删除）：\n\n${text || '当前没有记忆条目。'}` })
  }
  let lastMemoryIndex = null
  const composeSystem = async () => {
    if (isChild) return system
    const parts = [system]
    const todos = formatTodos(await readTodos(run))
    if (todos) parts.push(`## 当前待办清单\n\n${todos}`)
    return parts.join('\n\n')
  }
  let systemText = await composeSystem()
  // 索引紧跟用户消息：user → 记忆索引 → ……这样缓存前缀从 system 到首条用户消息都不受记忆变化影响。
  if (!initialMessages) await pushMemoryIndex({ force: true })
  const toolCtx = {
    run,
    config: run.config,
    attachmentReader,
    workspaceDir,
    runtimeDir: run.paths?.runtimeDir,
    state: run.state,
    interactions: run.interactions,
    agentSession: run.state?.agentSession,
    host: run.host,
    signal: run.signal,
    facts,
    log: run.log,
    // 子智能体运行入口：run_subagent / send_to_subagent 通过它复用同一套循环。
    runTurn,
    model,
    maxSteps,
    tools,
    extraTools,
    baseTools: TOOL_DEFINITIONS,
    execute,
    messages,
    system,
    depth,
    // 记忆的角色层按本轮身份分区：身份 id/名称来自 agent.mjs 解析出的 identity。
    identity: identityId || identityName ? { identityId, identityName } : undefined,
  }
  const callTool = execute || ((name, args, ctx) => executeTool(name, args, ctx))
  const subagentSlots = createSemaphore(SUBAGENT_CONCURRENCY)
  const usage = { inputTokens: restored?.resumed ? null : 0, outputTokens: restored?.resumed ? null : 0, cacheReadTokens: restored?.resumed ? null : 0 }
  const requestIndex = messages.findLastIndex(m => m.role === 'user' && !m.text?.startsWith('【记忆】'))
  const contextState = { through: 0, summary: '', requestIndex, request: messages[requestIndex] }
  let sawUsage = false
  const accountUsage = reading => {
    if (reading) sawUsage = true
    for (const key of Object.keys(usage)) {
      const value = reading?.[key]
      const total = usage[key]
      usage[key] = total !== null && Number.isSafeInteger(value) && value >= 0 && Number.isSafeInteger(total + value)
        ? total + value : null
    }
  }
  let reply = restored?.reply || ''
  let finishReason = 'stop'
  /** 本轮已因复读丢弃重试过一步（每轮至多一次；重试仍复读说明模型已退化，再试无益）。 */
  let repetitionRetried = false

  /** 本轮复读截断的说明；非空时附在回复末尾，并让 finishReason 落成 length。 */
  let degenerateNote = ''

  /** 连续同工具同参数同结果的调用：key 是指纹，tool 是工具名。 */
  let repeat = { key: '', count: 0, tool: '' }
  /** 打转到 REPEAT_STOP 次：非 null 即下一步改发收尾请求、不再执行工具。 */
  let stuckOn = null

  // 一轮工作的默认没有步数上限：模型说完了就结束，不再有 24 步硬截断。每 progressEvery 步发一次进度
  // 检查（提醒 + status 事件），它不收尾。只有显式给出正整数 maxSteps 才有硬上限：到顶追加一次收尾
  // 请求，这一步不提供工具，模型只能写结论。
  const limited = Number.isFinite(maxSteps) && maxSteps > 0
  const hardSteps = limited ? maxSteps : Infinity
  const every = Number.isFinite(progressEvery) && progressEvery > 0 ? Math.floor(progressEvery) : PROGRESS_EVERY
  /** 下一次进度检查的步号。用累加而非 step % every 判断，复读重试导致的 step-- 不会重复发提醒。 */
  let nextProgressAt = every
  for (let step = 0; ; step++) {
    checkCancelled(run.signal)
    const wrappingUp = step >= hardSteps
    if (wrappingUp) {
      // 到顶后像桌面端一样再发一次只收尾请求：否则工具探索结束时会直接返回空 content，
      // 用户只看到会话结束，像是插件「死了」。这一步不提供工具，模型只能写结论。
      messages.push({ role: 'user', text: `（系统提示）本轮已达到工具调用上限 ${hardSteps} 步。请基于目前已有的检查结果直接回答用户；不要再调用工具。` })
    } else if (step > 0 && step >= nextProgressAt) {
      nextProgressAt += every
      await emit({ type: 'status', phase: 'thinking', message: `本轮已执行 ${step} 步，继续推进（无步数上限）` })
      messages.push({ role: 'user', text: progressNudge(step) })
    }
    if (stuckOn) messages.push({ role: 'user', text: repeatStopNudge(stuckOn.tool, stuckOn.count) })
    // 第一步的索引已随用户消息发出；此后只在记忆被写/删后重读，避免每步重复读同一份索引。
    if (step > 0) await pushMemoryIndex()
    systemText = await composeSystem()
    const modelMessages = await prepareContext({ model, run, system: systemText, tools, messages, state: contextState, onUsage: accountUsage,
      onCompact: () => emit({ type: 'status', phase: 'compressing', message: '正在压缩本轮模型上下文，保留原始历史与工具记录' }) })
    await emit({ type: 'status', phase: 'thinking', message: formatContextUsage(systemText, tools, modelMessages, extraTools, run.model?.contextWindow) })
    let streamed = ''
    // 本步开始前的完整回复：复读重试 / 重连重发 / 截断都从它接着算，别把上一步的文字算进来。
    const replyBeforeStep = reply
    let looped = null
    let result
    // 单步流式 + 自动重连：遇可重试错误（断网 / 空闲僵死 / 429 / 5xx / 流中途报错或未收尾）→ 丢弃本步
    // 残缺尾部、退避后重发本步。无状态中转不支持断点续流，只能整步重发；已完成的工具步不受影响。
    // 桌面端 agent-loop.ts 的 reconnect 循环是同一套：没有它，一次网络抖动就把整轮判死，
    // 用户看到的就是「随手一放就断了」。工具卡是在本步成功返回后才发事件，故重发不会留下孤卡。
    let lastDropReason = ''
    for (let attempt = 0; ; attempt++) {
      // 正文与思考各一路看守：只看结尾，命中即掐断本步的流（见 lib/repetition.mjs）。
      const watchText = watchRepetition()
      const watchReasoning = watchRepetition()
      streamed = ''
      reply = replyBeforeStep
      looped = null
      try {
        checkCancelled(run.signal)
        result = await model({
          model: run.model,
          apiMode: run.model?.apiMode,
          baseUrl: run.model?.baseUrl,
          token: run.model?.token,
          system: systemText,
          messages: modelMessages,
          // 收尾步不给工具：只让模型写结论，端点不守「别调工具」也不会再产生工具调用。
          tools: wrappingUp ? [] : tools,
          signal: run.signal,
          onDelta: async delta => {
            streamed += delta
            reply += delta
            await emit({ type: 'text.delta', text: delta })
            // 命中后先 throw，增量本身已经发出去（预览里能看到复读段；插件没有 stream_reset 事件可撤回）。
            if (watchText(delta)) {
              looped = { channel: 'text' }
              throw new StreamAbort()
            }
          },
          onReasoning: async delta => {
            await emit({ type: 'reasoning.summary.delta', text: delta })
            if (watchReasoning(delta)) {
              looped = { channel: 'reasoning' }
              throw new StreamAbort()
            }
          },
        })
        break
      } catch (error) {
        // 看守主动掐断的流：吞掉，按复读处理（不再重连）；真实的失败照此判定。
        if (error instanceof StreamAbort) {
          result = null
          break
        }
        if (!isRetryableModelError(error)) throw error
        // 用户已经取消：不重连，按取消收场（否则会把「已取消」显示成网络错误）。
        checkCancelled(run.signal)
        lastDropReason = error.message
        if (attempt >= MAX_RECONNECT) {
          const failed = new Error(`模型连接多次中断，已重连 ${MAX_RECONNECT} 次仍失败，本轮已停止。最后一次错误：${lastDropReason}`)
          failed.cause = error
          throw failed
        }
        // 服务端给了 retry-after 就以它为准（同样封顶），否则 1s→2s→4s… 指数退避。
        const wait = Math.min(error.retryAfterMs ?? 1000 * 2 ** attempt, RECONNECT_MAX_DELAY_MS)
        run.log?.warn?.(`deva: 模型连接中断，第 ${attempt + 1}/${MAX_RECONNECT} 次重连（${wait}ms）：${lastDropReason}`)
        await emit({ type: 'status', phase: 'thinking', message: `模型连接中断，第 ${attempt + 1}/${MAX_RECONNECT} 次重连（${Math.round(wait / 1000)}s 后）：${lastDropReason}` })
        await delay(wait, run.signal)
      }
    }
    checkCancelled(run.signal)
    accountUsage(result?.usage)
    if (looped) {
      run.log?.warn?.(`deva: 回复复读（${looped.channel}），掐断本步`)
      // 复读段已经画到界面上了（插件没有 stream_reset），只能丢弃本步重试一次；仍复读就截到第一份收尾。
      reply = replyBeforeStep
      if (!repetitionRetried) {
        repetitionRetried = true
        // 重试不占用工具步数（与桌面端一致）：这一步整段作废，重新发一次。
        step--
        continue
      }
      const kept = cutTrailingRepetition(streamed)
      reply = replyBeforeStep + kept
      degenerateNote = DEGENERATE_NOTE
      finishReason = 'length'
      if (kept) messages.push({ role: 'assistant', text: kept })
      break
    }
    const text = result.text || ''
    // 供应商偶尔不按增量回文本（或只回最终文本）：补上差量，保证最终 content 与界面上看到的一致。
    if (text && text !== streamed) reply += text.startsWith(streamed) ? text.slice(streamed.length) : text
    const toolCalls = result.toolCalls || []
    if (wrappingUp) {
      // 收尾步已不带工具；端点若仍返回工具调用，一律丢弃不执行，只取正文当结论。
      const finalText = text || streamed
      if (finalText) messages.push({ role: 'assistant', text: finalText })
      finishReason = 'tool_limit'
      break
    }
    if (!toolCalls.length) {
      // 最终回复也进消息数组：子智能体的记录要带上自己的结论，续聊才接得上。
      const finalText = text || streamed
      if (finalText) messages.push({ role: 'assistant', text: finalText })
      if (result.finish === 'length') finishReason = 'length'
      if (!text && !reply) finishReason = 'length'
      break
    }
    const callIds = new Set()
    for (const call of toolCalls) {
      if (typeof call.id !== 'string' || !call.id.trim() || typeof call.name !== 'string' || !call.name.trim() || callIds.has(call.id)) {
        throw new Error('工具调用标识无效：id/name 必须非空，同一批 id 不可重复')
      }
      callIds.add(call.id)
    }
    messages.push({
      role: 'assistant',
      text,
      // signature 是 Gemini 的思考签名：回放历史时必须原样带回，缺了该模型 400（见 lib/model.mjs）。
      toolCalls: toolCalls.map(call => ({
        id: call.id,
        name: call.name,
        arguments: call.arguments || '{}',
        ...(call.signature ? { signature: call.signature } : {}),
        ...(call.broken ? { broken: true } : {}),
      })),
    })
    await checkpoint?.stage(messages, reply, toolCalls)
    const parsedCalls = toolCalls.map(call => ({ call, parsed: parseArguments(call.arguments) }))
    const canRunParallel = parsedCalls.length > 1 && parsedCalls.every(({ call, parsed }) => parsed.ok && !call.broken && PARALLEL_SAFE.has(call.name))
    for (const { call } of parsedCalls) {
      const displayInput = safeArgs(call.arguments)
      let memoryTitles = []
      if (memoryCtx && ['memory_read', 'memory_write', 'memory_delete'].includes(call.name)) {
        const ids = Array.isArray(displayInput.ids) ? displayInput.ids : displayInput.id ? [displayInput.id] : []
        const titles = call.name === 'memory_write' && typeof displayInput.title === 'string' ? [displayInput.title] : []
        for (const id of ids) {
          if (typeof id !== 'string') continue
          const entries = await listMemories(scopeOfId(id), memoryCtx).catch(() => [])
          const entry = entries.find(item => item.id === id)
          if (entry && !titles.includes(entry.title)) titles.push(entry.title)
        }
        if (titles.length) displayInput.titles = memoryTitles = titles
      }
      await emit({ type: 'tool.started', callId: call.id, name: call.name, input: displayInput })
      if (memoryTitles.length) {
        const action = { memory_read: '读取', memory_write: '写入', memory_delete: '删除' }[call.name]
        await emit({ type: 'status', phase: 'working', message: `待${action}记忆：${memoryTitles.join('、')}` })
      }
    }

    /** 跑一次工具；返回要回灌给模型的内容，并就地发出 completed/failed。 */
    const runOne = async ({ call, parsed }) => {
      checkCancelled(run.signal)
      // 参数残缺（从漏出的 DSML 里恢复、但参数没写完或撞上输出上限）：不执行，如实说清并让模型重发。
      if (call.broken) {
        const message = `参数残缺：本次 ${call.name} 调用的参数没有写完（输出中断或格式损坏），未执行，没有产生任何改动。请重新调用并确保参数完整；内容较长时分段完成。`
        await emit({ type: 'tool.failed', callId: call.id, error: '参数残缺，未执行' })
        return { text: message, isError: true, args: null }
      }
      if (!parsed.ok) {
        await emit({ type: 'tool.failed', callId: call.id, error: parsed.error })
        return { text: parsed.error, isError: true, args: null }
      }
      const replay = checkpoint?.replay(call)
      if (replay) {
        await checkpoint.finished(call, replay.text, replay.isError)
        await emit(replay.isError ? { type: 'tool.failed', callId: call.id, error: replay.text } : { type: 'tool.completed', callId: call.id, result: summarize(replay.text) })
        return { ...replay, args: parsed.value }
      }
      let completed = false
      const limited = call.name === 'run_subagent'
      if (limited) await subagentSlots.acquire()
      try {
        checkCancelled(run.signal)
        await approveTool(run, call, parsed.value)
        checkCancelled(run.signal)
        await checkpoint?.started(call)
        // callId 供子智能体派生记录用（确定性派生 ID）；depth 供子轮拒绝再派生。
        const content = await callTool(call.name, parsed.value, { ...toolCtx, callId: call.id })
        completed = true
        await checkpoint?.finished(call, content, false)
        // 写/删成功后下一步才需要重读索引；失败时不标脏。
        if (MEMORY_MUTATORS.has(call.name)) memoryDirty = true
        await emit({ type: 'tool.completed', callId: call.id, result: summarize(content) })
        return { text: content, isError: false, args: parsed.value }
      } catch (error) {
        if (completed) throw error
        checkCancelled(run.signal)
        const message = `工具执行失败：${error?.message || error}`
        await checkpoint?.finished(call, message, true)
        await emit({ type: 'tool.failed', callId: call.id, error: String(error?.message || error) })
        return { text: message, isError: true, args: parsed.value }
      } finally {
        if (limited) subagentSlots.release()
      }
    }

    // 只读工具之间没有先后依赖，多个子智能体也是彼此独立的上下文：同一步里并发跑。
    // 回灌顺序仍按模型给出的调用顺序，保证 assistant.tool_calls 与后续 tool 消息一一对应。
    // 收尾请求（stuckOn 非空）这一步仍可能带工具调用：一律不执行，补「已停止」结果，历史里不留悬空调用。
    let done
    if (stuckOn) {
      done = parsedCalls.map(({ call }) => ({
        text: `未执行：已达到原地打转上限，工具调用已停止（${call.name}）。`,
        isError: true,
        args: null,
      }))
      for (const { call } of parsedCalls) await emit({ type: 'tool.failed', callId: call.id, error: '原地打转，未执行' })
    } else {
      done = canRunParallel
        ? await Promise.all(parsedCalls.map(runOne))
        : await parsedCalls.reduce(async (accP, item) => {
            const acc = await accP
            acc.push(await runOne(item))
            return acc
          }, Promise.resolve([]))
    }
    for (let index = 0; index < parsedCalls.length; index++) {
      messages.push({ role: 'tool', toolCallId: parsedCalls[index].call.id, name: parsedCalls[index].call.name, text: String(done[index].text) })
    }
    await checkpoint?.stage(messages, reply)
    if (stuckOn) break
    // 原地打转判定：按调用原序比对指纹（工具名 + 参数 + 结果），算在附提醒之前——提醒本身不进指纹。
    // 同一工具同一参数反复得到完全相同的结论即为打转；到 WARN 次附提醒，到 STOP 次下一步改发收尾请求。
    for (let index = 0; index < parsedCalls.length; index++) {
      const { call } = parsedCalls[index]
      const key = callFingerprint(call.name, done[index].args, done[index].text, done[index].isError)
      repeat = key === repeat.key ? { key, count: repeat.count + 1, tool: call.name } : { key, count: 1, tool: call.name }
      // 记下而非现读 repeat：同一步里排在后面的不同调用会把计数清零。
      if (repeat.count >= REPEAT_STOP) {
        run.log?.warn?.(`deva: ${call.name} 原地打转 ${repeat.count} 次，改发收尾请求`)
        stuckOn ??= { tool: call.name, count: repeat.count }
        break
      }
      if (repeat.count >= REPEAT_WARN) {
        const message = messages[messages.length - parsedCalls.length + index]
        message.text += repeatReminder(call.name, repeat.count)
      }
    }
  }

  checkCancelled(run.signal)
  if (degenerateNote) reply = reply ? `${reply.trimEnd()}\n\n${degenerateNote}` : degenerateNote
  await checkpoint?.complete(messages, reply, finishReason)
  return {
    content: [{ type: 'text', text: reply }],
    finishReason,
    ...(sawUsage ? { usage: { ...usage, costUsd: null, isEstimated: false } } : {}),
  }
}

function safeArgs(raw) {
  const parsed = parseArguments(raw)
  return parsed.ok ? parsed.value : {}
}

/** 读回本会话的待办清单；存储不可用或数据损坏时当作没有清单，不影响对话。 */
async function readTodos(run) {
  try {
    const todos = await run.state?.agentSession?.get('todos')
    return normalizeStoredTodos(todos)
  } catch {
    return []
  }
}
