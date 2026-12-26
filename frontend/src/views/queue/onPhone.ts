/** 是不是手机。时间轴在手机上只露得出半小时，固定用旧版；平板照常，鸿蒙的平板、电脑也写着 Mobile。 */
export const onPhone = () =>
  /Mobile/.test(navigator.userAgent) && !/iPad|\((Tablet|PC);/.test(navigator.userAgent)
