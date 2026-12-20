# AUTO-MAS AzurPilot adapter

This plugin lets AUTO-MAS manage an existing [AzurPilot](https://github.com/wess09/AzurPilot)
installation without copying its source or configuration.  It starts AP on demand,
controls an instance through AP's WebUI WebSocket gateway (`/api/v1/ws`), maps the
instance lifecycle to AUTO-MAS task state, and forwards structured AP log entries.

This directory is the reviewable source example referenced by
[`docs/plugin/azurpilot-adapter.md`](../../docs/plugin/azurpilot-adapter.md). Keep
the released adapter as an external wheel, not under AUTO-MAS's ignored
`plugins/*` workspace.

## Install

Build a wheel from this repository and install it into the AUTO-MAS plugin
environment (or use the AUTO-MAS plugin center's local wheel install):

```powershell
uv build --wheel
uv pip install dist/auto_mas_azurpilot_adapter-*.whl
```

The package exports the required `PLUGIN = AzurPilotAdapterPlugin` entrypoint and
declares `auto-mas-id:azurpilot_adapter`. AUTO-MAS discovers it as an external
`ScriptAdapterPlugin`; the host repository intentionally does not vendor this
package under its ignored `plugins/` workspace.

## Configuration

* `Runtime.RootPath`: the AP checkout/installation containing `gui.py`.
* `Runtime.Host` / `Runtime.Port`: WebUI endpoint (the AP default is `127.0.0.1:25548`).
* `Runtime.Key`: only needed when the WebUI is not a local, password-free connection.
* `Runtime.LaunchOnDemand`: launch AP with `uv run python gui.py` when health is down.
* Each account's `info.instance` selects the AP instance (`ap` by default).
* Each account's `info.task` overrides `Run.Task`.

The adapter uses `instances.list`, `overview.get`, `tasks.run` (or
`scheduler.start`), `scheduler.stop`, and `logs.get` on the WebSocket protocol. It
does not parse AP stdout/stderr. AP's
own JSON configuration remains the source of truth and is not duplicated here.

## Limitations

The adapter cannot verify game/device behavior without a running Azur Lane
environment.  The protocol and lifecycle can be tested with a local AP WebUI or
the adapter's fake-WebSocket tests.
