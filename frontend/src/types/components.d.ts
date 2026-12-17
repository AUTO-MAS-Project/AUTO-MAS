import NoData from '@/components/ui/NoData.vue'

declare module 'vue' {
  export interface GlobalComponents {
    NoData: typeof NoData
  }
}
