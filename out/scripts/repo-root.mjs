import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
export const repoRoot = execFileSync('git', ['rev-parse', '--show-toplevel'], { cwd: fileURLToPath(new URL('.', import.meta.url)), encoding: 'utf8' }).trim()
