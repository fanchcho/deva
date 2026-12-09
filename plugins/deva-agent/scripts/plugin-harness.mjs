import { fileURLToPath } from 'node:url'
import { existsSync, readFileSync } from 'node:fs'
import { runProjectCli } from '../sdk/harness/project.mjs'
// Only the source checkout has Desktop; installed packages remain self-contained.
const desktop = new URL('../../../apps/desktop/package.json', import.meta.url)
if (process.argv[2] === 'check' && existsSync(desktop)) {
  const expected = JSON.parse(readFileSync(desktop, 'utf8')).version
  for (const file of ['package.json', 'plugin.json']) {
    const actual = JSON.parse(readFileSync(new URL(`../${file}`, import.meta.url), 'utf8')).version
    if (actual !== expected) throw new Error(`${file}: ${actual} must follow Deva ${expected}`)
  }
}
await runProjectCli(fileURLToPath(new URL('../', import.meta.url)), process.argv.slice(2))
