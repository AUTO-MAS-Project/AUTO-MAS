<template>
  <AppModal
    :open="open"
    size="sm"
    :title="actionText('create_instance', 'core.games.createInstance')"
    :ok-disabled="!canCreate || optionsInvalid"
    :submitting="saving || triggerBusy(action)"
    :dirty="dirty"
    :session-key="game.uid"
    :dirty-title="t('core.games.discard')"
    dirty-description=""
    :mask-closable="false"
    @ok="create"
    @cancel="emit('close')"
  >
    <DeclarativeForm
      v-bind="form"
      @update:value="changeField"
      @update:options-invalid="optionsInvalid = $event"
    />
    <a-alert v-if="error" type="error" :message="error" show-icon />
  </AppModal>
</template>

<script setup lang="ts">
import { triggerBusy } from '@/shared/services/backgroundTasks'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { AppModal } from '@/components/ui'
import DeclarativeForm from '@/components/declarative/DeclarativeForm.vue'
import { gameActionHint, type GameRow } from '@/types/games'
import { useGamesApi } from '@/shared/composables/useGamesApi'
import { useGameTriggers } from '@/shared/composables/useGameTriggers'
import { useGameActionText } from '../useGameActionText'
import { useGameConfigForm } from '../useGameConfigForm'

const props = defineProps<{ open: boolean; game: GameRow }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const actionText = useGameActionText('game', () => props.game)
const api = useGamesApi()
const operations = useGameTriggers()
const action = computed(() => gameActionHint(props.game, props.game.uid, 'create_instance'))
const canCreate = computed(() => action.value?.editable === true)
const saving = ref(false)
const error = ref('')
const { form, dirty, optionsInvalid, changeField, resetDraft, collectFields } = useGameConfigForm(
  'game',
  'creation',
  () => ({
    uid: props.game.uid,
    pluginName: props.game.type.pluginName,
    hints: props.game.document.ui?.hints?.creation?.map(hint =>
      hint.field === 'name' ? { span: 24, ...hint } : hint
    ),
    data: { ...props.game.document.creation, name: '' },
    disabled: !canCreate.value || saving.value,
  })
)

watch([() => props.open, () => props.game.uid], () => {
  resetDraft()
  error.value = ''
})

async function create() {
  if (saving.value || !canCreate.value || optionsInvalid.value) return
  const game = props.game
  const creation = collectFields(true)
  saving.value = true
  error.value = ''
  try {
    if (Object.keys(creation).length) await api.update(game, { creation })
    await operations.run(game, game.uid, 'create_instance')
    emit('close')
  } catch (e) {
    error.value = String(e)
  } finally {
    saving.value = false
  }
}
</script>
