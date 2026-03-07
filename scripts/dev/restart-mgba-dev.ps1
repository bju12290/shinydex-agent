# Requires -Version 5.1
<#
.SYNOPSIS
Force-restart mGBA and mGBA-http for local development.

.DESCRIPTION
This utility:
  1. Force-kills any existing managed mGBA / mGBA-http processes.
  2. Relaunches mGBA-http.
  3. Launches mGBA with a configured ROM and savestate.
  4. Opens the mGBA scripting UI.
  5. Auto-loads a generated Lua bootstrap file that `dofile(...)`s the configured scripts.
  6. Optionally waits for the HTTP bridge and Lua worker socket to become reachable.

When run from a sparse git worktree, emulator assets are resolved from the shared main
checkout while Lua scripts are loaded from the current worktree so automation uses the
code you are actively editing.
#>

param(
    [string]$RomPath,
    [string]$StatePath,
    [string[]]$LuaScriptPath,
    [string]$BaseUrl,
    [string]$LuaWorkerHost,
    [int]$LuaWorkerPort,
    [int]$ReadyTimeoutSeconds,
    [switch]$NoVerifyReady
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Get-WorktreeRoot {
    return (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent)
}

function Get-SharedRepoRoot {
    param(
        [Parameter(Mandatory = $true)]
        [string]$WorktreeRoot
    )

    if (Test-Path -LiteralPath (Join-Path $WorktreeRoot "tools")) {
        return $WorktreeRoot
    }

    $gitMarker = Join-Path $WorktreeRoot ".git"
    if (-not (Test-Path -LiteralPath $gitMarker)) {
        return $WorktreeRoot
    }

    $gitInfo = Get-Content -LiteralPath $gitMarker -Raw
    if ($gitInfo -notmatch "gitdir:\s*(.+)") {
        return $WorktreeRoot
    }

    $gitDir = $Matches[1].Trim()
    if (-not [System.IO.Path]::IsPathRooted($gitDir)) {
        $gitDir = Join-Path $WorktreeRoot $gitDir
    }

    $gitDir = [System.IO.Path]::GetFullPath($gitDir)
    $worktreesDir = Split-Path $gitDir -Parent
    $commonGitDir = Split-Path $worktreesDir -Parent
    $candidateRoot = Split-Path $commonGitDir -Parent

    if ($candidateRoot -and (Test-Path -LiteralPath (Join-Path $candidateRoot "tools"))) {
        return $candidateRoot
    }

    return $WorktreeRoot
}

$WorktreeRoot = Get-WorktreeRoot
$SharedRepoRoot = Get-SharedRepoRoot -WorktreeRoot $WorktreeRoot

# Dev config.
$Config = @{
    MgbaExe                         = Join-Path $SharedRepoRoot "tools\mgba\mGBA.exe"
    MgbaHttpExe                     = Join-Path $SharedRepoRoot "tools\mgba-http\mGBA-http-0.8.1-win-x64-self-contained.exe"
    RomPath                         = Join-Path $SharedRepoRoot "roms\Pokemon - FireRed Version.gba"
    StatePath                       = Join-Path $SharedRepoRoot "states\gen3\firered\starter_before_pick_#3.ss1"
    LuaScriptPaths                  = @(
        (Join-Path $WorktreeRoot "scripts\mgba\soft_reset_starter_worker.lua"),
        (Join-Path $WorktreeRoot "scripts\mgba\mGBASocketServer.lua")
    )
    BootstrapPath                   = Join-Path $WorktreeRoot "scripts\dev\_mgba_bootstrap.lua"
    BaseUrl                         = "http://127.0.0.1:5000"
    LuaWorkerHost                   = "127.0.0.1"
    LuaWorkerPort                   = 8765
    ProcessExitTimeoutSeconds       = 10
    ProcessStartTimeoutSeconds      = 15
    MainWindowTimeoutSeconds        = 15
    PostLaunchSettleMilliseconds    = 5000
    ScriptingWindowTimeoutSeconds   = 10
    OpenDialogTimeoutSeconds        = 10
    ReadyTimeoutSeconds             = 20
    ToolsMenuItemName               = "Tools"
    ScriptingMenuItemName           = "Scripting..."
    ScriptingWindowTitleRegex       = "Scripting"
    ScriptingPromptAutomationId     = "QGBA__ScriptingView.centralwidget.splitter.verticalLayoutWidget.prompt"
    ScriptingRunButtonName          = "Run"
    OpenDialogTitleRegex            = "Open|Select|Choose|Run Script|Load Script"
    LoadScriptControlNames          = @("Run script...", "Run Script...", "Load script...", "Load Script...", "Open...", "Browse...")
    DialogDelayMilliseconds         = 500
    FileDialogDelayMilliseconds     = 500
}

if ($PSBoundParameters.ContainsKey("RomPath")) {
    $Config.RomPath = $RomPath
}
if ($PSBoundParameters.ContainsKey("StatePath")) {
    $Config.StatePath = $StatePath
}
if ($PSBoundParameters.ContainsKey("LuaScriptPath")) {
    $Config.LuaScriptPaths = @($LuaScriptPath)
}
if ($PSBoundParameters.ContainsKey("BaseUrl")) {
    $Config.BaseUrl = $BaseUrl
}
if ($PSBoundParameters.ContainsKey("LuaWorkerHost")) {
    $Config.LuaWorkerHost = $LuaWorkerHost
}
if ($PSBoundParameters.ContainsKey("LuaWorkerPort")) {
    $Config.LuaWorkerPort = $LuaWorkerPort
}
if ($PSBoundParameters.ContainsKey("ReadyTimeoutSeconds")) {
    $Config.ReadyTimeoutSeconds = $ReadyTimeoutSeconds
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;

public static class ShinydexUser32
{
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern int GetWindowText(IntPtr hWnd, System.Text.StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern int GetWindowTextLength(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

    public sealed class WindowInfo
    {
        public IntPtr Handle { get; set; }
        public string Title { get; set; }
    }

    public static WindowInfo[] GetTopLevelWindowsForProcess(int processId)
    {
        var windows = new System.Collections.Generic.List<WindowInfo>();
        EnumWindows((hWnd, lParam) =>
        {
            uint currentPid;
            GetWindowThreadProcessId(hWnd, out currentPid);
            if (currentPid != processId || !IsWindowVisible(hWnd))
            {
                return true;
            }

            int length = GetWindowTextLength(hWnd);
            if (length <= 0)
            {
                return true;
            }

            var builder = new System.Text.StringBuilder(length + 1);
            GetWindowText(hWnd, builder, builder.Capacity);
            windows.Add(new WindowInfo
            {
                Handle = hWnd,
                Title = builder.ToString()
            });
            return true;
        }, IntPtr.Zero);

        return windows.ToArray();
    }
}
"@

function Resolve-RequiredPath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path,
        [Parameter(Mandatory = $true)]
        [string]$Label
    )

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "$Label was not found: $Path"
    }

    return (Resolve-Path -LiteralPath $Path).Path
}

function Get-ProcessWindows {
    param(
        [Parameter(Mandatory = $true)]
        [System.Diagnostics.Process]$Process
    )

    $Process.Refresh()
    if ($Process.HasExited) {
        return @()
    }

    return @([ShinydexUser32]::GetTopLevelWindowsForProcess($Process.Id))
}

function Get-ManagedProcesses {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$ExecutablePaths
    )

    $normalized = $ExecutablePaths | ForEach-Object { [System.IO.Path]::GetFullPath($_) }

    return @(Get-Process | Where-Object {
        try {
            $_.Path -and ($normalized -contains [System.IO.Path]::GetFullPath($_.Path))
        }
        catch {
            $false
        }
    })
}

function Stop-ManagedProcesses {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$ExecutablePaths,
        [Parameter(Mandatory = $true)]
        [int]$TimeoutSeconds
    )

    $managed = @(Get-ManagedProcesses -ExecutablePaths $ExecutablePaths)
    if ($managed.Count -eq 0) {
        Write-Host "No managed mGBA processes were running."
        return
    }

    foreach ($process in $managed) {
        Write-Host ("Stopping {0} (PID {1})" -f $process.ProcessName, $process.Id)
        Stop-Process -Id $process.Id -Force
    }

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (@(Get-ManagedProcesses -ExecutablePaths $ExecutablePaths).Count -eq 0) {
            return
        }
        Start-Sleep -Milliseconds 200
    }

    $remaining = @(Get-ManagedProcesses -ExecutablePaths $ExecutablePaths)
    if ($remaining.Count -gt 0) {
        $remainingDisplay = ($remaining | ForEach-Object { "$($_.ProcessName)($($_.Id))" } | Sort-Object) -join ", "
        throw ("Timed out waiting for processes to exit: {0}" -f $remainingDisplay)
    }
}

function Wait-ForMainWindow {
    param(
        [Parameter(Mandatory = $true)]
        [System.Diagnostics.Process]$Process,
        [Parameter(Mandatory = $true)]
        [int]$TimeoutSeconds
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($Process.HasExited) {
            throw "mGBA exited before its main window became available."
        }

        $Process.Refresh()
        if ($Process.MainWindowHandle -ne 0) {
            return
        }
        Start-Sleep -Milliseconds 200
    }

    throw "Timed out waiting for the mGBA main window."
}

function Start-MgbaAndAttach {
    param(
        [Parameter(Mandatory = $true)]
        [string]$MgbaExe,
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments,
        [Parameter(Mandatory = $true)]
        [int]$ProcessStartTimeoutSeconds,
        [Parameter(Mandatory = $true)]
        [int]$MainWindowTimeoutSeconds,
        [Parameter(Mandatory = $true)]
        [int]$PostLaunchSettleMilliseconds
    )

    $beforeIds = @(
        Get-ManagedProcesses -ExecutablePaths @($MgbaExe) |
            ForEach-Object { $_.Id }
    )

    & $MgbaExe @Arguments

    $deadline = (Get-Date).AddSeconds($ProcessStartTimeoutSeconds)
    $mgbaProcess = $null
    while ((Get-Date) -lt $deadline) {
        $candidates = @(
            Get-ManagedProcesses -ExecutablePaths @($MgbaExe) |
                Where-Object { $beforeIds -notcontains $_.Id }
        )
        if ($candidates.Count -gt 0) {
            $mgbaProcess = $candidates | Sort-Object StartTime -Descending | Select-Object -First 1
            break
        }
        Start-Sleep -Milliseconds 200
    }

    if ($null -eq $mgbaProcess) {
        throw "Timed out waiting for the launched mGBA process."
    }

    Wait-ForMainWindow -Process $mgbaProcess -TimeoutSeconds $MainWindowTimeoutSeconds
    Start-Sleep -Milliseconds $PostLaunchSettleMilliseconds
    $mgbaProcess.Refresh()
    return $mgbaProcess
}

function Focus-ProcessWindow {
    param(
        [Parameter(Mandatory = $true)]
        [System.Diagnostics.Process]$Process
    )

    $Process.Refresh()
    if ($Process.MainWindowHandle -eq 0) {
        throw "Cannot focus mGBA because its main window handle is unavailable."
    }

    [void][ShinydexUser32]::ShowWindowAsync($Process.MainWindowHandle, 9)
    Start-Sleep -Milliseconds 150
    [void][ShinydexUser32]::SetForegroundWindow($Process.MainWindowHandle)

    $shell = New-Object -ComObject WScript.Shell
    [void]$shell.AppActivate($Process.Id)
    Start-Sleep -Milliseconds 200
}

function Focus-WindowHandle {
    param(
        [Parameter(Mandatory = $true)]
        [IntPtr]$Handle
    )

    [void][ShinydexUser32]::ShowWindowAsync($Handle, 9)
    Start-Sleep -Milliseconds 150
    [void][ShinydexUser32]::SetForegroundWindow($Handle)
    Start-Sleep -Milliseconds 200
}

function Send-Keys {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Keys,
        [Parameter(Mandatory = $true)]
        [int]$DelayMilliseconds
    )

    [System.Windows.Forms.SendKeys]::SendWait($Keys)
    Start-Sleep -Milliseconds $DelayMilliseconds
}

function Wait-ForProcessWindow {
    param(
        [Parameter(Mandatory = $true)]
        [System.Diagnostics.Process]$Process,
        [Parameter(Mandatory = $true)]
        [string]$TitleRegex,
        [Parameter(Mandatory = $true)]
        [int]$TimeoutSeconds
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($Process.HasExited) {
            throw "mGBA exited while waiting for window matching '$TitleRegex'."
        }

        $windows = @(Get-ProcessWindows -Process $Process)
        $match = $windows | Where-Object { $_.Title -match $TitleRegex } | Select-Object -First 1
        if ($null -ne $match) {
            return $match
        }

        Start-Sleep -Milliseconds 200
    }

    $knownTitles = @(Get-ProcessWindows -Process $Process | ForEach-Object { $_.Title })
    $knownDisplay = if ($knownTitles.Count -gt 0) { $knownTitles -join ", " } else { "<none>" }
    throw "Timed out waiting for window matching '$TitleRegex'. Visible windows: $knownDisplay"
}

function Get-AutomationElementFromHandle {
    param(
        [Parameter(Mandatory = $true)]
        [IntPtr]$Handle
    )

    return [System.Windows.Automation.AutomationElement]::FromHandle($Handle)
}

function Find-AutomationElement {
    param(
        [Parameter(Mandatory = $true)]
        [System.Windows.Automation.AutomationElement]$Parent,
        [Parameter(Mandatory = $true)]
        [string]$Name,
        [Parameter(Mandatory = $true)]
        [System.Windows.Automation.ControlType]$ControlType,
        [Parameter(Mandatory = $true)]
        [int]$TimeoutSeconds
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $controlCondition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        $ControlType
    )

    while ((Get-Date) -lt $deadline) {
        $matches = $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $controlCondition)
        foreach ($candidate in $matches) {
            if ($candidate.Current.Name -eq $Name) {
                return $candidate
            }
        }
        Start-Sleep -Milliseconds 200
    }

    $names = @()
    $found = $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $controlCondition)
    foreach ($candidate in $found) {
        if ($candidate.Current.Name) {
            $names += $candidate.Current.Name
        }
    }
    $display = if ($names.Count -gt 0) { ($names | Sort-Object -Unique) -join ", " } else { "<none>" }
    throw "Timed out waiting for automation element '$Name'. Found $($ControlType.ProgrammaticName): $display"
}

function Find-FirstAutomationElement {
    param(
        [Parameter(Mandatory = $true)]
        [System.Windows.Automation.AutomationElement]$Parent,
        [Parameter(Mandatory = $true)]
        [string[]]$Names,
        [Parameter(Mandatory = $true)]
        [System.Windows.Automation.ControlType[]]$ControlTypes,
        [Parameter(Mandatory = $true)]
        [int]$TimeoutSeconds
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        foreach ($controlType in $ControlTypes) {
            $controlCondition = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                $controlType
            )
            $matches = $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $controlCondition)
            foreach ($candidate in $matches) {
                foreach ($name in $Names) {
                    if ($candidate.Current.Name -eq $name) {
                        return $candidate
                    }
                }
            }
        }
        Start-Sleep -Milliseconds 200
    }

    return $null
}

function Invoke-AutomationElement {
    param(
        [Parameter(Mandatory = $true)]
        [System.Windows.Automation.AutomationElement]$Element
    )

    $expandPattern = $null
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$expandPattern)) {
        if ($expandPattern.Current.ExpandCollapseState -eq [System.Windows.Automation.ExpandCollapseState]::Collapsed) {
            $expandPattern.Expand()
            return
        }
    }

    $invokePattern = $null
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$invokePattern)) {
        $invokePattern.Invoke()
        return
    }

    $selectionPattern = $null
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$selectionPattern)) {
        $selectionPattern.Select()
        return
    }

    throw "Automation element '$($Element.Current.Name)' does not support an invokable pattern."
}

function Open-ScriptingWindow {
    param(
        [Parameter(Mandatory = $true)]
        [System.Diagnostics.Process]$Process,
        [Parameter(Mandatory = $true)]
        [hashtable]$Config
    )

    Focus-ProcessWindow -Process $Process
    $mainWindowElement = Get-AutomationElementFromHandle -Handle $Process.MainWindowHandle
    $toolsMenuItem = Find-AutomationElement `
        -Parent $mainWindowElement `
        -Name $Config.ToolsMenuItemName `
        -ControlType ([System.Windows.Automation.ControlType]::MenuItem) `
        -TimeoutSeconds 5
    Invoke-AutomationElement -Element $toolsMenuItem
    Start-Sleep -Milliseconds $Config.DialogDelayMilliseconds

    $scriptingMenuItem = Find-AutomationElement `
        -Parent $mainWindowElement `
        -Name $Config.ScriptingMenuItemName `
        -ControlType ([System.Windows.Automation.ControlType]::MenuItem) `
        -TimeoutSeconds 5
    Invoke-AutomationElement -Element $scriptingMenuItem

    $scriptingWindow = Wait-ForProcessWindow `
        -Process $Process `
        -TitleRegex $Config.ScriptingWindowTitleRegex `
        -TimeoutSeconds $Config.ScriptingWindowTimeoutSeconds
    Focus-WindowHandle -Handle $scriptingWindow.Handle
    return $scriptingWindow
}

function Write-LuaBootstrapScript {
    param(
        [Parameter(Mandatory = $true)]
        [string]$BootstrapPath,
        [Parameter(Mandatory = $true)]
        [string[]]$LuaScriptPaths
    )

    $lines = @("-- Auto-generated by scripts/dev/restart-mgba-dev.ps1")
    foreach ($path in $LuaScriptPaths) {
        $escapedPath = $path -replace "\\", "\\"
        $lines += "dofile([[$escapedPath]])"
    }

    $bootstrapDir = Split-Path $BootstrapPath -Parent
    New-Item -ItemType Directory -Path $bootstrapDir -Force | Out-Null
    Set-Content -LiteralPath $BootstrapPath -Value $lines -Encoding ASCII
    return (Resolve-Path -LiteralPath $BootstrapPath).Path
}

function Load-LuaBootstrapScript {
    param(
        [Parameter(Mandatory = $true)]
        [System.Diagnostics.Process]$Process,
        [Parameter(Mandatory = $true)]
        [hashtable]$Config,
        [Parameter(Mandatory = $true)]
        [string]$BootstrapPath
    )

    $scriptingWindow = Open-ScriptingWindow -Process $Process -Config $Config
    $scriptingWindowElement = Get-AutomationElementFromHandle -Handle $scriptingWindow.Handle
    $promptCondition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
        $Config.ScriptingPromptAutomationId
    )
    $promptElement = $scriptingWindowElement.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $promptCondition)
    if ($null -ne $promptElement) {
        $valuePattern = $null
        if (-not $promptElement.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$valuePattern)) {
            throw "Scripting prompt does not expose ValuePattern."
        }

        $valuePattern.SetValue(("dofile([[{0}]])" -f $BootstrapPath))
        $runButton = Find-AutomationElement `
            -Parent $scriptingWindowElement `
            -Name $Config.ScriptingRunButtonName `
            -ControlType ([System.Windows.Automation.ControlType]::Button) `
            -TimeoutSeconds 3
        Invoke-AutomationElement -Element $runButton
        Focus-WindowHandle -Handle $scriptingWindow.Handle
        return
    }

    $loadScriptElement = Find-FirstAutomationElement `
        -Parent $scriptingWindowElement `
        -Names $Config.LoadScriptControlNames `
        -ControlTypes @(
            [System.Windows.Automation.ControlType]::Button,
            [System.Windows.Automation.ControlType]::MenuItem
        ) `
        -TimeoutSeconds 3

    if ($null -ne $loadScriptElement) {
        Invoke-AutomationElement -Element $loadScriptElement
    }
    else {
        Send-Keys -Keys "^o" -DelayMilliseconds $Config.FileDialogDelayMilliseconds
    }

    $openDialog = Wait-ForProcessWindow `
        -Process $Process `
        -TitleRegex $Config.OpenDialogTitleRegex `
        -TimeoutSeconds $Config.OpenDialogTimeoutSeconds
    Focus-WindowHandle -Handle $openDialog.Handle
    Send-Keys -Keys $BootstrapPath -DelayMilliseconds $Config.FileDialogDelayMilliseconds
    Send-Keys -Keys "~" -DelayMilliseconds $Config.FileDialogDelayMilliseconds
    Focus-WindowHandle -Handle $scriptingWindow.Handle
}

function Test-TcpEndpoint {
    param(
        [Parameter(Mandatory = $true)]
        [string]$EndpointHost,
        [Parameter(Mandatory = $true)]
        [int]$Port,
        [Parameter(Mandatory = $true)]
        [int]$TimeoutMilliseconds
    )

    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $result = $client.BeginConnect($EndpointHost, $Port, $null, $null)
        if (-not $result.AsyncWaitHandle.WaitOne($TimeoutMilliseconds, $false)) {
            return $false
        }

        $client.EndConnect($result)
        return $client.Connected
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

function Get-PortFromBaseUrl {
    param(
        [Parameter(Mandatory = $true)]
        [string]$BaseUrl
    )

    $uri = [System.Uri]$BaseUrl
    if ($uri.IsDefaultPort) {
        if ($uri.Scheme -eq "https") {
            return 443
        }
        return 80
    }

    return $uri.Port
}

function Wait-ForReadyEndpoints {
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Config
    )

    $baseUri = [System.Uri]$Config.BaseUrl
    $httpPort = Get-PortFromBaseUrl -BaseUrl $Config.BaseUrl
    $deadline = (Get-Date).AddSeconds($Config.ReadyTimeoutSeconds)

    while ((Get-Date) -lt $deadline) {
        $httpReady = Test-TcpEndpoint -EndpointHost $baseUri.Host -Port $httpPort -TimeoutMilliseconds 300
        $luaReady = Test-TcpEndpoint -EndpointHost $Config.LuaWorkerHost -Port $Config.LuaWorkerPort -TimeoutMilliseconds 300
        if ($httpReady -and $luaReady) {
            return
        }
        Start-Sleep -Milliseconds 250
    }

    throw "Timed out waiting for ready endpoints at $($Config.BaseUrl) and $($Config.LuaWorkerHost):$($Config.LuaWorkerPort)."
}

$mgbaExe = Resolve-RequiredPath -Path $Config.MgbaExe -Label "mGBA executable"
$mgbaHttpExe = Resolve-RequiredPath -Path $Config.MgbaHttpExe -Label "mGBA-http executable"
$romPath = Resolve-RequiredPath -Path $Config.RomPath -Label "ROM path"
$statePath = Resolve-RequiredPath -Path $Config.StatePath -Label "Savestate path"
$luaScriptPaths = @($Config.LuaScriptPaths | ForEach-Object { Resolve-RequiredPath -Path $_ -Label "Lua script" })
$bootstrapPath = Write-LuaBootstrapScript -BootstrapPath $Config.BootstrapPath -LuaScriptPaths $luaScriptPaths

$managedPaths = @($mgbaExe, $mgbaHttpExe)

Stop-ManagedProcesses -ExecutablePaths $managedPaths -TimeoutSeconds $Config.ProcessExitTimeoutSeconds

Write-Host "Starting mGBA-http..."
$mgbaHttpProcess = Start-Process -FilePath $mgbaHttpExe -WorkingDirectory (Split-Path $mgbaHttpExe -Parent) -PassThru

Write-Host "Starting mGBA..."
$mgbaArguments = @("-t", $statePath, $romPath)
$mgbaProcess = Start-MgbaAndAttach `
    -MgbaExe $mgbaExe `
    -Arguments $mgbaArguments `
    -ProcessStartTimeoutSeconds $Config.ProcessStartTimeoutSeconds `
    -MainWindowTimeoutSeconds $Config.MainWindowTimeoutSeconds `
    -PostLaunchSettleMilliseconds $Config.PostLaunchSettleMilliseconds
Load-LuaBootstrapScript -Process $mgbaProcess -Config $Config -BootstrapPath $bootstrapPath

if (-not $NoVerifyReady) {
    Wait-ForReadyEndpoints -Config $Config
}

Write-Host ""
Write-Host ("mGBA PID: {0}" -f $mgbaProcess.Id)
Write-Host ("mGBA-http PID: {0}" -f $mgbaHttpProcess.Id)
Write-Host ("Shared asset root: {0}" -f $SharedRepoRoot)
Write-Host ("Worktree root: {0}" -f $WorktreeRoot)
Write-Host ("Savestate loaded: {0}" -f $statePath)
Write-Host ("Lua bootstrap loaded: {0}" -f $bootstrapPath)
Write-Host ("Lua scripts loaded: {0}" -f ($luaScriptPaths -join ", "))
if ($NoVerifyReady) {
    Write-Host "Ready verification skipped."
}
else {
    Write-Host ("Ready endpoints: {0}, {1}:{2}" -f $Config.BaseUrl, $Config.LuaWorkerHost, $Config.LuaWorkerPort)
}

exit 0
