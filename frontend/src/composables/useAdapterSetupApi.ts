import { Service } from '@/api'
import { MaaPrivateApi } from '@/plugins/maaApi'
import { apiOutcome, observeFeature } from '@/utils/featureAnalytics'

/** 专项独有的导入、保存和实例入口；读接口继承原客户端，不增加观测。 */
export class AdapterSetupService extends Service {
  static importInfrastructureApiScriptsUserInfrastructurePost = (
    ...args: Parameters<typeof MaaPrivateApi.importInfrastructure>
  ) =>
    observeFeature(
      'adapter_setup_finished',
      { script_type: 'MAA', operation_kind: 'import', engine_kind: 'unknown' },
      () => MaaPrivateApi.importInfrastructure(...args),
      apiOutcome
    )
  static setInfrastPlanSelectApiScriptsUserInfrastructurePlanSelectPost = (
    ...args: Parameters<typeof MaaPrivateApi.selectInfrastructurePlan>
  ) =>
    observeFeature(
      'adapter_setup_finished',
      { script_type: 'MAA', operation_kind: 'save', engine_kind: 'unknown' },
      () => MaaPrivateApi.selectInfrastructurePlan(...args),
      apiOutcome
    )
  static parseMaaCultivateImportApiScriptsMaaCultivateImportPost = (
    ...args: Parameters<typeof MaaPrivateApi.parseCultivateImport>
  ) =>
    observeFeature(
      'adapter_setup_finished',
      { script_type: 'MAA', operation_kind: 'preview', engine_kind: 'unknown' },
      () => MaaPrivateApi.parseCultivateImport(...args),
      apiOutcome
    )
}
