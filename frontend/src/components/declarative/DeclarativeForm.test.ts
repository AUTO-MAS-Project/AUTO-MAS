// @vitest-environment vue-client
import { afterEach, beforeEach, describe, expect, it, vi } from 'vite-plus/test'
import { computed, createSSRApp, defineComponent, h, nextTick, reactive, ref } from 'vue'
import axios, { type AxiosResponse } from 'axios'
import { deferred, fire, testView } from '../../../tests/vueRenderer'
import { renderToString } from '@vue/server-renderer'
import { createI18n } from 'vue-i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import Antd, { InputNumber } from 'ant-design-vue'
import zhCN from '../../../../res/i18n/zh_CN.json'
import { ExecutionSessionService, PathKind, Service, TriggerUiState } from '@/api'
import { useDeclarativeOptions } from '@/shared/composables/useDeclarativeOptions'
import { usePluginSettingsDraft } from '@/shared/composables/usePluginSettingsDraft'
import { pathFilters } from '@/shared/utils/scriptFileFilters'
import { requestApi } from '@/shared/utils/apiResult'
import { declarativeTables, declarativeGroups, visibleGroups } from './declarativeLayout'
import DeclarativeForm from './DeclarativeForm.vue'

vi.mock('@/components/DocLink.vue', () => ({ default: { render: () => null } }))

beforeEach(() => vi.stubGlobal('window', {}))
afterEach(() => vi.unstubAllGlobals())

function mountForm(
  props: () => InstanceType<typeof DeclarativeForm>['$props'],
  client: QueryClient
) {
  const view = testView(defineComponent(() => () => h(DeclarativeForm, props())))
  view.stub({
    ASteps: 'steps',
    AFlex: 'div',
    ATable: 'table',
    AButton: 'button',
    AInput: 'input',
    AInputPassword: 'input',
    ASelect: 'select',
  })
  view.app.use(VueQueryPlugin, { queryClient: client }).use(
    createI18n({
      legacy: false,
      locale: 'en',
      missingWarn: false,
      fallbackWarn: false,
      messages: { en: { demo: { steps: { start: { label: 'Translated start' } } } } },
    })
  )
  view.mount()
  return view
}

/** 经插件表单进入真实 AntD 表格，用同一组数据验证表头、可见字段和编辑坐标。 */
async function render(
  transpose: boolean,
  includeOptionsGroup = true,
  errors: Record<string, string> = {
    'alpha.enabled': 'invalid switch',
    'alpha.missing_dir': 'missing directory',
  }
) {
  const update = vi.fn()
  const action = vi.fn()
  const edit = new Map<string, (value: string) => void>()
  const selectAction = new Map<string, () => void>()
  const pick = new Map<string, () => void>()
  const groups = [
    {
      name: 'alpha',
      hints: [
        { field: 'name' },
        { field: 'note' },
        { field: 'on', component: 'switch' },
        { field: 'count', component: 'number', min: 0, step: 0.1 },
        { field: 'extra' },
        { field: 'enabled', component: 'switch' },
        { field: 'locked', component: 'switch', editable: false },
        {
          field: 'layout',
          component: 'segmented',
          widget: 'segmented',
          options: [{ value: false }],
        },
        {
          field: 'single',
          component: 'switch',
          description: 'Check for updates before starting each new run.',
        },
        { field: 'notes', widget: 'textarea' },
        {
          field: 'exe',
          component: 'path',
          path_kind: PathKind.FILE,
          path_must_exist: true,
          path_extensions: ['exe'],
        },
        {
          field: 'missing_dir',
          component: 'path',
          path_kind: PathKind.FOLDER,
          path_must_exist: true,
        },
      ],
    },
    { name: 'beta', hints: [{ field: 'name' }] },
    {
      name: 'other',
      hints: [
        { field: 'device', component: 'select', endpoint: '/api/plugin/options/games' },
        {
          field: 'refresh',
          component: 'button',
          description: 'Refresh now',
        },
      ],
    },
  ]
  const values = {
    alpha: {
      name: 'A1',
      note: 'A2',
      extra: 'outside',
      on: true,
      count: 4,
      enabled: true,
      exe: 'old.exe',
    },
    beta: { name: 'B1', note: 'hidden' },
  }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } })
  await client.prefetchQuery({
    queryKey: ['plugins', 'field-options', 'uid', '/api/plugin/options/games', []],
    queryFn: () => Promise.reject(new Error('options unavailable')),
  })
  const app = createSSRApp(() =>
    h(DeclarativeForm, {
      groups: includeOptionsGroup ? groups : groups.slice(0, 2),
      values,
      uid: 'uid',
      namespace: 'demo',
      scope: 'script',
      tables: declarativeTables({
        tables: [
          {
            key: 'matrix',
            rows: ['name', 'note', 'on', 'count'],
            columns: ['alpha', 'beta'],
            transpose,
          },
          { key: 'invisible', rows: ['absent'], columns: ['beta'], transpose: false },
        ],
      }),
      errors,
      'onUpdate:value': update,
      onAction: action,
    })
  )
  app.use(Antd)
  app.use(VueQueryPlugin, { queryClient: client })
  app.use(
    createI18n({
      legacy: false,
      locale: 'en',
      missingWarn: false,
      fallbackWarn: false,
      messages: {
        en: {
          demo: { matrix: { label: 'Matrix' }, alpha: { label: 'First', name: { label: 'name' } } },
        },
      },
    })
  )
  let numeric: Record<string, unknown> = {}
  let columns: Array<{ key: string; width?: number; align?: string }> = []
  app.mixin({
    created() {
      if (this.$options.__name === 'DeclarativeControl' && this.$props.component === 'button')
        selectAction.set(String(this.$props.label), () => this.$emit('update:modelValue', true))
      if (this.$options.name === 'AButton' && this.$attrs['aria-label'])
        pick.set(String(this.$attrs['aria-label']), () => this.$emit('click'))
      if (this.$options.name === 'AInputNumber') numeric = this.$props
      if (this.$options.name === 'ATable') columns = this.$props.columns
      if (this.$options.name === 'AInput') {
        edit.set(String(this.$props.value), value => this.$emit('update:value', value))
      }
    },
  })
  const html = await renderToString(app)
  client.clear()
  return { html, edit, update, action, selectAction, pick, columns, numeric }
}

it.each([
  ['script', 'plain'],
  ['user', 'plain'],
  ['settings', 'card'],
] as const)('预设界面按 %s 所在的页面容器选择分组样式', (scope, variant) => {
  const client = new QueryClient()
  const view = mountForm(
    () => ({
      groups: [{ name: 'info', hints: [{ field: 'name', component: 'input' }] }],
      values: { info: { name: '' } },
      uid: 'preset-section',
      namespace: 'demo',
      scope,
    }),
    client
  )
  try {
    const section = view.all().find(node => String(node.props.class).includes('form-section'))
    expect(section?.props.class).toContain('ui-section-card--' + variant)
  } finally {
    view.app.unmount()
    client.clear()
  }
})

it('通知渠道在报告选项之后分两行占满，禁用状态来自后端声明', () => {
  const client = new QueryClient()
  const view = mountForm(
    () => ({
      groups: [
        {
          name: 'notify',
          hints: [
            { field: 'to_address', component: 'input', span: 18, editable: false },
            { field: 'server_chan_key', component: 'password', span: 18, editable: false },
            { field: 'enabled', component: 'switch', editable: true },
            { field: 'if_send_mail', component: 'switch', span: 6, editable: false },
            { field: 'if_send_statistic', component: 'switch', editable: false },
            { field: 'if_server_chan', component: 'switch', span: 6, editable: false },
          ],
        },
      ],
      values: {
        notify: {
          enabled: false,
          if_send_statistic: true,
          if_send_mail: true,
          to_address: '',
          if_server_chan: false,
          server_chan_key: '',
        },
      },
      uid: 'notification-layout',
      namespace: 'demo',
      scope: 'user',
    }),
    client
  )
  try {
    const rows = view.all().filter(node => node.props.class === 'config-field-grid')
    expect(rows).toHaveLength(3)
    expect(view.text(rows[0])).toContain('if_send_statistic')
    expect(view.text(rows[1])).toContain('if_send_mail')
    expect(view.text(rows[1])).toContain('to_address')
    expect(view.text(rows[2])).toContain('if_server_chan')
    expect(view.text(rows[2])).toContain('server_chan_key')
    expect(
      view
        .all()
        .filter(
          node =>
            node.props['aria-label'] === 'enabled' &&
            String(node.props.class ?? '').includes('declarative-field')
        )
    ).toHaveLength(1)
    expect(
      view
        .all()
        .filter(node => node.tag === 'input')
        .every(node => node.props.disabled === true)
    ).toBe(true)
  } finally {
    view.app.unmount()
    client.clear()
  }
})

describe('插件声明式表格与字段反馈', () => {
  it('布尔状态按钮切换真实布尔值并保存，只读时不提交，也不触发动作', async () => {
    const values = reactive({ options: { enabled: false } })
    const disabled = ref(false)
    const action = vi.fn()
    const commit = vi.fn()
    const client = new QueryClient()
    const view = mountForm(
      () => ({
        groups: [{ name: 'options', hints: [{ field: 'enabled', component: 'switch' }] }],
        values,
        disabled: disabled.value,
        uid: 'boolean-options',
        namespace: 'demo',
        scope: 'user',
        'onUpdate:value': (_group: string, _field: string, value: unknown) => {
          values.options.enabled = value as boolean
        },
        onAction: action,
        onCommit: commit,
      }),
      client
    )
    const toggle = () =>
      view.all().find(node => node.tag === 'button' && 'aria-pressed' in node.props)!
    try {
      expect(toggle().props['aria-pressed']).toBe(false)
      const parents = []
      for (let node = toggle().parent; node; node = node.parent)
        parents.push(String(node.props.class ?? ''))
      expect(parents).toContain('section-header')
      await fire(toggle(), 'onClick')
      expect(values.options.enabled).toBe(true)
      expect(toggle().props['aria-pressed']).toBe(true)
      expect(commit).toHaveBeenCalledWith('options', 'enabled')
      disabled.value = true
      await nextTick()
      await fire(toggle(), 'onClick')
      expect(values.options.enabled).toBe(true)
      expect(action).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
      client.clear()
    }
  })

  it('数字控件按词条显示特殊值和单位，支持直接编辑及小数步进', async () => {
    const values = reactive<Record<string, Record<string, unknown>>>({
      run: { duration: -1, proxy_times_limit: 0, Ratio: 0.2 },
    })
    const client = new QueryClient()
    const view = testView(
      defineComponent(
        () => () =>
          h(DeclarativeForm, {
            uid: 'uid',
            namespace: 'demo',
            scope: 'script',
            groups: [
              {
                name: 'run',
                hints: [
                  { field: 'duration', component: 'number', min: -1, precision: 0 },
                  { field: 'proxy_times_limit', component: 'number', min: 0, max: 4, precision: 0 },
                  { field: 'Ratio', component: 'number', min: 0, max: 0.3, step: 0.1 },
                ],
              },
            ],
            values,
            'onUpdate:value': (group, field, value) => (values[group]![field] = value),
          })
      )
    )
    view.app.component('AInputNumber', InputNumber)
    view.app.use(VueQueryPlugin, { queryClient: client }).use(
      createI18n({
        legacy: false,
        locale: 'zh-CN',
        flatJson: true,
        missingWarn: false,
        messages: {
          'zh-CN': {
            ...zhCN,
            'demo.run.proxy_times_limit.label': '账号单日代理次数上限',
            'demo.run.duration.unit': '天',
            'demo.run.duration.valueLabels.-1': '无限',
            'demo.run.proxy_times_limit.unit': '次 / 天',
            'demo.run.proxy_times_limit.zeroLabel': '不限制',
          },
        },
      })
    )
    view.mount()
    const field = (name: string) => view.all().find(el => el.props['aria-label'] === name)!
    const spinbutton = (name: string) =>
      view.all(field(name)).find(el => el.props.role === 'spinbutton')!
    const button = (name: string, label: string) =>
      view.all(field(name)).find(el => el.tag === 'button' && el.props['aria-label'] === label)!
    const daily = zhCN['core.edit.runsPerDayThis']
    const input = spinbutton(daily)
    try {
      const duration = spinbutton('duration')
      expect(view.text(field('duration'))).toContain('无限')
      expect(view.text(field('duration'))).not.toContain('天')
      await fire(duration, 'onFocus', {})
      expect(duration.props.value).toBe('-1')
      expect(view.text(field('duration'))).not.toContain('无限')
      await fire(duration, 'onBlur', {})
      expect(view.text(field('duration'))).toContain('无限')
      expect(values.run?.duration).toBe(-1)
      await fire(button('duration', '增加'), 'onClick')
      expect(values.run?.duration).toBe(0)
      expect(view.text(field('duration'))).toContain('天')
      expect(view.text(field('duration'))).not.toContain('无限')

      expect(input.props.value).toBe('0')
      expect(view.text(field(daily))).toContain('不限制')
      expect(button(daily, '减少').props.disabled).toBe(true)

      await fire(button(daily, '增加'), 'onClick')
      expect(input.props.value).toBe('1')
      expect(view.text(field(daily))).toContain('次 / 天')
      await fire(button(daily, '减少'), 'onClick')
      expect(spinbutton(daily)).toBe(input)
      expect(input.props.value).toBe('0')

      await fire(input, 'onFocus', {})
      expect(view.text(field(daily))).not.toContain('不限制')
      await fire(input, 'onInput', { target: { value: '3' } })
      await fire(input, 'onBlur', {})
      expect(values.run?.proxy_times_limit).toBe(3)
      expect(input.props.value).toBe('3')

      await fire(button('Ratio', '增加'), 'onClick')
      expect(values.run?.Ratio).toBe(0.3)
      expect(spinbutton('Ratio').props.value).toBe('0.3')
      expect(button('Ratio', '增加').props.disabled).toBe(true)
    } finally {
      view.app.unmount()
      client.clear()
    }
  })

  it('响应式扩展名生成的文件筛选器可通过 Electron IPC 结构化克隆', () => {
    const filters = pathFilters('配置', reactive(['json', 'toml']))
    expect(structuredClone(filters)).toEqual([{ name: '配置', extensions: ['json', 'toml'] }])
  })

  it('系统目录和文件选择保留筛选器，取消后保留草稿', async () => {
    const selectFolder = vi.fn().mockResolvedValueOnce(null).mockResolvedValueOnce('D:/folder')
    const selectFile = vi.fn().mockResolvedValueOnce([]).mockResolvedValueOnce(['D:/demo.exe'])
    vi.stubGlobal('window', { electronAPI: { selectFolder, selectFile } })
    const { pick, update } = await render(false, false)
    pick.get('core.edit.pickDirectory')!()
    pick.get('core.comp.pickFile')!()
    await nextTick()
    expect(update).not.toHaveBeenCalled()
    expect(selectFolder).toHaveBeenCalledOnce()
    expect(selectFile).toHaveBeenCalledWith([{ name: 'exe', extensions: ['exe'] }])
    pick.get('core.edit.pickDirectory')!()
    pick.get('core.comp.pickFile')!()
    await nextTick()
    expect(update.mock.calls).toEqual([
      ['alpha', 'missing_dir', 'D:/folder'],
      ['alpha', 'exe', 'D:/demo.exe'],
    ])
  })
  it('浏览器开发模式保留路径控件，禁用原生选择按钮并允许手动编辑和清空', async () => {
    vi.stubGlobal('window', { __AUTO_MAS_BROWSER_DEV_MODE__: true })
    const { html, pick, edit, update } = await render(false, false)
    expect(pick.has('core.comp.pickFile')).toBe(true)
    expect(pick.has('core.edit.pickDirectory')).toBe(true)
    expect(html).toMatch(/<button(?=[^>]*aria-label="core.comp.pickFile")(?=[^>]*disabled)[^>]*>/)
    expect(html).not.toContain('core.plugins.pathMustExistHint')
    expect(html.match(/<input\b[^>]*value="old.exe"[^>]*>/)?.[0]).not.toContain('readonly')
    edit.get('old.exe')!('new.exe')
    edit.get('old.exe')!('')
    expect(update.mock.calls).toEqual([
      ['alpha', 'exe', 'new.exe'],
      ['alpha', 'exe', null],
    ])
  })
  it('步骤保留同一编辑稿，错误定位到收起的表格，同 UID 重读保留展开选择', async () => {
    const draft = usePluginSettingsDraft()
    draft.reset({ Main: { path: 'old' }, run: { Count: 2 } }, { keepDraft: false })
    const uid = ref('uid')
    const groups = ref([
      { name: 'Main', hints: [{ field: 'path' }] },
      { name: 'run', hints: [{ field: 'Count' }] },
    ])
    const finish = vi.fn()
    const client = new QueryClient()
    const view = mountForm(
      () => ({
        uid: uid.value,
        namespace: 'demo',
        scope: 'script',
        groups: groups.value,
        values: draft.values,
        errors: draft.errors.value,
        steps: [
          { key: 'start', title: 'Ignored title' },
          { key: 'empty' },
          { key: 'run', title: 'Run options' },
        ],
        sections: {
          'group:Main': { collapsible: true, default_collapsed: true },
          'table:retries': { step: 'run', collapsible: true, default_collapsed: true },
        },
        tables: [{ key: 'retries', rows: ['run'], columns: ['Count'] }],
        'onUpdate:value': draft.update,
        onFinish: finish,
      }),
      client
    )
    const click = (label: string) => fire(view.find('button', label)!, 'onClick')
    const toggle = () => view.all().find(node => 'aria-expanded' in node.props)!
    try {
      expect(view.find('steps')!.props.items).toMatchObject([
        { title: 'Translated start' },
        { title: 'Run options' },
      ])
      expect(toggle().props['aria-expanded']).toBe(false)
      await fire(toggle(), 'onClick')
      await fire(view.find('input')!, 'onUpdate:value', 'new')
      await click('core.edit.next')
      expect(toggle().props['aria-expanded']).toBe(false)
      await fire(toggle(), 'onClick')
      groups.value = [...groups.value]
      await nextTick()
      expect(toggle().props['aria-expanded']).toBe(true)
      await click('core.taskboard.complete')
      expect(finish).toHaveBeenCalledOnce()
      await fire(toggle(), 'onClick')
      await click('core.edit.previousStep')
      expect(toggle().props['aria-expanded']).toBe(true)
      expect(view.find('input')!.props.value).toBe('new')
      await requestApi(
        async () => ({ code: 422, fieldErrors: { 'run.Count': 'invalid' } }),
        'save failed'
      ).catch(draft.saveFailed)
      await nextTick()
      expect(view.find('steps')!.props.current).toBe(1)
      expect(toggle().props['aria-expanded']).toBe(true)
      uid.value = 'other'
      await nextTick()
      expect(view.find('steps')!.props.current).toBe(0)
      await fire(view.find('steps')!, 'onUpdate:current', 1)
      expect(toggle().props['aria-expanded']).toBe(false)
    } finally {
      view.app.unmount()
      client.clear()
    }
  })

  it('级联查询只发送草稿里的可见依赖，迟到及失败的响应保留选择', async () => {
    const profile = {
      field: 'Profile',
      component: 'select',
      option_source: 'profiles',
      depends_on: {
        region: 'Setup.Region',
        limit: 'Setup.Limit',
        trial: 'Setup.Trial',
      },
    }
    const hints = [
      { field: 'Region' },
      { field: 'Limit' },
      { field: 'Trial' },
      profile,
      { field: 'password', secret: true },
      { field: 'Token', masked: true },
      ...['password', 'Token', 'Hidden'].map(field => ({
        field: 'By' + field,
        option_source: 'denied',
        depends_on: { q: 'Setup.' + field },
      })),
    ]
    const draft = reactive({
      Region: null as string | null,
      Limit: 0,
      Trial: false,
      Profile: 7 as number | boolean,
      password: 'private',
      Token: 'masked',
      Hidden: 'hidden',
    })
    const pending = new Map<string, ReturnType<typeof deferred<AxiosResponse>>>()
    const urls: URL[] = []
    const http = vi.spyOn(axios, 'request').mockImplementation(config => {
      const url = new URL(config.url!, 'http://mas.test')
      urls.push(url)
      const response = deferred<AxiosResponse>()
      pending.set(url.searchParams.get('region')!, response)
      return response.promise
    })
    const complete = (region: string, values: Array<boolean | number>) =>
      pending.get(region)!.resolve({
        status: 200,
        data: { code: 200, data: values.map(value => ({ value })) },
      } as AxiosResponse)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalid = vi.fn()
    const view = mountForm(
      () => ({
        uid: 'uid',
        namespace: 'demo',
        scope: 'script',
        pluginName: 'demo15',
        setupMode: true,
        groups: [{ name: 'Setup', hints }],
        values: { Setup: draft },
        'onUpdate:value': (_, field, value) => Object.assign(draft, { [field]: value }),
        'onUpdate:optionsInvalid': invalid,
      }),
      client
    )
    const region = (value: string) => fire(view.find('input')!, 'onUpdate:value', value)
    const submit = () => view.find('button', 'core.taskboard.complete')!
    try {
      await nextTick()
      expect(urls).toEqual([])
      await region('')
      await vi.waitFor(() => expect(pending.has('')).toBe(true))
      await region('B')
      await vi.waitFor(() => expect(pending.has('B')).toBe(true))
      expect(urls.map(url => [url.pathname, Object.fromEntries(url.searchParams)])).toEqual(
        ['', 'B'].map(region => [
          '/api/plugin/demo15/options/profiles',
          { region, limit: '0', trial: 'false', locale: 'en' },
        ])
      )
      expect(view.find('select')!.props.loading).toBe(true)
      expect(submit().props.disabled).toBe(true)
      complete('B', [true, 3, false])
      await vi.waitFor(() =>
        expect(view.find('p', 'core.plugins.optionUnavailable')?.props.role).toBe('alert')
      )
      expect(invalid).toHaveBeenLastCalledWith(true)
      expect(submit().props.disabled).toBe(true)
      expect(draft.Profile).toBe(7)
      await fire(view.find('select')!, 'onUpdate:value', true)
      complete('', [7])
      await vi.waitFor(() => expect(client.isFetching()).toBe(0))
      expect(view.find('select')!.props.options).toMatchObject([
        { value: true },
        { value: 3 },
        { value: false },
      ])
      expect(view.find('p', 'core.plugins.optionUnavailable')).toBeUndefined()
      expect(invalid).toHaveBeenLastCalledWith(false)
      expect(submit().props.disabled).toBe(false)
      await region('C')
      await vi.waitFor(() => expect(pending.has('C')).toBe(true))
      pending.get('C')!.reject(new Error('offline'))
      await vi.waitFor(() => expect(view.find('p', 'offline')?.props.role).toBe('alert'))
      expect(draft.Profile).toBe(true)
      expect(submit().props.disabled).toBe(true)
      const failed = pending.get('C')
      await fire(view.find('button', 'core.common.retry')!, 'onClick')
      await vi.waitFor(() => expect(pending.get('C')).not.toBe(failed))
      const configurationError = pending.get('C')!
      const detail = 'Save a PlayCover instance in MaaEnd first.'
      configurationError.resolve({ status: 400, data: { detail } } as AxiosResponse)
      await vi.waitFor(() => expect(view.find('p', detail)?.props.role).toBe('alert'))
      await fire(view.find('button', 'core.common.retry')!, 'onClick')
      await vi.waitFor(() => expect(pending.get('C')).not.toBe(configurationError))
      complete('C', [true])
      await vi.waitFor(() => expect(submit().props.disabled).toBe(false))
    } finally {
      view.app.unmount()
      client.clear()
      http.mockRestore()
    }
  })
  it.each([
    {
      transpose: false,
      headers: ['name', 'note'],
      rows: [
        ['First', 'A1', 'A2'],
        ['beta', 'B1'],
      ],
    },
    {
      transpose: true,
      headers: ['First', 'beta'],
      rows: [
        ['name', 'A1', 'B1'],
        ['note', 'A2'],
      ],
    },
  ])('转置=$transpose 时按展示坐标编辑同一个配置字段', async ({ transpose, headers, rows }) => {
    const { html, edit, update } = await render(transpose)
    const head = html.match(/<thead\b[^>]*>([\s\S]*?)<\/thead>/)![1]!
    expect(head).toMatch(new RegExp(headers.join('[\\s\\S]*')))
    const bodyRows = [...html.matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/g)].map(match => match[1]!)
    for (const row of rows) {
      expect(bodyRows.some(markup => new RegExp(row.join('[\\s\\S]*')).test(markup))).toBe(true)
    }
    expect(html).toContain('Matrix')
    expect(html.match(/value="B1"/g)).toHaveLength(1)
    expect(html).not.toContain('value="hidden"')
    expect(html).toContain('value="outside"')
    edit.get('B1')!('changed')
    expect(update).toHaveBeenCalledWith('beta', 'name', 'changed')
  })

  it('保存错误留在对应单元格，选项加载失败在普通字段内显示并可重试', async () => {
    const draft = usePluginSettingsDraft()
    await requestApi(
      async () => ({
        code: 422,
        message: 'invalid settings',
        fieldErrors: { 'beta.name': 'name already exists', 'alpha.extra': 'invalid extra' },
      }),
      'save failed'
    ).catch(draft.saveFailed)
    const { html } = await render(false, true, draft.errors.value)
    const cell = [...html.matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/g)].find(match =>
      match[1]!.includes('value="B1"')
    )
    expect(cell?.[1]).toMatch(/role="alert"[^>]*>name already exists</)
    const ordinary = html.slice(html.indexOf('</table>'))
    expect(ordinary).toMatch(/value="outside"[^<]*(?:<[^>]+>)*invalid extra</)
    expect(html).not.toContain('invalid settings')
    expect(ordinary).toMatch(
      /device[\s\S]*role="alert"[^>]*>options unavailable<[\s\S]*core.common.retry/
    )
  })

  it('同一表单的两种计划和未筛选计划各自请求并缓存选项', async () => {
    const endpoint = '/api/plugin/options/plans'
    const hints = [
      { field: 'first', endpoint, plan_type: 'FirstPlan' },
      { field: 'second', endpoint, plan_type: 'SecondPlan' },
      { field: 'all', endpoint },
    ]
    const request = vi.spyOn(Service, 'pluginPlanOptionsApiPluginOptionsPlansPost')
    const client = new QueryClient({
      defaultOptions: { queries: { enabled: false, retry: false } },
    })
    try {
      for (const label of ['first', 'second', 'all'])
        request.mockResolvedValueOnce({ code: 200, data: [{ value: label, label }] })
      const app = createSSRApp(
        defineComponent({
          async setup() {
            const target = computed(() => ({ uid: 'uid', ui: { hints: { plans: hints } } }))
            const { stateFor } = useDeclarativeOptions(target)
            const lists = await Promise.all(hints.map(hint => stateFor('plans', hint)!.execute()))
            return () => h('span', lists.map(list => list.data?.[0]?.label).join(','))
          },
        })
      )
      app.use(VueQueryPlugin, { queryClient: client })
      app.use(createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false }))
      expect(await renderToString(app)).toContain('first,second,all')
      expect(request.mock.calls.map(([, body]) => body)).toEqual([
        { type: 'FirstPlan' },
        { type: 'SecondPlan' },
        undefined,
      ])
    } finally {
      request.mockRestore()
      client.clear()
    }
  })

  it('队列托管改变时重新读取会话目录，不隐藏或改写当前不可用的保存选择', async () => {
    const script = ref('first')
    const selected = 'local_user:persisted-channel'
    const request = vi.spyOn(
      ExecutionSessionService,
      'executionSessionOptionsApiExecutionSessionOptionsGet'
    )
    const data = (disabled: boolean) => ({
      code: 200,
      data: [
        { value: 'main', label: 'Main' },
        {
          value: selected,
          label: 'User session',
          disabled,
          disabled_reason: disabled ? ('mode_mismatch' as const) : null,
        },
      ],
    })
    request
      .mockResolvedValueOnce(data(true))
      .mockResolvedValueOnce(data(false))
      .mockResolvedValueOnce(data(true))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const update = vi.fn()
    const view = mountForm(
      () => ({
        uid: 'same-queue-item',
        scope: 'script',
        namespace: 'demo',
        groups: [
          {
            name: 'Info',
            hints: [
              {
                field: 'ExecutionSession',
                component: 'select',
                endpoint: '/api/execution-session/options?scope=queue_item',
              },
            ],
          },
        ],
        values: { Info: { ScriptId: script.value, ExecutionSession: selected } },
        'onUpdate:value': update,
      }),
      client
    )
    try {
      await vi.waitFor(() =>
        expect(view.find('select')!.props.options).toContainEqual({
          value: selected,
          label: 'User session · bootstrap.desktopSession.optionDisabledReason.mode_mismatch',
          disabled: true,
        })
      )
      script.value = 'second'
      await vi.waitFor(() =>
        expect(view.find('select')!.props.options).toContainEqual({
          value: selected,
          label: 'User session · bootstrap.desktopSession.runtimeCheckHint',
        })
      )
      // The binding/controller can change without changing the script ID.
      await fire(view.find('select')!, 'onDropdownVisibleChange', true)
      await vi.waitFor(() =>
        expect(view.find('select')!.props.options).toContainEqual({
          value: selected,
          label: 'User session · bootstrap.desktopSession.optionDisabledReason.mode_mismatch',
          disabled: true,
        })
      )
      expect(request.mock.calls).toEqual([
        ['queue_item', 'first'],
        ['queue_item', 'second'],
        ['queue_item', 'second'],
      ])
      expect(update).not.toHaveBeenCalled()
    } finally {
      view.app.unmount()
      request.mockRestore()
      client.clear()
    }
  })

  it('按钮动作按分组和字段名提交启动命令', async () => {
    const { action, selectAction, update } = await render(false)
    selectAction.get('refresh')!()
    expect(action).toHaveBeenCalledWith(
      'other',
      expect.objectContaining({ field: 'refresh', component: 'button' })
    )
    expect(update).not.toHaveBeenCalled()
  })
})

describe('分组实时显隐', () => {
  const groups = declarativeGroups({
    hints: {
      Instance: [{ field: 'RunMode', component: 'select' }],
      server: [{ field: 'Url', show_when: { 'Instance.RunMode': ['server'] } }],
    },
  })

  it('按草稿值过滤 show_when，未命中时整组隐藏', () => {
    const names = (values: Record<string, Record<string, unknown>>) =>
      visibleGroups(groups, values).map(({ name }) => name)
    expect(names({ Instance: { RunMode: 'cli' } })).toEqual(['Instance'])
    expect(names({ Instance: { RunMode: 'server' } })).toEqual(['Instance', 'server'])
  })

  it('按原类型比较，数字 1 与文字 "1" 不互相命中', () => {
    const typed = declarativeGroups({
      hints: {
        Instance: [{ field: 'mode' }],
        server: [{ field: 'Url', show_when: { 'Instance.mode': [1] } }],
      },
    })
    const names = (mode: unknown) =>
      visibleGroups(typed, { Instance: { mode: mode } }).map(({ name }) => name)
    expect(names(1)).toEqual(['Instance', 'server'])
    expect(names('1')).toEqual(['Instance'])
  })

  it('已受理的动作即使未命中 show_when 也保持可见', () => {
    const busyGroups = declarativeGroups({
      hints: {
        Instance: [{ field: 'RunMode' }],
        server: [
          {
            field: 'Restart',
            state: TriggerUiState.BUSY,
            show_when: { 'Instance.RunMode': ['server'] },
          },
        ],
      },
    })
    expect(
      visibleGroups(busyGroups, { Instance: { RunMode: 'cli' } }).map(({ name }) => name)
    ).toEqual(['Instance', 'server'])
  })
})
