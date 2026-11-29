import { rmSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const repo = fileURLToPath(new URL('../../../', import.meta.url))
const dist = fileURLToPath(new URL('../dist/', import.meta.url))
const tracked = execFileSync('git', ['ls-files', '--', 'apps/desktop/dist'], { cwd: repo, encoding: 'utf8' })
if (tracked.trim()) throw new Error(`Refusing to delete tracked dist files:\n${tracked}`)
rmSync(dist, { recursive: true, force: true })
console.log(`Cleaned ${dist}`)
