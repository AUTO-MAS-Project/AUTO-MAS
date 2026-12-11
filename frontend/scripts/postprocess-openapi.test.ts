import { execFileSync } from 'node:child_process'
import { copyFile, mkdir, mkdtemp, readFile, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { generate } from 'openapi-typescript-codegen'
import { expect, it } from 'vite-plus/test'

it('复用相同的输入契约，重新生成时保留新增的只写字段和独立枚举', async () => {
  // 生成器要求输出位于当前工作目录内。
  const temporary = join(process.cwd(), 'test-results')
  await mkdir(temporary, { recursive: true })
  const root = await mkdtemp(join(temporary, 'mas-openapi-'))
  try {
    await mkdir(join(root, 'scripts'))
    const script = join(root, 'scripts/postprocess-openapi.mjs')
    await copyFile(new URL('./postprocess-openapi.mjs', import.meta.url), script)
    const output = join(root, 'src/api')
    const model = (name: string) => readFile(join(output, 'models', name + '.ts'), 'utf8')
    const record = { type: 'object', properties: { label: { type: 'string' } } }
    const mode = { type: 'string', enum: ['On', 'Off'] }
    const regenerate = async (properties: Record<string, { type: string }>) => {
      const schemas = {
        Record: record,
        RecordInput: { ...record, properties },
        Mode: mode,
        ModeInput: mode,
      }
      await generate({
        input: {
          openapi: '3.0.0',
          info: { title: 'test', version: '1' },
          paths: {},
          components: { schemas },
        },
        output,
      })
      execFileSync(process.execPath, [script])
    }
    await regenerate(record.properties)
    expect(await model('RecordInput')).toContain(
      "export type { Record as RecordInput } from './Record'"
    )
    expect(await model('ModeInput')).toContain('export enum ModeInput')
    expect(await model('Record')).not.toMatch(/\n\n$/)
    expect(await model('RecordInput')).not.toMatch(/\n\n$/)

    await regenerate({ ...record.properties, secret: { type: 'string' } })
    expect(await model('RecordInput')).toContain('secret?: string')
    expect(await model('Record')).not.toContain('secret')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})
