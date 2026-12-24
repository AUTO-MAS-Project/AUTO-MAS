<template>
  <a-input
    v-model:value="draft"
    class="draft-input"
    :style="{ width: `${width}px` }"
    :aria-label="label"
    @focus="entered = draft"
    @blur="commit"
    @press-enter="($event.target as HTMLInputElement).blur()"
  />
</template>

<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

/** 离开或按回车才算数的输入框；写错了还原。 */
const props = withDefaults(defineProps<{ value: string; label: string; width?: number }>(), {
  width: 52,
})
const emit = defineEmits<{ commit: [text: string] }>()

const draft = ref(props.value)
/** 光标进来时的值，在外面为 null */
const entered = ref<string | null>(null)
// 时间在走、页面在刷，正在打的字不能被冲掉
watch(
  () => props.value,
  value => {
    if (entered.value === null) draft.value = value
  }
)

async function commit() {
  // 和进来时比：这期间值自己变了、人没改过的，不能当成改动存回去
  const changed = draft.value !== entered.value
  entered.value = null
  if (changed) emit('commit', draft.value)
  await nextTick()
  if (entered.value === null) draft.value = props.value
}
</script>

<style scoped>
.draft-input {
  flex: none;
  padding-inline: 6px;
  text-align: center;
  background: var(--ant-color-fill-tertiary);
  font-variant-numeric: tabular-nums;
}

.draft-input:not(:hover, :focus) {
  border-color: transparent;
}
</style>
