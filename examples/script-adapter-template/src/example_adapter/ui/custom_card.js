const controls = document.querySelector('fieldset')
const select = document.getElementById('preset')
const status = document.getElementById('status')

function showError(error) {
  status.textContent = error.message
}

async function mount() {
  const panel = globalThis.connectPanel()
  const response = await panel.request('GET', '/options/presets')
  if (!response.ok || response.data.code !== 200) {
    throw new Error(response.data.message ?? `HTTP ${response.status}`)
  }

  const labels = [...document.querySelectorAll('[data-i18n]')]
  for (const { value, label } of response.data.data) {
    const option = new Option(label, value)
    option.dataset.i18n = `CustomCard.Preset.options.${value}`
    select.add(option)
    labels.push(option)
  }
  const keys = labels.map(label => label.dataset.i18n)

  let translationKey
  async function applyState({ locked, busy, locale, i18nRevision }) {
    controls.disabled = locked || busy
    const key = `${locale}:${i18nRevision}`
    if (translationKey === key) return
    translationKey = key
    const translation = await panel.translate(keys)
    if (translationKey !== key) return
    document.documentElement.lang = translation.locale
    for (const label of labels) label.textContent = translation.messages[label.dataset.i18n]
  }

  function applyConfig({ config }) {
    select.value = config.CustomCard.Preset
    status.textContent = ''
  }

  const context = await panel.getContext()
  applyConfig(context)
  panel.onConfigReloaded(applyConfig)
  panel.onStateChange(state => void applyState(state).catch(showError))
  select.addEventListener('change', () => {
    status.textContent = ''
    const changes = [{ group: 'CustomCard', field: 'Preset', value: select.value }]
    panel.saveConfig(changes, 'draft')
      .then(result => { if (!result.ok) showError(result) })
      .catch(showError)
  })
  await applyState(context)
}

mount().catch(showError)
