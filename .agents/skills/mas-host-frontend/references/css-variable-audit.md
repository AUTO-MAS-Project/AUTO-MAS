# CSS 变量与暗色模式审计

主题新增或改用变量时，在宿主源码中逐项确认 `var(--name)` 的同名定义。限定作用域的声明只供对应 DOM 子树使用，跨组件共享定义放在 `:root` 或由 `useTheme.ts` 注入。确认明暗主题和自定义背景，fallback 不应掩盖拼错的变量名。外置插件原生挂载在宿主 DOM 树内，直接复用宿主 `--ant-*` 主题变量。

从仓库根目录执行以下 PowerShell 检查。已排除 `frontend/src/platform/appearance/useTheme.ts`，无其他匹配时退出 0。

```powershell
rg -n 'prefers-color-scheme' frontend/src -g '*.{vue,ts,tsx,css,scss,less}' -g '!**/composables/useTheme.ts'
if ($LASTEXITCODE -eq 1) { exit 0 }
if ($LASTEXITCODE -eq 0) { exit 1 }
exit $LASTEXITCODE
```
