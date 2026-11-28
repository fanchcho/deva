import './support/home.mjs'
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import { parseAskQuestions } from '../src/main/services/ask-questions.ts'
import { fmScalar, parseFrontmatter } from '../src/main/services/frontmatter.ts'
import { acceptExternalAttachment } from '../src/main/services/attachments.ts'

test('question options normalize punctuation and frontmatter preserves bracketed values', () => {
  const [question] = parseAskQuestions({ question: '选择', options: ['Custom...', '自己输入…', '手动输入。', 'Other', '[literal]'] })
  assert.deepEqual(question.options.map(o => o.label), ['Other', '[literal]'])
  for (const value of ['[literal]', 'left[', ']right', 'a:b', '#tag', '{x}', '中文 "quote"', 'plain']) {
    const doc = `---\nname: ${fmScalar(value)}\n---\nbody`
    assert.equal(parseFrontmatter(doc).data.name, value)
  }
})

const controls = String.fromCharCode(...Array.from({ length: 32 }, (_, i) => i))
const name = `结果😀${controls}:?.txt`
const expected = '结果😀' + '_'.repeat(34) + '.txt'

test('pasted attachment replaces all C0 controls without losing Unicode or payload bytes', async () => {
  const bytes = Buffer.from('pasted normalization')
  const file = await acceptExternalAttachment({ name, mime: 'text/plain', size: bytes.length, data: bytes })
  try {
    assert.equal(file.name, expected)
    assert.equal(file.supported, true)
    assert.deepEqual(await fs.readFile(file.path), bytes)
  } finally { await fs.rm(path.dirname(file.path), { recursive: true }) }
})

