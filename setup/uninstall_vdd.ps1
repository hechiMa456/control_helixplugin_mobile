#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Virtual Display Driver (Root\MttVDD) と設定フォルダを完全にアンインストールします。
#>

$ErrorActionPreference = "Continue"

Write-Host "[VDD] Removing Virtual Display Driver devices..." -ForegroundColor Cyan
$devices = Get-PnpDevice -ErrorAction SilentlyContinue |
    Where-Object { $_.InstanceId -like "ROOT\MTTVDD*" -or $_.FriendlyName -like "*Virtual Display*" }

foreach ($dev in $devices) {
    Write-Host "  Removing device: $($dev.FriendlyName) ($($dev.InstanceId))"
    & pnputil.exe /remove-device "$($dev.InstanceId)"
}

Write-Host "[VDD] Removing OEM driver package(s) for MttVDD..." -ForegroundColor Cyan
$drivers = & pnputil.exe /enum-drivers
$currentOem = $null
foreach ($line in $drivers) {
    if ($line -match ":\s*(oem\d+\.inf)\s*$") {
        $currentOem = $Matches[1]
    } elseif ($currentOem -and $line -match "mttvdd\.inf") {
        Write-Host "  Deleting driver package: $currentOem"
        & pnputil.exe /delete-driver $currentOem /uninstall /force
        $currentOem = $null
    }
}

$cfgDir = "C:\VirtualDisplayDriver"
if (Test-Path $cfgDir) {
    Write-Host "[VDD] Removing $cfgDir..." -ForegroundColor Cyan
    Remove-Item -Path $cfgDir -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "[OK] Virtual Display Driver uninstall complete." -ForegroundColor Green
