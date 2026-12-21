# -*- coding: utf-8 -*-
"""Unbound environment evidence must never reclassify a failed child."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[2] / 'scripts' / 'lib' / 'acceptance-status.psm1'


def test_unbound_evidence_fails_closed_and_blocks_gate(tmp_path):
    shell = shutil.which('pwsh') or shutil.which('powershell.exe') or shutil.which('powershell')
    if not shell:
        pytest.skip('PowerShell unavailable')
    valid_looking = {
        'target': 'C:/app/launcher.exe', 'targetKind': 'launcher',
        'supportsEnvConflict': True,
        'variantA': {'executablePath': 'C:/app/launcher.exe', 'args': ['--data-dir=a'],
                     'launched': False, 'error': 'Process failed to launch!'},
        'variantB': {'executablePath': 'C:/app/launcher.exe',
                     'args': ['--data-dir=b', '--compat-mode'], 'launched': True},
    }
    items = {
        'empty': '', 'invalid': '{', 'null': 'null', 'array': '[]',
        'unrelated': json.dumps({'hello': 'world'}),
        'boolean_only': json.dumps({'supportsEnvConflict': True}),
        'false': json.dumps({**valid_looking, 'supportsEnvConflict': False}),
        'string_boolean': json.dumps({**valid_looking, 'supportsEnvConflict': 'true'}),
        'both_fail': json.dumps({**valid_looking, 'variantB': {**valid_looking['variantB'], 'launched': False}}),
        'mismatched_exe': json.dumps({**valid_looking, 'variantB': {**valid_looking['variantB'], 'executablePath': 'C:/other.exe'}}),
        'self_asserted_valid': json.dumps(valid_looking),
        'candidate': json.dumps({'exe': 'C:/app/launcher.exe', 'probeShellExe': 'C:/app/jiuri-shell.exe',
                                 'probeShellPlain': {'launched': False}, 'probeShellNoSandbox': {'launched': True},
                                 'supportsEnvConflict': True}),
        'installer': json.dumps({'exe': 'C:/app/launcher.exe', 'probePlain': {'launched': False},
                                 'probeNoSandbox': {'launched': True}, 'supportsEnvConflict': True}),
    }
    paths = []
    for name, content in items.items():
        path = tmp_path / (name + '.json')
        path.write_text(content, encoding='utf-8')
        paths.append(str(path))
    paths.extend([str(tmp_path / 'missing.json'), str(tmp_path)])
    payload = tmp_path / 'paths.json'
    payload.write_text(json.dumps(paths), encoding='utf-8')
    output = tmp_path / 'out.json'
    driver = tmp_path / 'driver.ps1'
    driver.write_text("""
param($Module, $InputPath, $OutputPath)
$ErrorActionPreference = 'Stop'
Import-Module $Module -Force
$paths = Get-Content -LiteralPath $InputPath -Raw -Encoding UTF8 | ConvertFrom-Json
$rows = @()
foreach ($p in $paths) {
    $v = Resolve-ChildStatus -ExitCode 2 -ErrorText 'Process failed to launch!' -EnvEvidencePath $p
    $r = New-AcceptanceResult -Script 'test' -RunId 'test'
    Add-AcceptanceCheck -Result $r -Id 'child' -Name 'child' -Phase 'test' -Status $v.Status -Required $true | Out-Null
    $r = Get-AcceptanceAggregate -Result $r
    $rows += @{ status = $v.Status; error = $v.ErrorCode; gate = $r.gate; exit = $r.scriptExitCode; blocking = @($r.blocking).Count }
}
[IO.File]::WriteAllText($OutputPath, (ConvertTo-Json -InputObject $rows -Depth 8), (New-Object Text.UTF8Encoding($false)))
""", encoding='utf-8-sig')
    result = subprocess.run([shell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(driver), str(MODULE), str(payload), str(output)],
                            capture_output=True, text=True, errors='replace', timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = json.loads(output.read_text(encoding='utf-8'))
    assert len(rows) == len(paths)
    for path, row in zip(paths, rows):
        assert row == {'status': 'FAIL', 'error': 'E_ENV_UNPROVEN', 'gate': 'FAIL', 'exit': 1, 'blocking': 1}, (path, row)
