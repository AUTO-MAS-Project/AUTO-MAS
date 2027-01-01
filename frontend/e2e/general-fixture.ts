import { expect, test as base } from './fixtures'

const backend = 'http://127.0.0.1:' + (process.env.AUTO_MAS_E2E_BACKEND_PORT ?? '36174')

/** 通用脚本仅在配套发行包或插件源码参与验收时可用。指定了插件但加载失败应报错。 */
export const test = base.extend({
  app: async ({ app, request }, use) => {
    const result = await (await request.get(backend + '/api/scripts/types')).json()
    expect(result.code).toBe(200)
    const required =
      process.env.AUTO_MAS_E2E_REQUIRE_ALL_PLUGINS === '1' ||
      /auto_mas_general_adapter-/i.test(process.env.AUTO_MAS_E2E_EXTRA_WHEELS ?? '')
    test.skip(!required && !result.types.includes('General'), 'General adapter not installed')
    expect(result.types).toContain('General')
    await use(app)
  },
})
export { expect }
