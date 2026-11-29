<script setup lang="ts">
import { OptionCapsule } from '@/components/ui'
import { useI18n } from 'vue-i18n'
import { SUPPORTED_LOCALES, type AppLocale } from '@/i18n'
import { useLocale } from '@/composables/useLocale'

const { t } = useI18n()
const { locale, setLocale, switching } = useLocale()
</script>

<template>
  <OptionCapsule
    :value="locale"
    :aria-busy="switching"
    :aria-label="t('bootstrap.i18n.language')"
    @change="setLocale($event as AppLocale)"
    :options="
      SUPPORTED_LOCALES.map(item => ({ value: item, label: t(`bootstrap.locale.${item}`) }))
    "
    size="small"
  />
</template>
