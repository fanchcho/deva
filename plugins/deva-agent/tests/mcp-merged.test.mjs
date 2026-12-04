import { test } from 'node:test'
import { createServer } from 'node:http'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, readFileSync, statSync, readdirSync, unlinkSync, mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { createHash } from 'node:crypto'
import { mergedMcpHost, writeMcpDocument, runtimeMcpConfig } from '../lib/mcp-merged.mjs'
import { listStudioServers, testStudioServer, readStudioMcpPage, saveStudioSelection, setStudioServerEnabled, updateStudioServer, deleteStudioServer } from '../lib/studio-mcp.mjs'
const hash = value => createHash('sha256').update(typeof value === 'string' ? value : JSON.stringify(value)).digest('hex')
test('merged catalog: bidirectional additions, lossless secretRef, alias, idempotence, CRUD and one request', async () => {
  const root = mkdtempSync(join(tmpdir(), 'merged-'))
  const path = join(root, 'mcp.json'), cfg = join(root, 'config.json')
  const protectedEntry = { name: 'Display', command: 'node', env: { TOKEN: { secretRef: 'token' } }, extension: { untouched: 7 } }
  writeFileSync(path, JSON.stringify({ extra: { keep: true }, mcpServers: { desktop: protectedEntry } }), { mode: 0o640 })
  writeFileSync(cfg, JSON.stringify({ extra: 9, mcp: { enabled: { desktop: false }, keep: 3 } }))
  const before = hash(protectedEntry), meta = statSync(path), calls = []
  const remote = new Map([['host', { name: 'host', config: { command: 'fake', enabled: false } }], ['Display', { name: 'Display', config: { command: 'other', enabled: false } }]])
  let selected
  const run = { identity: { userId: 1 }, config: { sharedDevaHome: root, sharedDevaUserId: 1 }, state: { profile: { namespace: () => ({ get: async () => selected, set: async (_, v) => { selected = v } }) } }, host: { request: async (url, { method = 'GET', body } = {}) => {
    calls.push([method, url])
    if (method === 'GET') return { ok: true, servers: [...remote.values()] }
    const name = decodeURIComponent(url.split('/')[5])
    if (method === 'DELETE') remote.delete(name)
    if (method === 'PATCH') remote.set(name, { name, config: body.config || { ...remote.get(name).config, enabled: body.enabled } })
    return { ok: true, server: remote.get(name) }
  } } }
  const facade = { ...run, host: mergedMcpHost(run) }
  const page = await readStudioMcpPage(facade)
  assert.deepEqual(page.servers.map(x => x.name), ['desktop', 'host'])
  assert.equal(calls.length, 1)
  const first = readFileSync(path, 'utf8'), configFirst = readFileSync(cfg, 'utf8')
  assert.equal(hash(JSON.parse(first).mcpServers.desktop), before)
  assert.equal(JSON.parse(first).mcpServers.host.transport, 'stdio')
  await listStudioServers(facade.host)
  assert.equal(readFileSync(path, 'utf8'), first)
  assert.equal(readFileSync(cfg, 'utf8'), configFirst)
  assert.deepEqual(['mode','uid','gid'].map(k => statSync(path)[k]), ['mode','uid','gid'].map(k => meta[k]))
  await setStudioServerEnabled(facade.host, { name: 'desktop', enabled: true })
  await saveStudioSelection(facade, ['desktop'])
  assert.deepEqual(selected.servers, ['desktop'])
  await updateStudioServer(facade.host, { name: 'desktop', config: { command: 'new' } })
  const updated = JSON.parse(readFileSync(path)).mcpServers.desktop
  assert.deepEqual(updated.env, protectedEntry.env); assert.deepEqual(updated.extension, protectedEntry.extension)
  assert.throws(() => runtimeMcpConfig(updated), /secretRef/)
  await deleteStudioServer(facade.host, { name: 'desktop' })
  assert.equal(remote.has('Display'), false)
  assert.deepEqual((await listStudioServers(facade.host)).map(x => x.name), ['host'])
  console.log(JSON.stringify({ protectedEntryBefore: before, protectedEntryAfter: hash(JSON.parse(first).mcpServers.desktop), fileSha256: hash(first), idempotent: true, oneListRequest: true }))
})
test('atomic writer preserves original on injected failure and malformed input', async () => {
  const root = mkdtempSync(join(tmpdir(), 'merged-failure-')), path = join(root, 'mcp.json')
  const raw = '{"mcpServers":{},"unknown":5}'
  writeFileSync(path, raw, { mode: 0o644 })
  assert.throws(() => writeMcpDocument({ path, raw, value: JSON.parse(raw), stat: statSync(path) }, { mcpServers: { added: {} } }, () => { throw new Error('injected') }), /injected/)
  assert.equal(readFileSync(path, 'utf8'), raw)
  assert.ok(readdirSync(root).some(x => x.endsWith('.bak')))
  assert.ok(!readdirSync(root).some(x => x.endsWith('.tmp')))
  writeFileSync(path, '{bad')
  const host = mergedMcpHost({ identity: { userId: 1 }, config: { sharedDevaHome: root, sharedDevaUserId: 1 }, host: { request: async () => ({ ok: true, servers: [] }) } })
  await assert.rejects(listStudioServers(host))
  assert.equal(readFileSync(path, 'utf8'), '{bad')
  console.log(JSON.stringify({ failureOriginalSha256: hash(raw), preserved: true, temporaryFiles: 0 }))
})

test('desktop tools/list probe supplies real names and counts to the page', async () => {
  const root = mkdtempSync(join(tmpdir(), 'merged-tools-'))
  const script = join(root, 'server.cjs')
  writeFileSync(script, `require('node:readline').createInterface({input:process.stdin}).on('line', line => {
    const q=JSON.parse(line); if(q.id === undefined) return;
    const result=q.method==='initialize'?{protocolVersion:'2024-11-05',capabilities:{tools:{}},serverInfo:{name:'fixture',version:'1'}}:{tools:[{name:'actual_fixture_tool',description:'from tools/list',inputSchema:{type:'object'}}]};
    console.log(JSON.stringify({jsonrpc:'2.0',id:q.id,result}));
  })`)
  writeFileSync(join(root,'mcp.json'), JSON.stringify({mcpServers:{fixture:{command:process.execPath,args:[script]}}}))
  writeFileSync(join(root,'config.json'), JSON.stringify({mcp:{enabled:{fixture:true}}}))
  const run={identity:{userId:1},config:{sharedDevaUserId:1,sharedDevaHome:root},host:{request:async()=>({ok:true,servers:[]})}}
  const page=await readStudioMcpPage({...run,host:mergedMcpHost(run)})
  assert.equal(page.servers[0].toolCount,1)
  assert.equal(page.servers[0].tools[0].name,'actual_fixture_tool')
  assert.equal(page.servers[0].toolCountUnavailable,undefined)
  console.log('real isolated stdio probe:',JSON.stringify(page.servers[0]))
})


test('atomic writer retains the original error when temporary cleanup also fails', () => {
  const root = mkdtempSync(join(tmpdir(), 'merged-cleanup-failure-')), path = join(root, 'mcp.json')
  const raw = '{"mcpServers":{}}'
  writeFileSync(path, raw)
  const original = new Error('original write failure')
  assert.throws(() => writeMcpDocument({ path, raw, value: JSON.parse(raw), stat: statSync(path) }, { mcpServers: { added: {} } }, () => {
    const temporary = join(root, readdirSync(root).find(name => name.endsWith('.tmp')))
    unlinkSync(temporary)
    mkdirSync(temporary)
    throw original
  }), error => {
    assert.ok(error instanceof AggregateError)
    assert.equal(error.cause, original)
    assert.equal(error.errors[0], original)
    assert.equal(error.errors.length, 2)
    assert.ok(error.errors[1].code)
    return true
  })
  assert.equal(readFileSync(path, 'utf8'), raw)
})


test('page probes the runtime connection even when Studio reports an empty successful probe', async () => {
  const root = mkdtempSync(join(tmpdir(), 'merged-auth-'))
  let status = 401, requests = 0, delegated = 0
  const server = createServer((req, res) => {
    requests++
    if (status === 401) { res.writeHead(401); res.end('private upstream details'); return }
    let body = ''
    req.on('data', chunk => { body += chunk })
    req.on('end', () => {
      const q = JSON.parse(body)
      res.setHeader('content-type', 'application/json')
      res.end(JSON.stringify({ jsonrpc: '2.0', id: q.id, result: q.method === 'initialize'
        ? { protocolVersion: '2024-11-05', capabilities: { tools: {} }, serverInfo: { name: 'fixture', version: '1' } }
        : { tools: [] } }))
    })
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  try {
    const config = { type: 'streamable_http', url: `http://127.0.0.1:${server.address().port}`, enabled: true }
    const run = { identity: { userId: 1 }, config: { sharedDevaUserId: 1, sharedDevaHome: root }, host: {
      request: async path => {
        if (path.endsWith('/test')) { delegated++; return { ok: true, tools: [] } }
        return { ok: true, servers: [{ name: 'fixture', config }] }
      },
    } }
    const page = () => readStudioMcpPage({ ...run, host: mergedMcpHost(run) })
    const failed = (await page()).servers[0]
    assert.equal(failed.toolCountUnavailable, true)
    assert.equal(failed.tools, undefined)
    assert.equal(failed.toolCount, undefined)
    assert.ok(requests > 0)
    assert.equal(delegated, 0)
    await assert.rejects(testStudioServer(mergedMcpHost(run), { name: 'fixture' }), error => {
      assert.match(error.message, /MCP 服务鉴权或权限不足（HTTP 401）/)
      assert.doesNotMatch(error.message, /Studio MCP 接口鉴权|private upstream/)
      return true
    })
    status = 200
    const empty = (await page()).servers[0]
    assert.equal(empty.toolCountUnavailable, undefined)
    assert.equal(empty.toolCount, 0)
    assert.deepEqual(empty.tools, [])
  } finally { await new Promise(resolve => server.close(resolve)) }
})
