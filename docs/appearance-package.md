# 外观包 V2

在 ZIP 根目录放置 `theme.json`，将资源放在 `assets/` 下。支持 V2 的客户端可照常导入 V1 包。旧客户端仅支持 V1，向它们分发时应分别导出浅色包与深色包。

## 最小双模式示例

下面的清单可直接单独打包，背景和图标均为可选项。

```json
{
  "formatVersion": 2,
  "id": "mountains",
  "name": "远山",
  "variants": {
    "light": {
      "name": "晨雾",
      "tokens": { "colorPrimary": "#62618f" }
    },
    "dark": {
      "name": "月色",
      "tokens": { "colorPrimary": "#7a80be" }
    }
  }
}
```

- 包级字段包括 `id`、`name` 和可选的 `description`、`preview`。更新时保持同一个包 ID。
- `variants` 至少包含 `light`、`dark` 中的一项。两项齐全时可跟随系统或手动指定模式。只有一项时固定使用该模式，保留用户偏好供切回其他外观时使用。
- 每个模式独立提供 `tokens.colorPrimary`，取值为六位十六进制颜色。可选的 `background`、`menuIcons`、`cursors` 和 `mascot` 沿用 V1 格式。未指定的样式不会从另一模式继承。
- 两个模式可以引用同一路径，例如 `assets/shared/home.png`。ZIP 内只放一份，校验会检查所有模式，缺失和未声明的资源都会导致导入失败。
- 上传分享站时，使用菜单图标的每个模式都要提供有效的 `menuIcons.default`。本地安装可以省略，未指定的菜单项使用应用原图标。

## 内置外观

[白面鸮清单](../frontend/public/appearances/ptilopsis/theme.json) 是完整示例。随客户端发布时，将目录放到 `frontend/public/appearances/<id>/`，在 [外观服务](../frontend/electron/services/appearanceService.ts) 的 `builtinIds` 注册目录名。目录名与清单 ID 一致。

客户端为内置外观添加 `builtin:` 前缀以区分本地安装。该前缀不写入 ZIP 清单。内置版本随软件更新，用户导入或移除同名副本不会改动它。
