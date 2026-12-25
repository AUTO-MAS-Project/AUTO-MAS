<script setup lang="ts">
import { triggerBusy } from '@/platform/services/backgroundTasks'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ComponentHint } from '@/api'
import type { PluginUiEditor, WheelMount } from '@/plugin-host/runtime/usePluginUiRuntime'
import PluginUiMount from '@/plugin-host/runtime/PluginUiMount.vue'
import type { GameRow } from '@/platform/games/games'
import { useGameActionText } from '../useGameActionText'

const props = defineProps<{
  game: GameRow
  title: string
  buttons: ComponentHint[]
  mount?: WheelMount
  editor: PluginUiEditor
  refresh: () => Promise<boolean>
}>()
const emit = defineEmits<{ run: [hint: ComponentHint] }>()
const { t } = useI18n()
const text = useGameActionText('game', () => props.game)
const retry = ref(0)
</script>

<template>
  <section class="game-actions app-page-section" :aria-label="title">
    <h3>{{ title }}</h3>
    <a-space v-if="buttons.length" wrap>
      <a-button
        v-for="hint in buttons"
        :key="hint.field"
        :loading="triggerBusy(hint)"
        :disabled="!hint.editable"
        @click="emit('run', hint)"
      >
        {{ text(hint.field!, undefined) || hint.description || hint.field }}
      </a-button>
    </a-space>
    <PluginUiMount
      v-if="mount"
      :key="retry"
      :mount="mount"
      :target="{ kind: 'game', configUid: game.uid, scriptId: null, userId: null, planId: null }"
      :editor="editor"
      :refresh="refresh"
    >
      <template #fallback>
        <a-space>
          {{ t('core.plugins.pageLoadFailed') }}
          <a-button size="small" @click="retry++">{{ t('core.common.retry') }}</a-button>
        </a-space>
      </template>
    </PluginUiMount>
  </section>
</template>

<style scoped>
.game-actions {
  display: grid;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
  padding: 14px 16px;
}
.game-actions h3 {
  font-size: 14px;
  font-weight: 600;
  margin: 0;
}
</style>
