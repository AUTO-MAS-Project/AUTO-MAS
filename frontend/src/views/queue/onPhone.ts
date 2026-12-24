/** 是不是手机。时间轴在手机上只露得出半小时，固定用旧版；平板照常。 */
export const onPhone = () => /Mobile/.test(navigator.userAgent) && !/iPad/.test(navigator.userAgent)
