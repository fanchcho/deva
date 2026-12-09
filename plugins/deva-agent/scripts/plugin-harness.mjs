import { fileURLToPath } from 'node:url'
import { existsSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { runProjectCli } from '../sdk/harness/project.mjs'
// 源码仓库检查 Deva 统一版本；独立安装包仍只需通过 SDK 清单校验。
const versions = new URL('../../../out/scripts/check-versions.mjs', import.meta.url)
if (process.argv[2] === 'check' && existsSync(versions)) {
  execFileSync(process.execPath, [fileURLToPath(versions)], { stdio: 'inherit' })
}
await runProjectCli(fileURLToPath(new URL('../', import.meta.url)), process.argv.slice(2))
