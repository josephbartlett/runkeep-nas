# PowerShell 7 on Windows. The operator supplies the trusted, device-specific
# actions. Never construct these callbacks from a recording or a receipt.
# Use a new journal path in an existing private folder outside staging.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Journal,
    [Parameter(Mandatory)][string]$StagingRoot,
    [Parameter(Mandatory)][ValidateCount(1,32)][string[]]$RecordId,
    [Parameter(Mandatory)][scriptblock]$State,
    [Parameter(Mandatory)][scriptblock]$Unlock,
    [Parameter(Mandatory)][scriptblock]$Read,
    [Parameter(Mandatory)][scriptblock]$Lock
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (!$IsWindows) { throw 'This example requires Windows and PowerShell 7.' }
if (@($RecordId | Where-Object { $_ -cnotmatch '\A[0-9a-f]{32}\z' }).Count -ne 0 -or
    @($RecordId | Sort-Object -Unique).Count -ne $RecordId.Count) {
    throw 'Use distinct, complete record IDs from a trusted selection.'
}

function Confirm-RunkeepReadAccess([string]$Path) {
    $acl = Get-Acl -LiteralPath $Path
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $type = [Security.Principal.SecurityIdentifier]
    $ids = @($acl.Access | ForEach-Object {
        if ($_.AccessControlType -ne 'Allow' -or $_.FileSystemRights -ne 'FullControl' -or
            $_.PropagationFlags -ne 'None') { throw 'Unexpected private access rule.' }
        $_.IdentityReference.Translate($type).Value
    })
    if ($acl.GetOwner($type).Value -ne $sid -or $ids.Count -ne 2 -or
        $sid -notin $ids -or 'S-1-5-18' -notin $ids) {
        throw 'Use a location readable only by this account and SYSTEM.'
    }
}

function Get-RunkeepReadState {
    $reply = @(& $State)
    if ($reply.Count -ne 1 -or $reply[0] -isnot [string] -or
        $reply[0] -cnotin @('locked', 'mounted-verified')) {
        throw 'Unrecognized appliance state.'
    }
    return $reply[0]
}

function Write-RunkeepReadEvent([string]$Event) {
    $row = [ordered]@{
        record_ids = $RecordId
        event = $Event
        utc = [DateTime]::UtcNow.ToString('o')
    }
    $line = ($row | ConvertTo-Json -Compress) + [Environment]::NewLine
    $data = [Text.Encoding]::UTF8.GetBytes($line)
    $stream.Write($data, 0, $data.Length)
    $stream.Flush($true)
}

if ($Journal -cnotmatch '^[A-Za-z]:\\' -or $Journal -match '(^|\\)\.\.?(\\|$)' -or
    [IO.Path]::GetFullPath($Journal) -cne $Journal -or
    [IO.Path]::GetFileName($Journal) -cnotmatch '^[A-Za-z0-9_-]+\.jsonl$') {
    throw 'Choose a new absolute local journal path ending in .jsonl.'
}
if ($StagingRoot -cnotmatch '^[A-Za-z]:\\' -or [IO.Path]::GetFullPath($StagingRoot) -cne $StagingRoot -or
    $Journal.StartsWith($StagingRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Choose a separate local staging root outside the journal location.'
}
foreach ($root in @([IO.Path]::GetDirectoryName($Journal), $StagingRoot)) {
    $folder = [IO.DirectoryInfo]::new($root)
    while ($null -ne $folder) {
        if (!$folder.Exists -or ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Expected existing local directories without redirects.'
        }
        $folder = $folder.Parent
    }
    Confirm-RunkeepReadAccess $root
}
# CreateNew refuses any prior journal. Keep the same handle across the entire
# operation. Relocking must never depend on opening or inspecting the recovery.
# An elevated token can default to the Administrators group as owner.
# Create the journal with the user's SID and a protected ACL from the outset.
$user = [Security.Principal.WindowsIdentity]::GetCurrent().User
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$security = [Security.AccessControl.FileSecurity]::new()
$security.SetOwner($user)
$security.SetAccessRuleProtection($true, $false)
foreach ($principal in @($user, $system)) {
    $security.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        $principal, 'FullControl', 'Allow'))
}
$stream = [IO.FileSystemAclExtensions]::Create(
    [IO.FileInfo]::new($Journal), 'CreateNew', 'Write', 'Read', 4096, 'None', $security)
try {
    Confirm-RunkeepReadAccess $Journal
    if (!(Get-Acl -LiteralPath $Journal).AreAccessRulesProtected) {
        throw 'Journal permissions must be protected from inheritance.'
    }
    if ((Get-RunkeepReadState) -cne 'locked') { throw 'Expected a locked start.' }
    Write-RunkeepReadEvent 'locked-before'
    $completed = $false
    try {
        $null = & $Unlock
        if ((Get-RunkeepReadState) -cne 'mounted-verified') { throw 'Mount not verified.' }
        Write-RunkeepReadEvent 'mounted-verified'
        $result = & $Read ($RecordId.Clone()) $StagingRoot
        $completed = $true
    } finally {
        $confirmed = $false
        foreach ($attempt in 1..3) {
            try { $null = & $Lock } catch { } # Only the fresh status can confirm the lock.
            try {
                if ((Get-RunkeepReadState) -ceq 'locked') {
                    $confirmed = $true
                    break
                }
            } catch { } # Retry the lock if status is unavailable.
        }
        if (!$confirmed) {
            Write-RunkeepReadEvent 'lock-unconfirmed'
            throw 'Final lock unconfirmed. Check the appliance immediately.'
        }
        Write-RunkeepReadEvent 'locked-after'
        if ($completed) { Write-RunkeepReadEvent 'read-returned' }
        else { Write-RunkeepReadEvent 'read-interrupted' }
    }
    $result
} finally {
    $stream.Dispose()
}
