export function pluginIconSrc(png?: string | null): string | undefined {
  return png ? `data:image/png;base64,${png}` : undefined
}

const marketIconPath =
  /^\/api\/v1\/files\/auto-mas\/plugin-icons\/[a-z0-9][a-z0-9-]{0,127}\/cover\?version_no=[1-9][0-9]{0,18}$/

export function marketPluginIconSrc(path?: string | null): string | undefined {
  const match = path?.match(marketIconPath)
  return match && match[0] === path ? `https://data.auto-mas.top${path}` : undefined
}
