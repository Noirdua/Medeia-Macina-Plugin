# Medeia-Macina-Plugin

Plugin catalog for Medeia Macina. The app installs from this git repo with `.plugin`.

Medeia Macina is split into an API server ([medeia-macina-api](https://github.com/Noirdua/medeia-macina-api)), a CLI, and a GUI. Plugins are installed into the API's `plugins/` directory (or a directory on `MEDEIA_PLUGIN_PATH`); one plugin folder then works in the HTTP API, CLI, and GUI through the API's `/catalog`.

## Install in the app

```
.plugin -available
.plugin -add alldebrid
.plugin -update
@1 | .plugin -install
```

Source URL is `plugin_source` in `.config` (default this repository). Override with `MM_PLUGIN_SOURCE`.

## Layout

Each plugin is a folder with `__init__.py`:

```
alldebrid/
  __init__.py          # Plugin subclass
  commands.py          # extra commands (optional)
  api/                 # plugin-owned HTTP
hello/
  __init__.py
```

Required on the Plugin class:

- `PLUGIN_NAME` (folder name)
- `PLUGIN_VERSION`, `PLUGIN_AUTHOR`, `PLUGIN_DESCRIPTION`
- `SUPPORTED_CMDLETS`
- `validate()`, `config_schema()` for credentials
- `CONFIG_HELP` for `.config` instructions

Extra commands must be a `Cmdlet` in `commands.py` with `summary`, `usage`, `examples`, and `detail` so `.help <command>` works. Example: `unlock-link` on AllDebrid.

Authoring details: the [Medeia Macina Plugin Guide & Tutorial](https://github.com/Noirdua/medeia-macina-api/blob/main/docs/plugin_guide.md). Validate with `python -m PluginCore.validate`.
