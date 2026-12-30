<script setup lang="ts">
/**
 * 市场卡片骨架：尺寸与 MarketCard 完全一致（头像 40、标题行 24、副标题行 20、
 * 两行简介 44、底栏标签 26 + 按钮 36），数据到达时交叉淡出不会导致布局跳动。
 */
</script>

<template>
  <article class="market-card market-card-skeleton" aria-hidden="true">
    <div class="market-card-body">
      <div class="market-card-head">
        <span class="skeleton-block skeleton-avatar"></span>
        <div class="market-card-title">
          <div class="market-card-name-row">
            <span class="skeleton-block skeleton-title"></span>
            <span class="skeleton-block skeleton-badge"></span>
          </div>
          <div class="market-card-sub">
            <span class="skeleton-block skeleton-subtitle"></span>
          </div>
        </div>
      </div>

      <div class="market-card-description">
        <div class="skeleton-line">
          <span class="skeleton-block skeleton-desc skeleton-desc--wide"></span>
        </div>
        <div class="skeleton-line">
          <span class="skeleton-block skeleton-desc skeleton-desc--short"></span>
        </div>
      </div>
    </div>

    <div class="market-card-footer">
      <div class="market-card-footer-tags">
        <span class="skeleton-block skeleton-tag"></span>
        <span class="skeleton-block skeleton-tag skeleton-tag--short"></span>
      </div>
      <div class="market-card-actions">
        <span class="skeleton-block skeleton-button"></span>
      </div>
    </div>
  </article>
</template>

<style scoped>
.market-card {
  display: flex;
  min-width: 0;
  box-sizing: border-box;
  flex-direction: column;
  gap: var(--space-4);
  padding: var(--space-5);
  border: 1px solid var(--ant-color-border-secondary);
  border-radius: 16px;
  background: var(--ant-color-bg-container);
  box-shadow: var(--elevation-1);
  pointer-events: none;
}

.market-card-body {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: var(--space-2);
}

.market-card-head {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.market-card-title {
  min-width: 0;
  flex: 1;
}

.market-card-name-row {
  display: flex;
  min-width: 0;
  height: 24px;
  align-items: center;
  gap: var(--space-2);
}

.market-card-sub {
  display: flex;
  min-height: 20px;
  align-items: center;
}

.market-card-description {
  display: flex;
  min-height: 44px;
  flex-direction: column;
}

.market-card-footer {
  display: flex;
  min-height: 40px;
  margin-top: auto;
  padding-top: var(--space-4);
  border-top: 1px solid var(--ant-color-border-secondary);
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
}

.market-card-footer-tags {
  display: flex;
  min-width: 0;
  flex: 1;
  align-items: center;
  gap: var(--space-2);
  overflow: hidden;
}

.market-card-actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
}

.skeleton-block {
  display: block;
  --skeleton-base: color-mix(in srgb, var(--ant-color-text-tertiary) 12%, transparent);
  --skeleton-highlight: color-mix(in srgb, var(--ant-color-text-tertiary) 22%, transparent);
  background: linear-gradient(
    90deg,
    var(--skeleton-base) 25%,
    var(--skeleton-highlight) 42%,
    var(--skeleton-base) 58%
  );
  background-size: 200% 100%;
  animation: market-skeleton-shimmer 1.5s linear infinite;
}

.skeleton-avatar {
  width: 40px;
  height: 40px;
  flex: none;
  border-radius: 8px;
}

.skeleton-title {
  width: 56%;
  max-width: 184px;
  height: 16px;
  border-radius: 4px;
}

.skeleton-badge {
  width: 44px;
  height: 20px;
  flex: none;
  border-radius: 6px;
}

.skeleton-subtitle {
  width: 42%;
  max-width: 148px;
  height: 12px;
  border-radius: 4px;
}

.skeleton-line {
  display: flex;
  height: 22px;
  align-items: center;
}

.skeleton-desc {
  height: 14px;
  border-radius: 4px;
}

.skeleton-desc--wide {
  width: 92%;
}

.skeleton-desc--short {
  width: 68%;
}

.skeleton-tag {
  width: 56px;
  height: 26px;
  flex: none;
  border-radius: 8px;
}

.skeleton-tag--short {
  width: 56px;
}

.skeleton-button {
  width: 70px;
  height: 36px;
  border-radius: 999px;
}

@keyframes market-skeleton-shimmer {
  from {
    background-position: 100% 0;
  }

  to {
    background-position: -100% 0;
  }
}
</style>
