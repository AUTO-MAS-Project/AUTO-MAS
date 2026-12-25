<script setup lang="ts">
import { toRef } from 'vue'
import { useEventListener } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { ClockCircleOutlined, AppstoreOutlined } from '@ant-design/icons-vue'
import type { StartupPlan } from '../../../../electron/services/runtime/pluginConflictReport'
import PluginConflictPanel from '@/platform/plugins/PluginConflictPanel.vue'
import { useStartupConfirmation } from '../useStartupConfirmation'

const props = defineProps<{ plan: StartupPlan; respond: (accepted: boolean) => Promise<void> }>()
const { t } = useI18n()
const { failed, remaining, paused, pending, automatic, reset, answer } = useStartupConfirmation(
  toRef(props, 'plan'),
  props.respond
)
useEventListener(window, ['pointerdown', 'keydown', 'wheel', 'scroll', 'touchstart'], reset, {
  capture: true,
  passive: true,
})
</script>

<template>
  <section class="startup-plan" aria-labelledby="plan-title">
    <header>
      <span class="icon"><AppstoreOutlined /></span>
      <div>
        <h2 id="plan-title">{{ t('bootstrap.environment.title') }}</h2>
        <p>{{ t('bootstrap.environment.hint') }}</p>
      </div>
      <strong v-if="plan.appVersion" class="version">
        <template v-if="plan.originAppVersion && plan.originAppVersion !== plan.appVersion"
          >{{ plan.originAppVersion }} → </template
        >{{ plan.appVersion }}
      </strong>
    </header>
    <div class="plan-list" tabindex="0">
      <PluginConflictPanel temporary :uninstall-choices="plan.choices" :changes="plan.changes" />
    </div>
    <a-alert v-if="failed" type="error" :message="t('bootstrap.environment.failed')" />
    <footer>
      <div v-if="automatic && !pending" class="timer">
        <ClockCircleOutlined />
        <span>{{
          paused
            ? t('bootstrap.environment.paused')
            : t('bootstrap.environment.countdown', { seconds: remaining })
        }}</span>
        <a-button type="link" size="small" @click="paused = !paused">
          {{ t(paused ? 'bootstrap.environment.resume' : 'bootstrap.environment.pause') }}
        </a-button>
      </div>
      <a-space class="actions">
        <a-button :disabled="pending" @click="answer(false)">{{
          t('bootstrap.comp.cancel')
        }}</a-button>
        <a-button type="primary" :disabled="pending" @click="answer(true)">{{
          t('bootstrap.environment.continue')
        }}</a-button>
      </a-space>
    </footer>
  </section>
</template>

<style scoped>
.startup-plan {
  z-index: 1;
  width: min(90%, 720px);
  max-height: calc(100vh - 148px);
  display: flex;
  flex-direction: column;
  background: var(--ant-color-bg-container);
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  box-shadow: var(--ant-box-shadow-secondary);
  overflow: hidden;
}
header,
footer,
.timer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
header {
  padding: 22px 24px 18px;
}
header div {
  flex: 1;
  min-width: 180px;
}
.icon {
  display: grid;
  place-items: center;
  background: var(--ant-color-primary-bg);
  color: var(--ant-color-primary-text);
  width: 42px;
  height: 42px;
  border-radius: 12px;
  font-size: 21px;
}
h2 {
  margin: 0;
  font-weight: 600;
  font-size: 19px;
  color: var(--ant-color-text);
}
p {
  margin: 4px 0 0;
}
p,
.version,
.timer {
  font-size: 13px;
  color: var(--ant-color-text-secondary);
}
.version {
  font-weight: 500;
  overflow-wrap: anywhere;
}
.plan-list {
  overflow: auto;
  min-height: 0;
  padding: 0 24px 18px;
  overscroll-behavior: contain;
}
footer {
  border-top: 1px solid var(--ant-color-border-secondary);
  padding: 16px 24px;
}
.timer {
  gap: 7px;
  font-variant-numeric: tabular-nums;
}
.actions {
  margin-inline-start: auto;
}
@media (max-height: 540px) {
  .startup-plan {
    max-height: calc(100vh - 108px);
    margin-top: 28px;
  }
  header,
  footer {
    padding: 10px 16px;
  }
  header p,
  .icon {
    display: none;
  }
}
</style>
