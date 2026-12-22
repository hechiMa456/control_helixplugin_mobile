#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Windows Update を一時的に再有効化し、設定画面を開きます。
#>

$ErrorActionPreference = "Continue"

Write-Host "=== Windows Update を再有効化しています ===" -ForegroundColor Cyan

$wuPolicy = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate"
if (Test-Path $wuPolicy) {
    Remove-Item -Path $wuPolicy -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "  [OK] Windows Update ポリシー制限を削除しました。" -ForegroundColor Green
}

$svcConfig = @(
    @{ Name = "UsoSvc";           Type = "Automatic"; Start = $true  },
    @{ Name = "wuauserv";         Type = "Manual";    Start = $true  },
    @{ Name = "BITS";             Type = "Manual";    Start = $true  },
    @{ Name = "CryptSvc";         Type = "Automatic"; Start = $true  },
    @{ Name = "TrustedInstaller"; Type = "Manual";    Start = $false },
    @{ Name = "WaaSMedicSvc";     Type = "Manual";    Start = $false }
)

foreach ($item in $svcConfig) {
    $s = Get-Service -Name $item.Name -ErrorAction SilentlyContinue
    if ($s) {
        Set-Service -Name $item.Name -StartupType $item.Type -ErrorAction SilentlyContinue
        if ($item.Start) {
            Start-Service -Name $item.Name -ErrorAction SilentlyContinue
        }
        Write-Host "  [OK] サービス復元: $($item.Name) ($($item.Type))" -ForegroundColor Green
    }
}

Enable-ScheduledTask -TaskPath "\Microsoft\Windows\WindowsUpdate\" -TaskName "Scheduled Start" -ErrorAction SilentlyContinue | Out-Null

Write-Host ""
Get-Service -Name UsoSvc, wuauserv, BITS, CryptSvc, TrustedInstaller -ErrorAction SilentlyContinue |
    Select-Object Name, Status, StartType | Format-Table -AutoSize

Write-Host "=== 完了！Windows Update 設定画面を開きます ===" -ForegroundColor Green
Start-Process "ms-settings:windowsupdate"
