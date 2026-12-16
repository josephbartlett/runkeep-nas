"""Synthetic callbacks test the Windows operator example without a device."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from runkeep_nas.staging import make_directory

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "Invoke-SupervisedRead.ps1"
LAB = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$example = $env:READ_EXAMPLE
$base = $env:READ_JOURNALS
$stage = $env:READ_STAGE
$record = 'a' * 32
function Confirm-ReadLab([bool]$Ok, [string]$Problem) {
    if (!$Ok) { throw $Problem }
}
function Test-ReadLab([string]$Case, [string]$Expected, [int]$Locks, [bool]$Returns) {
    $journal = Join-Path $base ($Case + '.jsonl')
    $simulation = @{ phase='locked'; release=0; reads=0; starts=0 }
    $ids = @($record)
    if ($Case -eq 'batch') { $ids += @('b','c','d','e') | ForEach-Object { $_ * 32 } }
    $options = @{
        Journal=$journal
        StagingRoot=$stage
        RecordId=$ids
        State={
            if ($Case -eq 'bad-start') {return 'unknown'}
            if ($Case -eq 'bad-mount' -and $simulation.phase -eq 'mounted-verified') {return 'wrong-vault'}
            if ($Case -eq 'retry-status' -and $simulation.release -eq 1) {throw 'status unavailable'}
            $simulation.phase
        }
        Unlock={
            $simulation.starts++
            $simulation.phase='mounted-verified'
            if ($Case -eq 'interrupted-open') {throw 'simulated open interruption'}
        }
        Read={
            param($Id, $Location)
            if (($Id -join ',') -cne ($ids -join ',') -or $Location -cne $stage) {throw 'Wrong selection'}
            $Id[0]='changed inside callback'
            $simulation.reads++
            if ($Case -eq 'lost-stage') {
                $null = Get-Item -LiteralPath (Join-Path $base 'absent-directory') -ErrorAction Stop
            }
            if ($Case -eq 'failed-read') {throw 'must not record this sensitive exception body'}
            'serialized-result'
        }
        Lock={
            $simulation.release++
            if ($Case -eq 'failed-lock') {throw 'cannot lock'}
            $simulation.phase='locked'
            if ($Case -eq 'lost-reply') {throw 'reply lost'}
        }
    }
    $success=$false
    try { $data = & $example @options; $success=$true }
    catch { if ($Returns) {throw} }
    Confirm-ReadLab ($success -eq $Returns) "Incorrect return status for $Case"
    if ($success) { Confirm-ReadLab ($data -ceq 'serialized-result') 'Unexpected result' }
    $acl = Get-Acl -LiteralPath $journal
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    $account = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    Confirm-ReadLab ($acl.AreAccessRulesProtected -and $owner -eq $account) 'Journal needs an explicit owner and protected permissions'
    $rows=@(Get-Content -LiteralPath $journal | ForEach-Object { $_ | ConvertFrom-Json })
    $events=(@($rows | ForEach-Object { $_.event }) -join ',')
    Confirm-ReadLab ($events -ceq $Expected) "Unexpected journal for $Case. Got $events"
    Confirm-ReadLab ($simulation.release -eq $Locks) "Unexpected lock attempts for $Case"
    foreach($row in $rows) {
        Confirm-ReadLab (($row.record_ids -join ',') -ceq ($ids -join ',') -and $row.PSObject.Properties.Name.Count -eq 3) 'Unexpected journal fields'
    }
    if ($Case -in 'bad-start','bad-mount','interrupted-open') {
        Confirm-ReadLab ($simulation.reads -eq 0) 'Read before mount verification'
    }
    $prior = $simulation.starts
    $refused=$false
    try { $null = & $example @options } catch { $refused=$true }
    Confirm-ReadLab ($refused -and $simulation.starts -eq $prior) 'Journal reuse allowed'
}
$start = 'locked-before'
$mounted = "$start,mounted-verified"
$good = "$mounted,locked-after,read-returned"
Test-ReadLab 'ok' $good 1 $true
Test-ReadLab 'batch' $good 1 $true
Test-ReadLab 'bad-start' '' 0 $false
Test-ReadLab 'bad-mount' "$start,locked-after,read-interrupted" 1 $false
Test-ReadLab 'interrupted-open' "$start,locked-after,read-interrupted" 1 $false
Test-ReadLab 'failed-read' "$mounted,locked-after,read-interrupted" 1 $false
Test-ReadLab 'lost-stage' "$mounted,locked-after,read-interrupted" 1 $false
Test-ReadLab 'failed-lock' "$mounted,lock-unconfirmed" 3 $false
Test-ReadLab 'lost-reply' $good 1 $true
Test-ReadLab 'retry-status' $good 2 $true
$unsafe = Join-Path (Split-Path -Parent $base) 'insecure.jsonl'
$attempts = @{ opened=0 }
$refused = $false
try {
    $null=& $example -Journal $unsafe -StagingRoot $stage -RecordId $record -State {'locked'} -Unlock {$attempts.opened++} -Read {} -Lock {}
} catch { $refused=$true }
Confirm-ReadLab ($refused -and !$attempts.opened -and !(Test-Path -LiteralPath $unsafe)) 'Journal privacy check failed'
$inside = Join-Path $stage 'inside.jsonl'
$refused=$false
try {
    $null=& $example -Journal $inside -StagingRoot $stage -RecordId $record -State {'locked'} -Unlock {$attempts.opened++} -Read {} -Lock {}
} catch { $refused=$true }
Confirm-ReadLab ($refused -and !$attempts.opened -and !(Test-Path -LiteralPath $inside)) 'Nested journal allowed'
foreach ($case in 'duplicate','truncated') {
    $bad = Join-Path $base ($case + '.jsonl')
    $invalid = @($record, $record)
    if ($case -eq 'truncated') { $invalid = @('abc') }
    $refused=$false
    try {
        $null=& $example -Journal $bad -StagingRoot $stage -RecordId $invalid -State {'locked'} -Unlock {$attempts.opened++} -Read {} -Lock {}
    } catch { $refused=$true }
    Confirm-ReadLab ($refused -and !$attempts.opened -and !(Test-Path -LiteralPath $bad)) 'Invalid selection allowed'
}
"""


@unittest.skipUnless(os.name == "nt" and shutil.which("pwsh"), "Requires Windows PowerShell 7")
class SupervisorTests(unittest.TestCase):
    def test_preserve_lock_result_independently_of_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            journal = root / "receipts"
            make_directory(journal)
            stage = root / "stage"
            make_directory(stage)
            env = dict(
                os.environ,
                READ_EXAMPLE=str(SCRIPT),
                READ_JOURNALS=str(journal),
                READ_STAGE=str(stage),
            )
            process = subprocess.run(
                ["pwsh", "-NoLogo", "-NonInteractive", "-NoProfile", "-Command", LAB],
                env=env,
                cwd=root,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(len(list(journal.iterdir())), 10)
            for path in journal.iterdir():
                self.assertNotIn(b"sensitive", path.read_bytes())
