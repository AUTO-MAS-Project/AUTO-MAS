# 插件服务类型契约

跨插件服务在运行时只是“服务名字符串 → 注册表里的方法”，宿主不会校验参数或返回类型。类型契约生成器把每个 provider 的 `provides_services` 转成类型检查器可读的 `api.pyi`，让消费方的 `self.services.require("...")` 得到精确签名。生成物只服务于静态检查，不改变运行时行为。

## 生成物

每个提供服务的插件包内生成：

- `api.pyi`：每个服务一个带 `__call__` 的 `Protocol`，再加一个聚合 `Protocol`，其 `require` 按服务名做 `Literal` 重载；
- `services.json`：服务名、方法、协议名、是否 `async`/`overload`、签名、源码行；
- `py.typed`：PEP 561 标记。

运行期永远不 import `api.pyi`；消费方只通过 `self.services.require(...)` 调用。生成器只读源码 AST，不导入候选插件，因此能在不可信源码的静态阶段使用。

## 生成与检查

```bash
# 开发期或构建期：为当前插件仓库生成
python scripts/plugin_contracts.py generate .

# CI：只检查生成物是否与实现同步，不写盘
python scripts/plugin_contracts.py check .

# 合规入口也提供这两个开关
python scripts/plugin_compliance_check.py path/to/plugin --emit-types
python scripts/plugin_compliance_check.py path/to/plugin --check-types
```

`check` 对漂移返回非零；`--check-types` 在合规报告里记为 `SERVICE_CONTRACTS` 警告。provider 发布物应包含生成的 `api.pyi`；未注解类型的 provider 的消费方仍可运行，但类型退化为 `Any`。

## provider 声明

声明仍然是宿主现有的字面量映射：

```python
class GreeterPlugin(BasePlugin):
    provides_services = {
        "demo.greeter.v1.hello": "hello",
    }

    def hello(self, name: str) -> str:
        return f"Hello, {name}!"
```

生成器要求方法在类或本包基类上可解析；找不到方法时回退为 `Any` 并在 `services.json` 的 `warnings` 里记录。`provides_services` 目前只支持类体字面量（含 `dict(...)`/`MappingProxyType(...)`），不支持跨模块常量。

## 消费方使用

```python
from __future__ import annotations

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from demo_greeter.api import DemoGreeterServices


class ClientPlugin(BasePlugin):
    requires = ("demo.greeter.v1.hello",)

    async def on_enable(self) -> None:
        services = cast("DemoGreeterServices", self.services)
        print(services.require("demo.greeter.v1.hello")("AUTO-MAS"))
```

- `cast("协议名", ...)` 的第一个参数是字符串，运行期不求值；协议只在 `TYPE_CHECKING` 下导入，因此 `on_enable` 执行时不会触发 `NameError`；
- `cast` 只影响类型检查，运行期返回同一个宿主注册表；
- 服务名拼写错误、参数类型错误、`async` 未 `await` 等由类型检查器报出；
- Pyright 对只有 `api.pyi`、没有运行期 `api.py` 的模块会提示 `reportMissingModuleSource`（warning，不影响类型解析）；可将该插件的导入加入 pyright 的忽略项，或使用 mypy（没有这条提示）。
- 多个 provider 各用各的聚合协议；服务名仍必须在 `requires`/`wants` 中声明；
- 不要为了方便直接 import provider 的实现模块，那会绕过调用门控。

## 未类型 provider

没有生成 `api.pyi` 的 provider 不阻塞运行。消费方仍写 `self.services.require("svc")`，得到 `Any`；`--check-types` 会提示缺失/漂移。等 provider 补上生成物后，消费方再加 `TYPE_CHECKING` 导入和注解即可。

## docstring

服务方法的 docstring 会保留进 `api.pyi` 的 `__call__` 和 `services.json` 的 `doc` 字段，IDE 悬浮与 AI 查询都能看到；重载服务取实现方法上的 docstring，而不是只取 `@overload` 签名。类与模块级 docstring 不进入契约，生成器只描述对外服务。

## 查询与 AI 使用

```bash
python scripts/plugin_contracts.py list --json
python scripts/plugin_contracts.py lookup demo.greeter.v1.hello --json
```

这两条命令扫描给定目录（默认当前目录）并输出服务、provider、包、协议名、签名和 `api.pyi` 路径，供人和编辑器/Agent 直接消费。

## 边界

- 生成物是**单向**类型断言，不校验 provider 运行时真的注册了该服务；`requires` 声明和运行期 `PluginError` 仍是最终保障。
- 服务名是全局键；`api.pyi` 里的 `Literal` 只约束名字，不约束“由哪个包提供”。
- 生成器依赖本包源码布局（`src/<package>` 或包目录）；外部仓库需把生成器作为构建步骤，不能依赖宿主安装环境里的临时文件。
