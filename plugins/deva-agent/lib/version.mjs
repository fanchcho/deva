import { readFileSync } from 'node:fs'

function packageVersion() {
  try {
    return JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version || '0.1.0'
  } catch {
    return '0.1.0'
  }
}

export const PLUGIN_VERSION = packageVersion()
export const MODEL_USER_AGENT = `deva/${PLUGIN_VERSION}`
