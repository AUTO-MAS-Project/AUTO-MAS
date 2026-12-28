import NoData from '@/shared/ui/NoData.vue'

declare module 'vue' {
  export interface GlobalComponents {
    NoData: typeof NoData
  }
}
