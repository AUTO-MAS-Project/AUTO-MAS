globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, ref } = vue

  const GROUPS = ['First', 'Second']

  return defineComponent({
    name: 'Demo15PlanPanel',
    props: {
      panel: { type: Object, required: true },
    },
    setup(props) {
      const saving = ref(false)
      const feedback = ref('')
      const disabled = computed(
        () => props.panel.locked.value || props.panel.busy.value || saving.value
      )

      const readGroup = group => props.panel.values.value?.[group] ?? {}
      const fieldError = (group, field) => props.panel.fieldErrors.value?.[`${group}.${field}`]

      const stageDraft = async (group, field, value) => {
        feedback.value = ''
        const result = await props.panel.saveConfig([{ group, field, value }], 'draft')
        if (!result.ok) feedback.value = result.message || 'Could not update draft.'
      }

      const submit = async () => {
        const changes = GROUPS.flatMap(group => {
          const values = readGroup(group)
          return [
            { group, field: 'Enabled', value: Boolean(values.Enabled) },
            { group, field: 'Count', value: Number(values.Count ?? 0) },
          ]
        })
        saving.value = true
        try {
          const result = await props.panel.saveConfig(changes, 'commit')
          feedback.value = result.ok ? 'Saved' : result.message || 'Could not save the plan.'
        } finally {
          saving.value = false
        }
      }

      const renderGroup = group => {
        const values = readGroup(group)
        const countErr = fieldError(group, 'Count')
        return h('div', { key: group, class: 'demo15-plan-group', 'data-group': group }, [
          h('h4', { class: 'demo15-plan-title' }, group),
          h(ui.SwitchTile, {
            title: 'Enabled',
            checked: Boolean(values.Enabled),
            disabled: disabled.value,
            onChange: checked => void stageDraft(group, 'Enabled', checked),
          }),
          h(
            antd.FormItem,
            {
              label: 'Count',
              class: 'demo15-plan-field',
              validateStatus: countErr ? 'error' : undefined,
              help: countErr || undefined,
            },
            {
              default: () =>
                h(ui.NumberStepper, {
                  min: 0,
                  precision: 0,
                  ariaLabel: 'Count',
                  modelValue: values.Count ?? 0,
                  disabled: disabled.value,
                  'onUpdate:modelValue': value => void stageDraft(group, 'Count', value ?? 0),
                }),
            }
          ),
        ])
      }

      return () => {
        const statusText = props.panel.locked.value ? 'Read-only' : feedback.value
        return h('div', { class: 'demo15-plan' }, [
          h(
            ui.SectionCard,
            { variant: 'plain', title: 'Demo15 Plan' },
            {
              actions: () =>
                h(
                  antd.Button,
                  {
                    type: 'primary',
                    loading: saving.value,
                    disabled: disabled.value,
                    onClick: submit,
                  },
                  { default: () => 'Save' }
                ),
              default: () => [
                h('div', { class: 'demo15-plan-groups' }, GROUPS.map(renderGroup)),
                statusText
                  ? h('p', { class: 'demo15-plan-status', role: 'status' }, statusText)
                  : null,
              ],
            }
          ),
        ])
      }
    },
  })
})()
