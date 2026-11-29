import assert from 'node:assert/strict'
import fs from 'node:fs'
import { execFileSync } from 'node:child_process'

process.on('uncaughtException', error => {
  console.error(error)
  if (process.env.GITHUB_ACTIONS) console.log(`::error title=Docker assertion::${String(error.stack || error).replaceAll('%', '%25').replaceAll('\r', '%0D').replaceAll('\n', '%0A')}`)
  process.exit(1)
})

const dir = '.tmp/docker-ci'
fs.mkdirSync(dir, { recursive: true })
const docker = (...args) => execFileSync('docker', args, { encoding: 'utf8' }).trim()
const base = ['compose', '-f', 'apps/web/docker-compose.yml']
const overlay = [...base, '-f', 'apps/web/docker-compose.build.yaml']
const name = `deva-ci-${process.env.GITHUB_RUN_ID || 'local'}-${process.env.GITHUB_RUN_ATTEMPT || '1'}`
const image = 'deva-web:ci'
const notice = text => { console.log(text); if (process.env.GITHUB_ACTIONS) console.log(`::notice title=Docker CI evidence::${text}`) }

if (process.argv[2] === 'config') {
  for (const [kind, args] of [['default', base], ['build', overlay]]) {
    const raw = docker(...args, 'config', '--format', 'json')
    fs.writeFileSync(`${dir}/${kind}.json`, raw)
    const c = JSON.parse(raw), app = c.services['deva-web'], watcher = c.services.watchtower
    assert.equal(c.name, 'web')
    assert.equal(c.volumes['deva-data'].name, 'web_deva-data')
    assert.ok(app.volumes.some(v => v.source === 'deva-data' && v.target === '/data'))
    assert.equal(Number(app.mem_limit), 1280 * 1024 * 1024)
    assert.equal(Number(app.memswap_limit), Number(app.mem_limit))
    assert.equal(app.labels['com.centurylinklabs.watchtower.scope'], 'deva')
    assert.equal(app.labels['com.centurylinklabs.watchtower.enable'], 'true')
    assert.equal(watcher.environment.WATCHTOWER_SCOPE, 'deva')
    assert.equal(watcher.environment.WATCHTOWER_LABEL_ENABLE, 'true')
    assert.equal(watcher.labels['com.centurylinklabs.watchtower.scope'], 'deva')
    assert.ok(watcher.volumes.some(v => v.source === '/var/run/docker.sock' && v.target === '/var/run/docker.sock' && v.read_only))
    assert.equal(watcher.image, 'containrrr/watchtower:1.7.1')
    assert.equal(app.pull_policy, kind === 'default' ? 'always' : 'build')
    assert.equal(app.image, kind === 'default' ? 'ghcr.io/sqfcyily/deva:latest' : 'deva-web:local')
    if (kind === 'default') assert.equal(app.build, undefined)
    else assert.equal(app.build.dockerfile, 'apps/web/Dockerfile')
    notice(`PASS compose ${kind}: volume=web_deva-data memory=${app.mem_limit} pull_policy=${app.pull_policy} scope=deva socket=ro`)
  }
} else if (process.argv[2] === 'run') {
  const meta = JSON.parse(docker('image', 'inspect', image))[0]
  fs.writeFileSync(`${dir}/image.json`, JSON.stringify(meta, null, 2))
  notice(`IMAGE id=${meta.Id} size_bytes=${meta.Size}`)
  docker('network', 'create', name)
  docker('volume', 'create', name)
  docker('run', '-d', '--name', name, '--network', name, '-v', `${name}:/data`, '-p', '127.0.0.1::7080',
    '-e', 'DEVA_WEB_ADMIN_PASSWORD=ci-test-password', '-e', 'DEVA_UPDATE_CHECK_MINUTES=-1', image)
  let healthy = false
  for (let i = 0; i < 90; i++) {
    const state = JSON.parse(docker('inspect', name))[0].State
    assert.equal(state.Running, true, JSON.stringify(state))
    if (state.Health.Status === 'healthy') { healthy = true; break }
    assert.notEqual(state.Health.Status, 'unhealthy', JSON.stringify(state.Health))
    await new Promise(r => setTimeout(r, 2000))
  }
  assert.ok(healthy, 'container health timeout')
  const port = docker('port', name, '7080/tcp').split(':').at(-1)
  const url = `http://127.0.0.1:${port}`
  const request = async (path, expected, options = {}) => {
    const r = await fetch(url + path, { redirect: 'manual', ...options })
    notice(`${options.method || 'GET'} ${path} ${r.status}`)
    assert.equal(r.status, expected, path); return r
  }
  await request('/healthz', 200)
  await request('/favicon.svg', 200)
  await request('/api/me', 401)
  const login = await request('/login', 302, { method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded' }, body: 'username=admin&password=ci-test-password' })
  const cookie = login.headers.getSetCookie().map(s => s.split(';')[0]).join('; ')
  const headers = { cookie }
  const html = await (await request('/', 200, { headers })).text()
  const asset = html.match(/(?:src|href)="((?:\.\/|\/)assets\/[^"?]+\.(?:js|css))"/)
  assert.ok(asset, 'renderer asset missing'); await request(new URL(asset[1], url).pathname, 200, { headers })
  const boot = await (await request('/boot.js', 200, { headers })).text()
  const csrf = /__DEVA_CSRF__="([^"]+)"/.exec(boot)[1]
  const result = await (await request('/api/invoke', 200, { method: 'POST', headers: { cookie, 'content-type': 'application/json', 'x-deva-csrf': csrf }, body: JSON.stringify({ channel: 'config:get', args: [] }) })).json()
  assert.equal(result.ok, true, JSON.stringify(result))
  assert.equal(docker('exec', name, 'stat', '-c', '%u', '/proc/1'), '1000')
  docker('exec', '-u', '1000', name, 'sh', '-c', 'touch /data/ci-write && test -w /data/ci-write')
  notice('PASS container healthy; renderer and actual backend config:get; uid=1000; data volume writable')
} else if (process.argv[2] === 'cleanup') {
  if (docker('ps', '-aq', '--filter', `name=^/${name}$`)) {
    fs.writeFileSync(`${dir}/container.log`, docker('logs', name))
    fs.writeFileSync(`${dir}/container.json`, docker('inspect', name))
    docker('rm', '-f', name)
  }
  if (docker('network', 'ls', '-q', '--filter', `name=^${name}$`)) docker('network', 'rm', name)
  if (docker('volume', 'ls', '-q', '--filter', `name=^${name}$`)) docker('volume', 'rm', name)
  assert.equal(docker('ps', '-aq', '--filter', `name=^/${name}$`), '')
  fs.writeFileSync(`${dir}/cleanup.log`, 'DOCKER_CLEANED container/network/volume\n')
  notice('DOCKER_CLEANED container/network/volume')
} else throw new Error('expected config, run or cleanup')
