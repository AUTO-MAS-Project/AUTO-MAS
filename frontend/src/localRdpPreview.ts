import { createApp } from 'vue'
import { Alert, Badge, Button, Flex, Modal, Select, Space, Typography } from 'ant-design-vue'
import { createI18n } from 'vue-i18n'
import 'ant-design-vue/dist/reset.css'
import './shared/styles/scrollbar.css'
import './shared/styles/appOverlays.css'
import LocalRdpPreviewAdapter from './modules/desktop-session/LocalRdpPreviewAdapter.vue'

// 独立窗口只消费受限的 RDP 预览协议，不运行主界面的初始化和后台业务。
const app = createApp(LocalRdpPreviewAdapter)
app.use(Alert).use(Badge).use(Flex).use(Typography).use(Button).use(Space).use(Modal).use(Select)
app.use(createI18n({ legacy: false }))
app.mount('#app')
