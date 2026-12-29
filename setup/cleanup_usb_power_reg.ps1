#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Removes non-standard USB power-management DWORD values previously written by setup_pc.ps1
    under HKLM:\SYSTEM\CurrentControlSet\Enum\{PCI,USB}\*\Device Parameters.
.DESCRIPTION
    Only removes keys where EnhancedPowerManagementEnabled, AllowIdleIrpInD3, and
    SelectiveSuspendEnabled are all REG_DWORD = 0 (matching the exact signature written by
    the older setup_pc.ps1), and only deletes REG_DWORD values among:
      - EnhancedPowerManagementEnabled
      - AllowIdleIrpInD3
      - SelectiveSuspendEnabled
      - DeviceSelectiveSuspended
    Windows default REG_BINARY {0} entries on HID interfaces are never touched.
#>

$ErrorActionPreference = "Continue"
$targetValues = @(
    "EnhancedPowerManagementEnabled",
    "AllowIdleIrpInD3",
    "SelectiveSuspendEnabled",
    "DeviceSelectiveSuspended"
)
$signatureValues = @(
    "EnhancedPowerManagementEnabled",
    "AllowIdleIrpInD3",
    "SelectiveSuspendEnabled"
)

function Get-PollutedKeys {
    $hits = @()
    foreach ($root in @("HKLM:\SYSTEM\CurrentControlSet\Enum\PCI", "HKLM:\SYSTEM\CurrentControlSet\Enum\USB")) {
        if (-not (Test-Path $root)) { continue }
        Get-ChildItem -Path $root -ErrorAction SilentlyContinue | ForEach-Object {
            Get-ChildItem -Path $_.PSPath -ErrorAction SilentlyContinue | ForEach-Object {
                $dp = Join-Path $_.PSPath "Device Parameters"
                if (-not (Test-Path $dp)) { return }
                $k = Get-Item -Path $dp -ErrorAction SilentlyContinue
                if (-not $k) { return }
                $vNames = $k.GetValueNames()
                $isMatch = $true
                foreach ($req in $signatureValues) {
                    if (($vNames -notcontains $req) -or
                        ($k.GetValueKind($req) -ne [Microsoft.Win32.RegistryValueKind]::DWord) -or
                        ($k.GetValue($req) -ne 0)) {
                        $isMatch = $false
                        break
                    }
                }
                if ($isMatch) {
                    $hits += [pscustomobject]@{
                        PSPath = $dp
                        Name   = $k.Name
                        Key    = $k
                    }
                }
            }
        }
    }
    return $hits
}

Write-Host "Scanning HKLM:\SYSTEM\CurrentControlSet\Enum\{PCI,USB}\...\Device Parameters ..." -ForegroundColor Cyan
$hits = @(Get-PollutedKeys)

if ($hits.Count -eq 0) {
    Write-Host "[OK] No matching registry values found. Nothing to remove." -ForegroundColor Green
    exit 0
}

Write-Host "Found $($hits.Count) key(s) to clean up:" -ForegroundColor Yellow
foreach ($h in $hits) {
    $vNames = $h.Key.GetValueNames()
    $removed = @()
    foreach ($n in $targetValues) {
        if (($vNames -contains $n) -and ($h.Key.GetValueKind($n) -eq [Microsoft.Win32.RegistryValueKind]::DWord)) {
            try {
                Remove-ItemProperty -Path $h.PSPath -Name $n -ErrorAction Stop
                $removed += $n
            } catch {
                Write-Host "  [WARN] Failed to remove $n from $($h.Name): $($_.Exception.Message)" -ForegroundColor Yellow
            }
        }
    }
    if ($removed.Count -gt 0) {
        Write-Host "  [REMOVED] $($h.Name)" -ForegroundColor Green
        Write-Host "            -> $($removed -join ', ')" -ForegroundColor DarkGreen
    }
}

Write-Host ""
Write-Host "Verifying remaining matches..." -ForegroundColor Cyan
$remaining = @(Get-PollutedKeys)
if ($remaining.Count -eq 0) {
    Write-Host "[OK] Cleanup complete. 0 matching keys remain." -ForegroundColor Green
    Write-Host "Please reboot the PC (and briefly unplug power if USB ports stay unresponsive) to apply cleanly." -ForegroundColor Cyan
} else {
    Write-Host "[WARN] $($remaining.Count) key(s) still remain:" -ForegroundColor Yellow
    foreach ($r in $remaining) {
        Write-Host "  - $($r.Name)" -ForegroundColor Yellow
    }
    exit 1
}
