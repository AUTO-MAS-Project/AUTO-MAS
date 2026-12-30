<script setup lang="ts">
import { ApiOutlined, AppstoreOutlined, PlusOutlined } from '@ant-design/icons-vue'

/**
 * 插件中心空状态：左侧「插件模块 + 空槽位」立体图块，右侧标题、提示与操作。
 * 纯 CSS 绘制、无背景图，跟随主题色与深浅模式自动适配。
 */
defineProps<{
  title: string
  description?: string
}>()
</script>

<template>
  <section class="plugin-empty-stage">
    <div class="plugin-empty-panel">
      <div class="plugin-empty-visual" aria-hidden="true">
        <span class="empty-glow"></span>
        <span class="empty-ring"></span>
        <span class="empty-tile empty-tile--back"><AppstoreOutlined /></span>
        <span class="empty-tile empty-tile--main"><ApiOutlined /></span>
        <span class="empty-tile empty-tile--dashed"><PlusOutlined /></span>
        <span class="empty-spark empty-spark--one"></span>
        <span class="empty-spark empty-spark--two"></span>
      </div>
      <div class="plugin-empty-copy">
        <h3 class="plugin-empty-title">{{ title }}</h3>
        <p v-if="description" class="plugin-empty-desc">{{ description }}</p>
        <div v-if="$slots.default" class="plugin-empty-action">
          <slot />
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.plugin-empty-stage {
  position: relative;
  display: flex;
  min-height: 224px;
  padding: var(--space-8) var(--space-10);
  align-items: center;
  justify-content: center;
  overflow: hidden;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  background:
    radial-gradient(
      58% 130% at 6% 8%,
      color-mix(in srgb, var(--ant-color-primary) 9%, transparent) 0%,
      transparent 62%
    ),
    radial-gradient(
      52% 130% at 94% 92%,
      color-mix(in srgb, #7c6cff 9%, transparent) 0%,
      transparent 62%
    ),
    var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
}

.plugin-empty-panel {
  display: flex;
  max-width: 680px;
  align-items: center;
  gap: var(--space-8);
}

.plugin-empty-visual {
  position: relative;
  width: 176px;
  height: 136px;
  flex: none;
}

.empty-glow {
  position: absolute;
  top: 6px;
  left: 28px;
  width: 120px;
  height: 120px;
  border-radius: 50%;
  background: radial-gradient(
    circle at 35% 30%,
    color-mix(in srgb, var(--ant-color-primary) 24%, transparent) 0%,
    color-mix(in srgb, #7c6cff 14%, transparent) 58%,
    transparent 76%
  );
}

.empty-ring {
  position: absolute;
  top: 0;
  left: 30px;
  width: 124px;
  height: 124px;
  box-sizing: border-box;
  border: 1px dashed color-mix(in srgb, var(--ant-color-primary-border) 78%, transparent);
  border-radius: 50%;
}

.empty-tile {
  position: absolute;
  display: inline-flex;
  box-sizing: border-box;
  align-items: center;
  justify-content: center;
}

.empty-tile--main {
  top: 18px;
  left: 48px;
  width: 88px;
  height: 88px;
  border-radius: 24px;
  background: linear-gradient(145deg, #5aa6ff 0%, #1677ff 58%, #0d5fd8 100%);
  box-shadow:
    0 14px 28px -12px color-mix(in srgb, #1677ff 55%, transparent),
    inset 0 1px 0 rgb(255 255 255 / 35%);
  color: #fff;
  font-size: 38px;
}

.empty-tile--back {
  top: 40px;
  left: 8px;
  width: 54px;
  height: 54px;
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
  color: var(--ant-color-primary);
  font-size: 22px;
  transform: rotate(-8deg);
}

.empty-tile--dashed {
  top: 74px;
  left: 120px;
  width: 54px;
  height: 54px;
  border: 1.5px dashed var(--ant-color-primary-border);
  border-radius: 16px;
  background: color-mix(in srgb, var(--ant-color-primary) 7%, var(--ant-color-bg-container));
  color: var(--ant-color-primary);
  font-size: 20px;
  transform: rotate(6deg);
}

.empty-spark {
  position: absolute;
  border-radius: 50%;
}

.empty-spark--one {
  top: 14px;
  left: 144px;
  width: 10px;
  height: 10px;
  background: #8f7dff;
  box-shadow: 0 0 0 4px color-mix(in srgb, #8f7dff 14%, transparent);
}

.empty-spark--two {
  top: 16px;
  left: 24px;
  width: 6px;
  height: 6px;
  background: var(--ant-color-primary);
  opacity: 0.55;
}

.plugin-empty-copy {
  min-width: 0;
  max-width: 360px;
  text-align: left;
}

.plugin-empty-title {
  margin: 0;
  color: var(--ant-color-text);
  font-size: 18px;
  font-weight: 600;
  line-height: 26px;
}

.plugin-empty-desc {
  margin: var(--space-2) 0 0;
  color: var(--ant-color-text-secondary);
  font-size: 14px;
  line-height: 22px;
}

.plugin-empty-action {
  margin-top: var(--space-5);
}

:global(html.dark) .plugin-empty-stage {
  background:
    radial-gradient(
      58% 130% at 6% 8%,
      color-mix(in srgb, var(--ant-color-primary) 16%, transparent) 0%,
      transparent 62%
    ),
    radial-gradient(
      52% 130% at 94% 92%,
      color-mix(in srgb, #7c6cff 15%, transparent) 0%,
      transparent 62%
    ),
    #121827;
}

:global(html.dark) .empty-tile--main {
  background: linear-gradient(145deg, #3f8cff 0%, #1668e6 58%, #0f4bb0 100%);
  box-shadow:
    0 14px 28px -12px rgb(0 0 0 / 55%),
    inset 0 1px 0 rgb(255 255 255 / 22%);
}

@media (max-width: 720px) {
  .plugin-empty-stage {
    padding: var(--space-6);
  }

  .plugin-empty-panel {
    flex-direction: column;
    gap: var(--space-4);
    text-align: center;
  }

  .plugin-empty-copy {
    text-align: center;
  }
}
</style>
