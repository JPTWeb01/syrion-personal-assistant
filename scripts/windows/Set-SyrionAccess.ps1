<#
.SYNOPSIS
Sets up the syrion-runtime Windows account and the NTFS permissions Syrion relies on (ADR-0017).

.DESCRIPTION
With no switch, nothing changes: the script prints what -Apply would do.

-Apply (elevated PowerShell) makes the changes:
  * creates the standard, non-admin account syrion-runtime with a long random password that is
    never shown, and hides it from the sign-in screen;
  * creates the data folder (default %ProgramData%\Syrion) with inheritance turned off: only
    SYSTEM, Administrators, the owner and syrion-runtime have access;
  * moves the owner's existing database from %USERPROFILE%\.syrion, checks the copy with
    `syrion audit verify`, and renames the old file to syrion.db.moved;
  * sets SYRION_DATA_DIR for the whole machine, so every Syrion command uses that folder;
  * grants syrion-runtime read access to each PRIVATE root from `syrion roots list`, and adds an
    explicit deny to each RESTRICTED root;
  * revokes grants it made earlier for roots that are no longer listed.

-Verify reports every difference from that state and exits 1 if there is one.
-Remove revokes every grant this script made. -DeleteAccount also deletes the account. The data
folder, its contents and SYRION_DATA_DIR stay.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\windows\Set-SyrionAccess.ps1

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\windows\Set-SyrionAccess.ps1 -Apply
#>
[CmdletBinding(DefaultParameterSetName = 'Plan')]
param(
    [Parameter(ParameterSetName = 'Apply', Mandatory = $true)][switch]$Apply,
    [Parameter(ParameterSetName = 'Verify', Mandatory = $true)][switch]$Verify,
    [Parameter(ParameterSetName = 'Remove', Mandatory = $true)][switch]$Remove,
    [Parameter(ParameterSetName = 'Remove')][switch]$DeleteAccount,
    [ValidatePattern('^[A-Za-z0-9._-]{1,20}$')][string]$AccountName = 'syrion-runtime',
    [string]$DataDir = (Join-Path $env:ProgramData 'Syrion'),
    [string]$Owner = [Security.Principal.WindowsIdentity]::GetCurrent().Name,
    [string]$MoveFrom = (Join-Path $env:USERPROFILE '.syrion'),
    # Default: the repository's services\runtime\.venv\Scripts\syrion.exe.
    [string]$SyrionExe = '',
    # Normally read from `syrion roots list --json`. Given explicitly, the database is not read.
    [string[]]$Root = @(),
    [string[]]$RestrictedRoot = @(),
    # Where the script records the grants it made. Only administrators can change it.
    [string]$StateKey = 'HKLM:\SOFTWARE\Syrion\Access',
    [switch]$SkipEnvironment
)

Set-StrictMode -Version 3
$ErrorActionPreference = 'Stop'

$Mode = $PSCmdlet.ParameterSetName
$Changing = $Mode -eq 'Apply' -or $Mode -eq 'Remove'
$script:Drift = 0

$SystemSid = New-Object Security.Principal.SecurityIdentifier 'S-1-5-18'
$AdminsSid = New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'
$Inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
$NoPropagation = [Security.AccessControl.PropagationFlags]::None
$Synchronize = [int][Security.AccessControl.FileSystemRights]::Synchronize
$ReadRights = [Security.AccessControl.FileSystemRights]::ReadAndExecute
$HiddenKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'
$EnvName = 'SYRION_DATA_DIR'
$DbFiles = @('syrion.db', 'syrion.db-wal', 'syrion.db-shm')

# --- output -----------------------------------------------------------------------------------

function Write-Ok([string]$Text) { Write-Host "  ok      $Text" }

function Write-Drift([string]$Text) {
    $script:Drift++
    Write-Host "  DRIFT   $Text"
}

# In Plan mode, describe the change; in Apply and Remove, make it. Verify never gets here.
function Invoke-Change([string]$Text, [scriptblock]$Do) {
    if ($Changing) {
        Write-Host "  change  $Text"
        & $Do
    } else {
        Write-Host "  would   $Text"
    }
}

# Plan, Apply: change what differs. Verify: report it.
function Set-State([bool]$IsRight, [string]$Right, [string]$Change, [scriptblock]$Do) {
    if ($IsRight) {
        Write-Ok $Right
    } elseif ($Mode -eq 'Verify') {
        Write-Drift "not yet: $Right"
    } else {
        Invoke-Change $Change $Do
    }
}

# --- accounts and ACLs ------------------------------------------------------------------------

function Get-Sid([string]$Name) {
    try {
        return (New-Object Security.Principal.NTAccount $Name).Translate(
            [Security.Principal.SecurityIdentifier])
    } catch {
        return $null
    }
}

function Get-RuntimeSid { Get-Sid "$env:COMPUTERNAME\$AccountName" }

function Get-Rights($Rule) { [int]$Rule.FileSystemRights -band (-bnot $Synchronize) }

function Get-ExplicitRules([string]$Path) {
    $acl = (Get-Item -LiteralPath $Path -Force).GetAccessControl('Access')
    @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))
}

function Set-Access([string]$Path, [scriptblock]$Edit) {
    $item = Get-Item -LiteralPath $Path -Force
    $acl = $item.GetAccessControl('Access')
    & $Edit $acl
    $item.SetAccessControl($acl)
}

function New-Rule($Sid, $Rights, [string]$Type) {
    New-Object Security.AccessControl.FileSystemAccessRule($Sid, $Rights, $Inherit, $NoPropagation, $Type)
}

function Test-Rule([string]$Path, $Sid, [string]$Type) {
    if ($null -eq $Sid) { return $false }
    foreach ($rule in Get-ExplicitRules $Path) {
        if ($rule.IdentityReference -eq $Sid -and [string]$rule.AccessControlType -eq $Type -and
            $rule.InheritanceFlags -eq $Inherit -and
            ((Get-Rights $rule) -band [int]$ReadRights) -eq [int]$ReadRights) {
            return $true
        }
    }
    return $false
}

function Remove-RuntimeRules([string]$Path, $Sid) {
    if ($null -eq $Sid -or -not (Test-Path -LiteralPath $Path -PathType Container)) { return $false }
    $found = @(Get-ExplicitRules $Path | Where-Object { $_.IdentityReference -eq $Sid })
    if ($found.Count -eq 0) { return $false }
    Invoke-Change "remove $AccountName's permissions from $Path" {
        Set-Access $Path { param($acl) $acl.PurgeAccessRules($Sid) }
    }
    return $true
}

# The four entries the data folder must have, and nothing else.
function Get-DataDirRules($RuntimeSid, $OwnerSid) {
    $full = [Security.AccessControl.FileSystemRights]::FullControl
    $modify = [Security.AccessControl.FileSystemRights]::Modify
    @(
        (New-Rule $SystemSid $full 'Allow'),
        (New-Rule $AdminsSid $full 'Allow'),
        (New-Rule $OwnerSid $modify 'Allow'),
        (New-Rule $RuntimeSid $modify 'Allow')
    )
}

function Format-Rule($Rule) {
    '{0}|{1}|{2}|{3}' -f $Rule.IdentityReference.Value, $Rule.AccessControlType, (Get-Rights $Rule),
        $Rule.InheritanceFlags
}

function Test-DataDirAcl($RuntimeSid, $OwnerSid) {
    if ($null -eq $RuntimeSid -or -not (Test-Path -LiteralPath $DataDir -PathType Container)) {
        return $false
    }
    $acl = (Get-Item -LiteralPath $DataDir -Force).GetAccessControl('Access')
    if (-not $acl.AreAccessRulesProtected) { return $false }
    $want = @(Get-DataDirRules $RuntimeSid $OwnerSid | ForEach-Object { Format-Rule $_ } | Sort-Object)
    $have = @(Get-ExplicitRules $DataDir | ForEach-Object { Format-Rule $_ } | Sort-Object)
    return ($want -join ';') -eq ($have -join ';')
}

# Files and folders inside the data folder must only inherit its permissions.
function Get-OddChildren {
    if (-not (Test-Path -LiteralPath $DataDir -PathType Container)) { return @() }
    @(Get-ChildItem -LiteralPath $DataDir -Recurse -Force | Where-Object {
        $acl = $_.GetAccessControl('Access')
        $acl.AreAccessRulesProtected -or
            @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier])).Count -gt 0
    })
}

function Test-IsAdministrator($Sid) {
    if ($null -eq $Sid) { return $false }
    try {
        return [bool](Get-LocalGroupMember -SID $AdminsSid.Value -ErrorAction Stop |
            Where-Object { $_.SID -eq $Sid })
    } catch {
        # Get-LocalGroupMember fails when the group holds an orphaned SID; fall back to ADSI.
        $group = [ADSI]"WinNT://./$($AdminsSid.Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]),group"
        foreach ($member in @($group.psbase.Invoke('Members'))) {
            $bytes = $member.GetType().InvokeMember('objectSid', 'GetProperty', $null, $member, $null)
            if ((New-Object Security.Principal.SecurityIdentifier($bytes, 0)) -eq $Sid) { return $true }
        }
        return $false
    }
}

function New-Password {
    $alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!#%+-.:=?@_'
    $bytes = New-Object byte[] 48
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $secure = New-Object Security.SecureString
    foreach ($b in $bytes) { $secure.AppendChar($alphabet[$b % $alphabet.Length]) }
    $secure.MakeReadOnly()
    return $secure
}

# --- grants record ----------------------------------------------------------------------------

function Get-Recorded {
    if (-not (Test-Path -LiteralPath $StateKey)) { return @() }
    $value = (Get-ItemProperty -LiteralPath $StateKey -Name Grants -ErrorAction SilentlyContinue)
    if ($null -eq $value) { return @() }
    @($value.Grants | Where-Object { $_ })
}

function Save-Recorded([string[]]$Grants) {
    if ($Mode -ne 'Apply') { return }
    if ($Grants.Count -eq 0) {
        if (Test-Path -LiteralPath $StateKey) { Remove-Item -LiteralPath $StateKey -Recurse -Force }
        return
    }
    if (-not (Test-Path -LiteralPath $StateKey)) { New-Item -Path $StateKey -Force | Out-Null }
    New-ItemProperty -LiteralPath $StateKey -Name Grants -PropertyType MultiString `
        -Value ([string[]]@($Grants | Sort-Object -Unique)) -Force | Out-Null
}

# --- roots ------------------------------------------------------------------------------------

function Invoke-Syrion([string[]]$Arguments, [string]$DataFolder) {
    if (-not (Test-Path -LiteralPath $SyrionExe -PathType Leaf)) {
        throw "syrion.exe not found at $SyrionExe. Run ``uv sync`` in services\runtime, or pass -SyrionExe."
    }
    $previous = $env:SYRION_DATA_DIR
    try {
        $env:SYRION_DATA_DIR = $DataFolder
        $output = & $SyrionExe @Arguments 2>&1 | ForEach-Object { "$_" }
        return [pscustomobject]@{ Code = $LASTEXITCODE; Output = ($output -join "`n") }
    } finally {
        $env:SYRION_DATA_DIR = $previous
    }
}

function Get-Roots {
    if ($Root.Count -gt 0 -or $RestrictedRoot.Count -gt 0) {
        return [pscustomobject]@{ Private = $Root; Restricted = $RestrictedRoot }
    }
    # The roots live in the database: in the data folder once moved, else in the old folder.
    $source = $DataDir
    if (-not (Test-Path -LiteralPath (Join-Path $DataDir 'syrion.db')) -and
        (Test-Path -LiteralPath (Join-Path $MoveFrom 'syrion.db'))) {
        $source = $MoveFrom
    }
    if (-not (Test-Path -LiteralPath (Join-Path $source 'syrion.db'))) {
        return [pscustomobject]@{ Private = @(); Restricted = @() }
    }
    $result = Invoke-Syrion @('roots', 'list', '--json') $source
    if ($result.Code -ne 0) { throw "syrion roots list failed:`n$($result.Output)" }
    $line = @($result.Output -split "`n" | Where-Object { $_.TrimStart().StartsWith('[') })[-1]
    # PowerShell 5.1 emits a JSON array as one object; the extra pipeline step unrolls it.
    $roots = @(($line | ConvertFrom-Json) | ForEach-Object { $_ })
    [pscustomobject]@{
        Private = @($roots | Where-Object { $_.classification -eq 'private' } | ForEach-Object { $_.path })
        Restricted = @($roots | Where-Object { $_.classification -eq 'restricted' } | ForEach-Object { $_.path })
    }
}

# --- database move ----------------------------------------------------------------------------

function Assert-NotInUse([string]$Path) {
    try {
        $stream = [IO.File]::Open($Path, 'Open', 'ReadWrite', 'None')
        $stream.Dispose()
    } catch {
        throw "$Path is in use. Quit the Syrion runtime, the tray and any syrion command, then run again."
    }
}

function Move-Database {
    $old = Join-Path $MoveFrom 'syrion.db'
    $new = Join-Path $DataDir 'syrion.db'
    $hasOld = Test-Path -LiteralPath $old -PathType Leaf
    $hasNew = Test-Path -LiteralPath $new -PathType Leaf
    if ($hasOld -and $hasNew) {
        $message = "both $old and $new exist. Keep one: rename the other, then run again."
        if ($Mode -eq 'Verify') { Write-Drift $message; return }
        throw "Not moving the database: $message"
    }
    if (-not $hasOld) {
        if ($hasNew) { Write-Ok "database is in $DataDir" }
        else { Write-Ok "no database yet; the runtime creates one in $DataDir" }
        return
    }
    if ($Mode -eq 'Verify') { Write-Drift "database is still in $MoveFrom"; return }
    Invoke-Change "move the database from $MoveFrom to $DataDir, check it, keep the old one as .moved" {
        $present = @($DbFiles | Where-Object { Test-Path -LiteralPath (Join-Path $MoveFrom $_) })
        foreach ($name in $present) { Assert-NotInUse (Join-Path $MoveFrom $name) }
        foreach ($name in $present) {
            Copy-Item -LiteralPath (Join-Path $MoveFrom $name) -Destination (Join-Path $DataDir $name)
        }
        $check = Invoke-Syrion @('audit', 'verify', '--database', $new) $DataDir
        if ($check.Code -ne 0) {
            foreach ($name in $present) { Remove-Item -LiteralPath (Join-Path $DataDir $name) -Force }
            throw "The copied database failed ``syrion audit verify``; nothing was moved.`n$($check.Output)"
        }
        Write-Host ($check.Output -split "`n" | Select-Object -First 1)
        foreach ($name in $present) {
            Rename-Item -LiteralPath (Join-Path $MoveFrom $name) -NewName "$name.moved"
        }
    }
}

# --- main -------------------------------------------------------------------------------------

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if ($Changing -and -not $IsAdmin) { throw 'Run this from PowerShell opened with "Run as administrator".' }

$OwnerSid = Get-Sid $Owner
if ($null -eq $OwnerSid) { throw "Unknown owner account '$Owner'. Pass -Owner DOMAIN\name." }
if ($OwnerSid -eq $SystemSid) { throw 'The owner cannot be SYSTEM. Pass -Owner DOMAIN\name.' }

$DataDir = [IO.Path]::GetFullPath($DataDir)
$MoveFrom = [IO.Path]::GetFullPath($MoveFrom)
# $PSScriptRoot is empty inside param() defaults in Windows PowerShell 5.1, so resolve it here.
if (-not $SyrionExe) {
    $SyrionExe = Join-Path $PSScriptRoot '..\..\services\runtime\.venv\Scripts\syrion.exe'
}
$SyrionExe = [IO.Path]::GetFullPath($SyrionExe)

switch ($Mode) {
    'Plan' { Write-Host 'Nothing changes in this run. Run again with -Apply to make these changes.' }
    'Apply' { Write-Host 'Applying.' }
    'Verify' { Write-Host 'Checking.' }
    'Remove' { Write-Host 'Removing the grants this script made.' }
}
Write-Host "Owner: $Owner   Account: $AccountName   Data folder: $DataDir"
Write-Host ''

if ($Mode -eq 'Remove') {
    $sid = Get-RuntimeSid
    $roots = Get-Roots
    $paths = @(@(Get-Recorded | ForEach-Object { $_.Substring($_.IndexOf('|') + 1) }) +
        $roots.Private + $roots.Restricted + $DataDir | Sort-Object -Unique)
    $removed = 0
    foreach ($path in $paths) { if (Remove-RuntimeRules $path $sid) { $removed++ } }
    if ($removed -eq 0) { Write-Ok "no permissions for $AccountName left on Syrion's folders" }
    if (Test-Path -LiteralPath $StateKey) {
        Invoke-Change 'forget the recorded grants' { Remove-Item -LiteralPath $StateKey -Recurse -Force }
    }
    if ($DeleteAccount) {
        if (Get-LocalUser -Name $AccountName -ErrorAction SilentlyContinue) {
            Invoke-Change "delete the account $AccountName" { Remove-LocalUser -Name $AccountName }
        }
        if ($null -ne (Get-ItemProperty -LiteralPath $HiddenKey -Name $AccountName -ErrorAction SilentlyContinue)) {
            Invoke-Change 'remove its sign-in screen entry' {
                Remove-ItemProperty -LiteralPath $HiddenKey -Name $AccountName
            }
        }
        if (Test-Path -LiteralPath "$env:SystemDrive\Users\$AccountName") {
            Write-Host "  note    its profile folder $env:SystemDrive\Users\$AccountName is left in place."
        }
    } else {
        Write-Host "  note    the account $AccountName stays. Add -DeleteAccount to delete it."
    }
    Write-Host "  note    $DataDir, its contents and $EnvName stay."
    exit 0
}

# 1. The account.
$user = Get-LocalUser -Name $AccountName -ErrorAction SilentlyContinue
Set-State ($null -ne $user) "account $AccountName exists" "create the standard account $AccountName" {
    New-LocalUser -Name $AccountName -Password (New-Password) -PasswordNeverExpires `
        -UserMayNotChangePassword -AccountNeverExpires `
        -Description 'Runs the Syrion runtime (Set-SyrionAccess.ps1)' | Out-Null  # at most 48
}
$RuntimeSid = Get-RuntimeSid
if (Test-IsAdministrator $RuntimeSid) {
    $message = "$AccountName is in Administrators. Remove it from that group; Syrion must not run as an admin."
    if ($Mode -eq 'Verify') { Write-Drift $message } else { throw $message }
} elseif ($null -ne $RuntimeSid) {
    Write-Ok "$AccountName is not an administrator"
}
$hidden = Get-ItemProperty -LiteralPath $HiddenKey -Name $AccountName -ErrorAction SilentlyContinue
Set-State ($null -ne $hidden -and $hidden.$AccountName -eq 0) "$AccountName is hidden from the sign-in screen" `
    "hide $AccountName from the sign-in screen" {
    if (-not (Test-Path -LiteralPath $HiddenKey)) { New-Item -Path $HiddenKey -Force | Out-Null }
    New-ItemProperty -LiteralPath $HiddenKey -Name $AccountName -PropertyType DWord -Value 0 -Force | Out-Null
}

# 2. The data folder: read the roots first, while the database is still where it was.
$roots = Get-Roots
Set-State (Test-Path -LiteralPath $DataDir -PathType Container) "$DataDir exists" "create $DataDir" {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}
Set-State (Test-DataDirAcl $RuntimeSid $OwnerSid) `
    "$DataDir is open only to SYSTEM, Administrators, $Owner and $AccountName" `
    "limit $DataDir to SYSTEM, Administrators (full control), $Owner and $AccountName (modify)" {
    $sid = Get-RuntimeSid
    Set-Access $DataDir {
        param($acl)
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($rule in @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))) {
            [void]$acl.RemoveAccessRuleSpecific($rule)
        }
        foreach ($rule in Get-DataDirRules $sid $OwnerSid) { $acl.AddAccessRule($rule) }
    }
}
Move-Database
$odd = @(Get-OddChildren)
Set-State ($odd.Count -eq 0) "everything in $DataDir inherits its permissions" `
    "reset the permissions of $($odd.Count) item(s) in $DataDir to inherit" {
    foreach ($item in $odd) {
        $acl = $item.GetAccessControl('Access')
        $acl.SetAccessRuleProtection($false, $false)
        foreach ($rule in @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))) {
            [void]$acl.RemoveAccessRuleSpecific($rule)
        }
        $item.SetAccessControl($acl)
    }
}

# 3. Every Syrion command uses that folder.
if ($SkipEnvironment) {
    Write-Host "  skip    $EnvName (-SkipEnvironment)"
} else {
    $machine = [Environment]::GetEnvironmentVariable($EnvName, 'Machine')
    Set-State ($machine -eq $DataDir) "$EnvName is $DataDir for the whole machine" `
        "set $EnvName=$DataDir for the whole machine" {
        [Environment]::SetEnvironmentVariable($EnvName, $DataDir, 'Machine')
    }
    $userValue = [Environment]::GetEnvironmentVariable($EnvName, 'User')
    if ($userValue -and $userValue -ne $DataDir) {
        Write-Host "  warning your own $EnvName ($userValue) overrides the machine value. Remove it in"
        Write-Host '          Settings > System > About > Advanced system settings > Environment Variables.'
    }
}

# 4. The roots.
$want = @()
foreach ($path in $roots.Private) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) {
        Write-Host "  warning PRIVATE root $path does not exist; skipped"
        continue
    }
    $want += "allow|$path"
    Set-State (Test-Rule $path $RuntimeSid 'Allow') "$AccountName can read $path" `
        "let $AccountName read $path (and everything inside)" {
        $sid = Get-RuntimeSid
        Set-Access $path { param($acl) $acl.AddAccessRule((New-Rule $sid $ReadRights 'Allow')) }
    }
}
foreach ($path in $roots.Restricted) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) {
        Write-Host "  warning RESTRICTED root $path does not exist; skipped"
        continue
    }
    $want += "deny|$path"
    Set-State (Test-Rule $path $RuntimeSid 'Deny') "$AccountName is denied $path" `
        "deny $AccountName any read of $path (and everything inside)" {
        $sid = Get-RuntimeSid
        Set-Access $path { param($acl) $acl.AddAccessRule((New-Rule $sid $ReadRights 'Deny')) }
    }
}
if ($want.Count -eq 0) { Write-Ok 'no roots to grant (add some with `syrion roots add PATH`)' }

# Grants made earlier for roots that are no longer listed.
$wantedPaths = @($want | ForEach-Object { $_.Substring($_.IndexOf('|') + 1) })
foreach ($old in Get-Recorded) {
    $path = $old.Substring($old.IndexOf('|') + 1)
    if ($wantedPaths -contains $path) { continue }
    $stillThere = $null -ne $RuntimeSid -and (Test-Path -LiteralPath $path -PathType Container) -and
        @(Get-ExplicitRules $path | Where-Object { $_.IdentityReference -eq $RuntimeSid }).Count -gt 0
    if (-not $stillThere) { continue }
    if ($Mode -eq 'Verify') { Write-Drift "$path is no longer a root but $AccountName still has an entry there" }
    else { [void](Remove-RuntimeRules $path $RuntimeSid) }
}
Save-Recorded $want

Write-Host ''
switch ($Mode) {
    'Plan' { Write-Host 'Nothing was changed.' }
    'Apply' {
        Write-Host 'Done. Open a new terminal so it sees SYRION_DATA_DIR. Run with -Verify any time to check.'
    }
    'Verify' {
        if ($script:Drift -gt 0) {
            Write-Host "$($script:Drift) difference(s). Run with -Apply to fix them."
            exit 1
        }
        Write-Host 'Everything matches.'
    }
}
exit 0
