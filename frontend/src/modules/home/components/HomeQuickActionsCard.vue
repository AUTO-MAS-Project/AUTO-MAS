<template>
  <a-card
    class="shortcut-card app-page-surface"
    :title="t('core.home.quick.title')"
    :body-style="{ padding: 0 }"
  >
    <section class="quick-actions" :aria-label="t('core.home.quick.aria')">
      <button
        v-for="action in quickActions"
        :key="action.path"
        type="button"
        class="quick-action"
        @click="navigateTo(action.path)"
      >
        <span class="quick-action-icon">
          <component :is="action.icon" />
        </span>
        <span class="quick-action-text">
          <span class="quick-action-title">{{ action.title }}</span>
          <span class="quick-action-desc">{{ action.description }}</span>
        </span>
      </button>
    </section>
  </a-card>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  CalendarOutlined,
  ControlOutlined,
  DatabaseOutlined,
  FileTextOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons-vue'
import { useNavigateTo } from '@/core/navigation/navigateTo'

const navigateTo = useNavigateTo()

const { t } = useI18n()

const quickActions = computed(() => [
  {
    title: t('core.home.quick.scripts'),
    description: t('core.home.quick.scriptsDesc'),
    path: '/scripts',
    icon: FileTextOutlined,
  },
  {
    title: t('core.home.quick.plans'),
    description: t('core.home.quick.plansDesc'),
    path: '/plans',
    icon: CalendarOutlined,
  },
  {
    title: t('core.home.quick.emulators'),
    description: t('core.home.quick.emulatorsDesc'),
    path: '/games',
    icon: DatabaseOutlined,
  },
  {
    title: t('core.home.quick.queue'),
    description: t('core.home.quick.queueDesc'),
    path: '/queue',
    icon: UnorderedListOutlined,
  },
  {
    title: t('core.home.quick.scheduler'),
    description: t('core.home.quick.schedulerDesc'),
    path: '/scheduler',
    icon: ControlOutlined,
  },
])
</script>

<style scoped>
.quick-actions {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 0;
}

.quick-action {
  min-height: 108px;
  padding: 18px;
  display: flex;
  align-items: center;
  gap: 14px;
  text-align: left;
  color: var(--ant-color-text);
  background: transparent;
  border: none;
  border-right: 1px solid var(--ant-color-border-secondary);
  cursor: pointer;
  transition:
    color 0.16s ease,
    transform 0.16s ease;
}

.quick-action:last-child {
  border-right: none;
}

.quick-action:hover {
  color: var(--app-primary-text, var(--ant-color-primary));
  background: var(--app-bg-hover);
  transform: translateY(-1px);
}

.quick-action:focus-visible {
  outline: 2px solid var(--ant-color-primary);
  outline-offset: -2px;
}

.quick-action-icon {
  width: 42px;
  height: 42px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 42px;
  color: var(--app-primary-text, var(--ant-color-primary));
  background: var(--app-primary-soft);
  border: 1px solid var(--app-primary-border);
  border-radius: 10px;
  font-size: 20px;
  transition:
    background-color var(--app-dur-fast) var(--app-ease),
    transform var(--app-dur-fast) var(--app-ease);
}

.quick-action:hover .quick-action-icon {
  background: var(--app-primary-soft-hover);
  transform: scale(1.04);
}

.quick-action-text {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.quick-action-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--ant-color-text);
}

.quick-action-desc {
  font-size: 13px;
  color: var(--ant-color-text-tertiary);
  white-space: normal;
}

@media (max-width: 1240px) {
  .quick-actions {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  .quick-action:nth-child(3n) {
    border-right: none;
  }

  .quick-action:nth-child(n + 4) {
    border-top: 1px solid var(--ant-color-border-secondary);
  }
}

@media (max-width: 800px) {
  .quick-actions {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .quick-action:nth-child(2n) {
    border-right: none;
  }

  .quick-action:nth-child(3n) {
    border-right: 1px solid var(--ant-color-border-secondary);
  }

  .quick-action:nth-child(n + 3) {
    border-top: 1px solid var(--ant-color-border-secondary);
  }
}

@media (max-width: 560px) {
  .quick-actions {
    grid-template-columns: 1fr;
  }

  .quick-action {
    min-height: 82px;
    border-right: none;
    border-top: 1px solid var(--ant-color-border-secondary);
  }

  .quick-action:nth-child(3n) {
    border-right: none;
  }

  .quick-action:first-child {
    border-top: none;
  }
}
</style>
