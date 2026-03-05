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
  5. Stops so you can load scripts manually from there.

mGBA supports loading a savestate on startup via `--savestate`, but Lua script
loading is still a GUI action, so this helper stops at the Scripting window
instead of trying to automate every method-specific script selection path.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent

# Dev config.
$Config = @{
    MgbaExe                    = Join-Path $RepoRoot "tools\mgba\mGBA.exe"
    MgbaHttpExe                = Join-Path $RepoRoot "tools\mgba-http\mGBA-http-0.8.1-win-x64-self-contained.exe"
    RomPath                    = Join-Path $RepoRoot "roms\Pokemon - FireRed Version.gba"
    StatePath                  = Join-Path $RepoRoot "states\gen3\firered\starter_before_pick_#3.ss1"
    LuaScriptPaths             = @(
        (Join-Path $RepoRoot "scripts\mgba\soft_reset_starter_worker.lua"),
        (Join-Path $RepoRoot "scripts\mgba\mGBASocketServer.lua")
    )
    BaseUrl                    = "http://127.0.0.1:5000"
    LuaWorkerHost              = "127.0.0.1"
    LuaWorkerPort              = 8765
    ProcessExitTimeoutSeconds  = 10
    MainWindowTimeoutSeconds   = 15
    ScriptingWindowTimeoutSeconds = 10
    ToolsMenuItemName          = "Tools"
    ScriptingMenuItemName      = "Scripting..."
    ScriptingWindowTitleRegex  = "Scripting"
    DialogDelayMilliseconds    = 500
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

function Quote-Argument {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Value
    )

    return '"' + ($Value -replace '"', '\"') + '"'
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
}

$mgbaExe = Resolve-RequiredPath -Path $Config.MgbaExe -Label "mGBA executable"
$mgbaHttpExe = Resolve-RequiredPath -Path $Config.MgbaHttpExe -Label "mGBA-http executable"
$romPath = Resolve-RequiredPath -Path $Config.RomPath -Label "ROM path"
$statePath = Resolve-RequiredPath -Path $Config.StatePath -Label "Savestate path"
$luaScriptPaths = @($Config.LuaScriptPaths | ForEach-Object { Resolve-RequiredPath -Path $_ -Label "Lua script" })

$managedPaths = @($mgbaExe, $mgbaHttpExe)

Stop-ManagedProcesses -ExecutablePaths $managedPaths -TimeoutSeconds $Config.ProcessExitTimeoutSeconds

Write-Host "Starting mGBA-http..."
$mgbaHttpProcess = Start-Process -FilePath $mgbaHttpExe -WorkingDirectory (Split-Path $mgbaHttpExe -Parent) -PassThru

Write-Host "Starting mGBA..."
$mgbaArguments = "-t $(Quote-Argument -Value $statePath) $(Quote-Argument -Value $romPath)"
$mgbaProcess = Start-Process `
    -FilePath $mgbaExe `
    -WorkingDirectory (Split-Path $mgbaExe -Parent) `
    -ArgumentList $mgbaArguments `
    -PassThru

Wait-ForMainWindow -Process $mgbaProcess -TimeoutSeconds $Config.MainWindowTimeoutSeconds
Open-ScriptingWindow -Process $mgbaProcess -Config $Config

Write-Host ""
Write-Host ("mGBA PID: {0}" -f $mgbaProcess.Id)
Write-Host ("mGBA-http PID: {0}" -f $mgbaHttpProcess.Id)
Write-Host ("Savestate loaded: {0}" -f $statePath)
Write-Host "Scripting window opened."