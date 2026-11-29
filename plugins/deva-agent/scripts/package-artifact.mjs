import { mkdirSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'

const plugin = fileURLToPath(new URL('../', import.meta.url))
const repo = fileURLToPath(new URL('../../../', import.meta.url))
const output = join(repo, 'out/artifacts')
const runtime = join(repo, 'out/agent-tmp/plugin-package')
mkdirSync(output, { recursive: true })
mkdirSync(runtime, { recursive: true })
for (const [directory, matches] of [
  [plugin, name => /^studio-plugin-deva-.*\.tgz$/.test(name)],
  [output, name => /\.tgz(?:\.sha256)?$/.test(name)],
]) {
  for (const name of readdirSync(directory).filter(matches)) {
    const file = join(directory, name)
    if (execFileSync('git', ['ls-files', '--', file], { cwd: repo, encoding: 'utf8' }).trim()) {
      throw new Error(`Refusing to remove tracked artifact: ${file}`)
    }
    rmSync(file)
  }
}
const manifest = JSON.parse(readFileSync(join(plugin, 'package.json'), 'utf8'))
execFileSync(process.platform === 'win32' ? 'npm.cmd' : 'npm', ['pack', '--pack-destination', output], {
  cwd: plugin, stdio: 'inherit', shell: process.platform === 'win32',
  env: { ...process.env, TMPDIR: runtime, TMP: runtime, TEMP: runtime },
})
const artifact = join(output, 'studio-plugin-deva.tgz')
renameSync(join(output, `${manifest.name}-${manifest.version}.tgz`), artifact)
const hash = createHash('sha256').update(readFileSync(artifact)).digest('hex')
writeFileSync(`${artifact}.sha256`, `${hash}  studio-plugin-deva.tgz\n`)
console.log(JSON.stringify({ artifact, version: manifest.version, sha256: hash }))
