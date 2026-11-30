# Code772 desktop

The Windows installer contains the Tauri desktop app. The app runs the Python
bridge from a local Code772 checkout, using its `.venv` first and Python on
`PATH` as a fallback. Agent CLIs use the same setup and credentials as the
terminal app.

## Windows setup

With Python 3.11 or later available, run the following from the Code772 checkout
in PowerShell, then open Code772 from the Start menu. If Code772 is already open,
quit and reopen it to pick up the environment variable.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
[Environment]::SetEnvironmentVariable("CODE772_ROOT", (Get-Location).Path, "User")
```

If the desktop app starts from inside the checkout, it can also locate
`macos/bridge.py` by walking up the directory tree. The bridge uses the
checkout as the initial workspace. Obsidian memory uses Code772's configured
or auto-detected vault.

## Development

From this directory, run `npm ci` and `npm run tauri dev`. Run
`npx tauri build --bundles nsis,msi` on Windows to build both installers.
The **Build Windows installers** GitHub Actions workflow publishes each
installer as a separate artifact.
