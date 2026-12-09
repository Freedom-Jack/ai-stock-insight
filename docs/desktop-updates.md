# Updating the Windows desktop

## Development checkout

The Windows launcher reuses a workspace by its resolved directory and opens its actual listening port. The personal desk and research trial have separate servers, databases and credentials in one desktop process. Their labels appear in the green tray icon’s menu. A second click on a launcher opens that workspace.

Each visible desk tab checks the running application against the saved source every 30 seconds. The desktop shares a cached content fingerprint across its workspaces. The check covers Python code, templates, scripts, the application icon and dependency metadata. A new research result does not trigger a software update.

**Restart to update** checks that the edited application imports, compiles and parses its templates before it closes the old host. The desktop lets active requests and worker operations finish, then reopens its desks with the same URLs and browser credentials. The tab that requested the restart reloads when ready. Tabs with edited forms or expanded details offer **Reload this page**. Other tabs stay on their current page until you reload. **Status → Check for app updates** checks immediately. The tray menu also offers a restart when the browser is closed.

For the first upgrade from the older tray implementation, run `.\Start-StockInsight.cmd --update`. This consolidates the running personal desk and research trial and keeps their ports and passwords. Reload tabs opened before this upgrade once to pick up the update controls. If the older desk could not open Status, reload its page before submitting an old form. Later restarts use the shared host.

## Windows releases

The release builder assembles an x64 MSIX with its own Python runtime and hash-locked application dependencies. Windows App Installer manages the installed release channel. Research databases, user credentials and downloaded model assets stay in the user’s data directory. Building a package and publishing a release are separate operations.

On the Windows build machine, use the project’s x64 Python, uv, the Windows SDK and the .NET Framework C# compiler. Bump the three-part project version in `pyproject.toml` and update the lockfile. Pass the exact publisher subject from the release signing certificate.

```powershell
.\.venv\Scripts\python.exe -m scripts.windows_release build --publisher $publisher --output $releaseDirectory
```

Sign the resulting MSIX with the release publisher’s trusted certificate and timestamp it using the publisher’s normal SignTool process. Generate the channel file from the signed package. The generator verifies the signature and reads the package identity directly from its manifest.

```powershell
.\.venv\Scripts\python.exe -m scripts.windows_release feed --package $signedPackage --base-url $releaseDirectoryUrl --output $releaseDirectory
```

Publish the versioned MSIX first, then publish `StockInsight.appinstaller` at its stable HTTPS address. Keep the same name, publisher and architecture across releases. Users install once by opening the downloaded `.appinstaller`. Windows checks for updates on launch at four-hour intervals and runs its background update check. The channel permits postponing installation and uses increasing package versions. A trusted publisher certificate and a hosted feed are required to distribute updates. [Microsoft’s App Installer update settings](https://learn.microsoft.com/en-us/windows/msix/app-installer/update-settings)
