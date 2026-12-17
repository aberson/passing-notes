<#
.SYNOPSIS
  Open a new lane of work: one new, visible, independent Claude Code or Codex window.

.DESCRIPTION
  Support script for the lane-open skill (skills/lane-open/core.md). It writes a small
  launcher outside every repository and starts it in a new PowerShell window. The
  launcher removes the caller's host-session variables (CLAUDE*, CODEX_*; it keeps
  CLAUDE_CONFIG_DIR and CODEX_HOME) so the new session is an independent peer, not a
  child of the session that opened it. It also removes TERM=dumb inherited from a
  non-interactive parent so Codex can use the new interactive terminal. It never uses
  claude --bg, uses Full access only when explicitly selected or configured, and never touches another window.

  Run it as the real user. From a Codex sandbox it must run with escalation, or the
  window would belong to the sandbox user.

  Right after Start-Process it writes a launch record next to the launcher,
  <launcher>.launch.json (UTF-8 JSON, schema passing-notes.launch/2): the root
  powershell.exe pid and creation time, host, project, lane, title, launcher path and
  explicit local or operator close policy.
  The lane-close helper closes a finished window only when that record matches the live
  root process (a reused pid has another creation time). -DryRun prints the record's
  path and planned keys, with pid and created_utc null.

  A model token containing 'fable' (any case) is refused with exit 2 on either host
  before anything is written. On the Claude host the command always carries --model,
  'opus' when -Model is not given, and the aliases 'default' and 'best' (any case) are
  refused with exit 2 the same way, because they hand the lane to the account's own
  default, which can be Fable.

  Prints one JSON line. Exit 0 launched (or -DryRun planned); 2 bad argument; 4 the
  launch itself failed.

  ASCII only: Windows PowerShell 5.1 reads a no-BOM script as ANSI.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Project,
    [Parameter(Mandatory = $true)][string]$Lane,
    [Parameter(Mandatory = $true)][ValidateSet('claude', 'codex')][string]$HostName,
    [Parameter(Mandatory = $true)][string]$WorkingDirectory,
    [Parameter(Mandatory = $true)][string]$PromptFile,
    [string]$Title = '',
    [string]$Model = '',
    [ValidateSet('', 'low', 'medium', 'high', 'xhigh', 'max')][string]$Effort = '',
    [switch]$WorkspaceWrite,
    [ValidateSet('', 'user', 'auto-review', 'never', 'full-access')][string]$ApprovalMode = '',
    [ValidateSet('operator', 'local')][string]$ClosePolicy = 'operator',
    [switch]$TrustWorkspace,
    [string]$StoreRoot = '',
    [string]$StateRoot = '',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$IdPattern = '^[a-z0-9]+(-[a-z0-9]+)*$'
$TokenPattern = '^[A-Za-z0-9._:-]+$'

function Fail([int]$Code, [string]$Reason) {
    $obj = [ordered]@{ launched = $false; error = $Reason }
    Write-Output ($obj | ConvertTo-Json -Compress)
    exit $Code
}

function Quote([string]$Value) {
    return "'" + $Value.Replace("'", "''") + "'"
}

function Resolve-SafeWritableRoot([string]$Value, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Value -PathType Container)) { Fail 2 "$Label '$Value' is not an existing directory; no window opened." }
    $resolved = (Resolve-Path -LiteralPath $Value).Path
    if ([System.IO.Path]::GetPathRoot($resolved) -eq $resolved) { Fail 2 "$Label must not be a filesystem root; no window opened." }
    $cursor = Get-Item -LiteralPath $resolved -Force
    while ($null -ne $cursor) {
        if (($cursor.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { Fail 2 "$Label must not traverse a reparse point; no window opened." }
        $cursor = $cursor.Parent
    }
    return $resolved
}

if ($Project -notmatch $IdPattern -or $Project.Length -gt 32) { Fail 2 "project id '$Project' does not match the Passing Notes grammar" }
if ($Lane -notmatch $IdPattern -or $Lane.Length -gt 32 -or $Lane -in @('all', 'operator')) { Fail 2 "lane id '$Lane' does not match the Passing Notes grammar" }
if ($WorkspaceWrite -and $ApprovalMode -eq 'full-access') { Fail 2 'WorkspaceWrite conflicts with full-access' }
if ($ApprovalMode -eq 'never' -and -not $WorkspaceWrite) { Fail 2 'ApprovalMode never requires WorkspaceWrite' }
if ($WorkspaceWrite -and $HostName -ne 'codex') { Fail 2 'WorkspaceWrite applies only to codex lanes' }
if (($ApprovalMode -or $TrustWorkspace) -and $HostName -ne 'codex') { Fail 2 'ApprovalMode and TrustWorkspace apply only to codex lanes' }
if ($Model -and $Model -notmatch $TokenPattern) { Fail 2 "model '$Model' is not a plain model name or alias" }
# No lane runs on or calls the Fable model (lane rules, section 4, "When a lane is stuck").
# -match is case-insensitive, so aliases and full model ids both match. Refused before any
# probe, launcher, prompt copy or launch record; the error is the only output.
if ($Model -match 'fable') { Fail 2 "model '$Model' is Fable: no lane runs on or calls the Fable model (lane rules, section 4, When a lane is stuck). Planning windows on Fable are opened by the operator, not by lane-open. No window opened." }
# On the Claude host, 'default' and 'best' resolve to the account's own default model, which
# can be Fable. Refused, not rewritten to opus: the caller asked for something lane-open will
# not give, and a refusal says so where a silent rewrite would not. Omitting -Model gives opus.
# -in is case-insensitive. The Codex host has no such alias path and is unchanged.
if ($HostName -eq 'claude' -and $Model -in @('default', 'best')) { Fail 2 "model '$Model' is the Claude account's own default, which can be Fable: no lane runs on or calls the Fable model (lane rules, section 4, When a lane is stuck). Omit -Model for opus, or name a model. No window opened." }
if (-not (Test-Path -LiteralPath $WorkingDirectory -PathType Container)) { Fail 2 "working directory '$WorkingDirectory' does not exist" }
if (-not (Test-Path -LiteralPath $PromptFile -PathType Leaf)) { Fail 2 "prompt file '$PromptFile' does not exist" }
if ($Title -match '[\r\n"]') { Fail 2 'title must be one line without double quotes' }

$WorkingDirectory = (Resolve-Path -LiteralPath $WorkingDirectory).Path
if (-not $Title) {
    if ($HostName -eq 'codex') { $Title = "$Lane ($Project) - $env:COMPUTERNAME" } else { $Title = "$Project - $Lane lane" }
}
if (-not $StoreRoot) {
    if ($env:PASSING_NOTES_ROOT) { $StoreRoot = $env:PASSING_NOTES_ROOT } else { $StoreRoot = Join-Path $env:LOCALAPPDATA 'passing-notes' }
}
if (-not $StateRoot) { $StateRoot = Join-Path $env:LOCALAPPDATA 'passing-notes-lanes' }

# A linked worktree keeps its writable index, refs, logs and objects under the main
# repository's common .git directory, outside the worktree root. Add only that metadata
# directory, and only after Git proves the standard linked-worktree relationship. A
# crafted .git file must not turn an arbitrary directory into a writable root.
$gitMetadataRoot = ''
if ($HostName -eq 'codex' -and $WorkspaceWrite) {
    $StoreRoot = Resolve-SafeWritableRoot $StoreRoot 'Passing Notes writable root'
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail 2 'Codex workspace-write launch requires Git on PATH' }
    $top = (& git -C $WorkingDirectory rev-parse --show-toplevel 2>$null)
    $topCode = $LASTEXITCODE
    $gitDir = (& git -C $WorkingDirectory rev-parse --path-format=absolute --git-dir 2>$null)
    $gitDirCode = $LASTEXITCODE
    $commonDir = (& git -C $WorkingDirectory rev-parse --path-format=absolute --git-common-dir 2>$null)
    $commonCode = $LASTEXITCODE
    if ($topCode -ne 0 -or $gitDirCode -ne 0 -or $commonCode -ne 0) { Fail 2 'WorkspaceWrite needs a verified Git worktree root; no window opened.' }
    $top = (Resolve-Path -LiteralPath ($top -join '')).Path
    if ($top -ne $WorkingDirectory) { Fail 2 'WorkingDirectory must be the Git worktree root for WorkspaceWrite; no window opened.' }
    $gitDir = (Resolve-Path -LiteralPath ($gitDir -join '')).Path
    $commonDir = (Resolve-Path -LiteralPath ($commonDir -join '')).Path
    if ($gitDir -ne $commonDir) {
        $expectedParent = Join-Path $commonDir 'worktrees'
        $actualParent = Split-Path -Parent $gitDir
        $worktreeDotGit = Join-Path $WorkingDirectory '.git'
        $backPointerFile = Join-Path $gitDir 'gitdir'
        if ((Split-Path -Leaf $commonDir) -ne '.git' -or $actualParent -ne $expectedParent -or -not (Test-Path -LiteralPath $commonDir -PathType Container) -or -not (Test-Path -LiteralPath $worktreeDotGit -PathType Leaf) -or -not (Test-Path -LiteralPath $backPointerFile -PathType Leaf)) {
            Fail 2 'Linked worktree Git metadata root is not the standard common .git directory; no window opened.'
        }
        $backPointer = [System.IO.File]::ReadAllText($backPointerFile).Trim()
        if (-not $backPointer -or -not (Test-Path -LiteralPath $backPointer -PathType Leaf) -or (Resolve-Path -LiteralPath $backPointer).Path -ne (Resolve-Path -LiteralPath $worktreeDotGit).Path) {
            Fail 2 'Linked worktree Git metadata does not point back to this worktree; no window opened.'
        }
        $gitMetadataRoot = Resolve-SafeWritableRoot $commonDir 'Linked worktree Git metadata root'
    }
}

# Read supported host configuration before opening a window. Never silently trust
# a workspace or select automatic review. Dry runs describe but do not run probes.
$codexOverrides = @()
$preflight = $null
if ($HostName -eq 'codex') {
    # An empty item list stops Codex's OSC title writes, including run-state redraws.
    # The launcher's console title then stays visible in Windows Terminal.
    $terminalTitleOverride = 'tui.terminal_title=[]'
    $codexOverrides += $terminalTitleOverride
    # Keep instruction discovery bounded for this process only. The same override is
    # passed to config/read and the interactive command so the evidence matches launch.
    $projectDocOverride = 'project_doc_max_bytes=131072'
    $codexOverrides += $projectDocOverride
    # --approve-for-me itself selects workspace-write, so probe what will actually launch.
    if ($WorkspaceWrite -or $ApprovalMode -eq 'auto-review') { $codexOverrides += 'sandbox_mode=workspace-write' }
    if ($ApprovalMode -eq 'full-access') {
        $codexOverrides += 'sandbox_mode=danger-full-access'
        $codexOverrides += 'approval_policy=never'
    } elseif ($ApprovalMode -eq 'never') {
        $codexOverrides += 'approval_policy=never'
    } elseif ($ApprovalMode) {
        $codexOverrides += 'approval_policy=on-request'
        $reviewer = if ($ApprovalMode -eq 'auto-review') { 'auto_review' } else { 'user' }
        $codexOverrides += "approvals_reviewer=$reviewer"
    }
    if ($TrustWorkspace) {
        if ($WorkingDirectory.Contains("'")) { Fail 2 'TrustWorkspace needs a path without a single quote; configure trust through Codex first' }
        $trustOverride = "projects={ '" + $WorkingDirectory + "' = { trust_level = 'trusted' } }"
        $codexOverrides += $trustOverride
    }
    $requestedWritableRoots = @($StoreRoot)
    if ($gitMetadataRoot) { $requestedWritableRoots += $gitMetadataRoot }
    if ($WorkspaceWrite) {
        $tomlRoots = @($requestedWritableRoots | ForEach-Object { '"' + $_.Replace('\', '\\').Replace('"', '\"') + '"' })
        $writableRootsOverride = 'sandbox_workspace_write.writable_roots=[' + ($tomlRoots -join ',') + ']'
        $codexOverrides += $writableRootsOverride
    }
    $preflight = [ordered]@{ state = 'not run (dry run)'; requested_store_root = $StoreRoot; explicit_trust = [bool]$TrustWorkspace; approval_mode = $ApprovalMode }
    if (-not $DryRun) {
        if (-not (Get-Command python -ErrorAction SilentlyContinue)) { Fail 2 'Codex preflight requires Python 3.11 or newer on PATH' }
        $probeArgs = @((Join-Path $PSScriptRoot 'codex-preflight.py'), '--cwd', $WorkingDirectory)
        foreach ($override in $codexOverrides) { $probeArgs += @('-c', $override) }
        $probeOutput = & python @probeArgs
        if ($LASTEXITCODE -ne 0) { Fail 2 ("Codex preflight failed: " + ($probeOutput -join ' ')) }
        $preflight = ($probeOutput -join "`n") | ConvertFrom-Json
        if ($preflight.workspace_trust -ne 'trusted') { Fail 2 'Workspace trust is not established. Review it in the coordinator window and use explicit -TrustWorkspace only for an authorized workspace; no window opened.' }
        if ($preflight.permission_profile) { Fail 2 'A named Codex permission profile is active; verify its effective writable roots through the host before launching. No window opened.' }
        if ($preflight.sandbox_mode -notin @('workspace-write', 'danger-full-access')) { Fail 2 'Codex writable store is not verified. Use -WorkspaceWrite for an authorized coding lane; no window opened.' }
        if ($preflight.approval_policy -eq 'host-default (unverified)' -or ($preflight.approval_policy -ne 'never' -and $preflight.approvals_reviewer -eq 'host-default (unverified)')) { Fail 2 'Select explicit -ApprovalMode user or auto-review after reviewing the native approval limitation. No window opened.' }
        if ($preflight.project_doc_max_bytes -ne 131072) { Fail 2 'Codex preflight did not preserve project_doc_max_bytes=131072; no window opened.' }
        if ($WorkspaceWrite) {
            $reportedRoots = @($preflight.writable_roots | ForEach-Object { [System.IO.Path]::GetFullPath([string]$_) })
            foreach ($root in $requestedWritableRoots) {
                if ([System.IO.Path]::GetFullPath($root) -notin $reportedRoots) { Fail 2 "Codex preflight did not preserve writable root '$root'; no window opened." }
            }
        }
    }
}

# Windows PowerShell 5.1 mangles double quotes inside native-command arguments, which
# cut a prompt short in testing. The prompt travels as an argument, so they become '.
$utf8 = New-Object System.Text.UTF8Encoding($false)
$prompt = [System.IO.File]::ReadAllText((Resolve-Path -LiteralPath $PromptFile).Path, $utf8)
$quotesReplaced = $prompt.Contains('"')
$prompt = $prompt.Replace('"', "'")
if (-not $prompt.Trim()) { Fail 2 'prompt file is empty' }

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$folder = Join-Path $StateRoot $Project
$launcher = Join-Path $folder "$Lane-$stamp.ps1"
$promptCopy = Join-Path $folder "$Lane-$stamp.prompt.txt"
$launchRecord = "$launcher.launch.json"

# One builder for the planned (-DryRun) and the written record, so the keys cannot drift.
function New-LaunchRecord($ProcessId, $CreatedUtc) {
    return [ordered]@{
        schema = 'passing-notes.launch/2'
        pid = $ProcessId
        created_utc = $CreatedUtc
        host = $HostName
        project = $Project
        lane = $Lane
        title = $Title
        launcher = $launcher
        close_policy = $ClosePolicy
    }
}

if ($HostName -eq 'claude') {
    $cmd = '& claude -n ' + (Quote $Title)
    # Always pass a model: the Claude host's own default could be Fable.
    $claudeModel = if ($Model) { $Model } else { 'opus' }
    $cmd += ' --model ' + (Quote $claudeModel)
    if ($Effort) { $cmd += ' --effort ' + (Quote $Effort) }
    $cmd += ' $prompt'
} else {
    $cmd = '& codex -C ' + (Quote $WorkingDirectory) + ' --add-dir ' + (Quote $StoreRoot)
    if ($gitMetadataRoot) { $cmd += ' --add-dir ' + (Quote $gitMetadataRoot) }
    # lane-close also sets the verified launcher's console title after the card is done.
    $cmd += ' -c ' + (Quote $terminalTitleOverride)
    $cmd += ' -c ' + (Quote $projectDocOverride)
    if ($WorkspaceWrite -and $ApprovalMode -ne 'auto-review') { $cmd += ' --sandbox workspace-write' }
    if ($ApprovalMode -eq 'auto-review') { $cmd += ' --approve-for-me' }
    if ($ApprovalMode -eq 'never') { $cmd += ' --ask-for-approval never' }
    if ($ApprovalMode -eq 'full-access') { $cmd += ' --sandbox danger-full-access --ask-for-approval never' }
    if ($ApprovalMode -eq 'user') { $cmd += ' --ask-for-approval on-request -c approvals_reviewer=user' }
    if ($TrustWorkspace) { $cmd += ' -c ' + (Quote $trustOverride) }
    if ($Model) { $cmd += ' -m ' + (Quote $Model) }
    # An unquoted TOML value is passed through as a literal string by codex -c.
    if ($Effort) { $cmd += ' -c ' + (Quote "model_reasoning_effort=$Effort") }
    $cmd += ' $prompt'
}

$lines = @(
    ('# Generated by the lane-open skill. Opens one lane window; safe to delete afterwards.'),
    ("`$ErrorActionPreference = 'Stop'"),
    ("Get-ChildItem Env: | Where-Object { (`$_.Name -like 'CLAUDE*' -and `$_.Name -ne 'CLAUDE_CONFIG_DIR') -or (`$_.Name -like 'CODEX_*' -and `$_.Name -ne 'CODEX_HOME') } | ForEach-Object { Remove-Item -LiteralPath ('Env:' + `$_.Name) }"),
    ("if (`$env:TERM -eq 'dumb') { Remove-Item Env:TERM }"),
    ("`$Host.UI.RawUI.WindowTitle = " + (Quote $Title)),
    ('Set-Location -LiteralPath ' + (Quote $WorkingDirectory)),
    ("`$prompt = [System.IO.File]::ReadAllText(" + (Quote $promptCopy) + ', (New-Object System.Text.UTF8Encoding($false)))'),
    ($cmd)
)
$launcherText = ($lines -join "`r`n") + "`r`n"

$result = [ordered]@{
    launched = $false
    dry_run = [bool]$DryRun
    host = $HostName
    project = $Project
    lane = $Lane
    title = $Title
    working_directory = $WorkingDirectory
    launcher = $launcher
    launch_record = $launchRecord
    prompt_file = $promptCopy
    double_quotes_replaced = $quotesReplaced
    pid = $null
    close_policy = $ClosePolicy
    preflight = $preflight
    git_metadata_root = $gitMetadataRoot
}

if ($DryRun) {
    $result['launcher_text'] = $launcherText
    $result['launch_record_plan'] = New-LaunchRecord $null $null
    Write-Output ($result | ConvertTo-Json -Compress)
    exit 0
}

try {
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    [System.IO.File]::WriteAllText($promptCopy, $prompt, $utf8)
    # UTF-8 with a BOM, so Windows PowerShell 5.1 reads non-ASCII titles and paths correctly.
    [System.IO.File]::WriteAllText($launcher, $launcherText, (New-Object System.Text.UTF8Encoding($true)))
    $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoExit', '-ExecutionPolicy', 'Bypass', '-File', $launcher) -WorkingDirectory $WorkingDirectory -PassThru
} catch {
    Fail 4 ("launch failed: " + $_.Exception.Message)
}
$result['launched'] = $true
$result['pid'] = $proc.Id
# Written once, right after Start-Process. The window is already open, so a failure
# here is reported, not fatal; without a record the helper never closes the window.
try {
    $created = $proc.StartTime.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [System.Globalization.CultureInfo]::InvariantCulture)
    $record = New-LaunchRecord ([int]$proc.Id) $created
    [System.IO.File]::WriteAllText($launchRecord, ($record | ConvertTo-Json -Compress), $utf8)
} catch {
    $result['launch_record_error'] = $_.Exception.Message
}
Write-Output ($result | ConvertTo-Json -Compress)
exit 0
