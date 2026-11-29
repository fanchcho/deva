import { beforeEach, afterEach } from 'node:test'
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
const base = fileURLToPath(new URL('../../../../out/agent-tmp/memory-tests/', import.meta.url))
mkdirSync(base, { recursive: true })
let home
beforeEach(() => { home = mkdtempSync(join(base, 'home-')); process.env.DEVA_HOME = home })
afterEach(() => { if (home) rmSync(home, { recursive: true, force: true }) })
