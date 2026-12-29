#Requires -RunAsAdministrator
<#
.SYNOPSIS
    setup_pc.ps1 で変更した OS 設定（電源・サービス・デバイス・VBS・Update・Defender・UI 等）を標準状態へ戻します。
.NOTES
    削除済み UWP アプリやアンインストール済みアプリの再導入は行いません。
#>

$ErrorActionPreference = "Continue"

Write-Host "=== EffectSystem PC 設定のロールバックを開始します ===" -ForegroundColor Yellow

# 1. 無効化した Wi-Fi / Bluetooth / オンボード・HDMI 音声デバイスを再有効化（汎用検出）
$devTargets = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object {
    $_.Status -ne "OK" -and (
        ($_.Class -eq "Net" -and $_.FriendlyName -match "Wi-Fi|Wireless|802\.11") -or
        ($_.Class -eq "Bluetooth") -or
        ($_.Class -eq "MEDIA" -and $_.FriendlyName -match "High Definition Audio|HD Audio Driver for Display Audio|Display Audio")
    )
}
foreach ($d in $devTargets) {
    Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "  [RESTORED] デバイス有効化: $($d.FriendlyName)" -ForegroundColor Green
}

# 2. 電源プラン・休止状態・高速スタートアップ復元
powercfg /setactive 381b4222-f694-41f0-9685-ff5bb260df2e
powercfg /h on
Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power" -Name "HiberbootEnabled" -Value 1 -ErrorAction SilentlyContinue

# 2.5. 旧 setup_pc.ps1 が PCI/USB Device Parameters に書き込んだ省電力レジストリ値を削除
$usbPowerValues = @("EnhancedPowerManagementEnabled", "AllowIdleIrpInD3", "SelectiveSuspendEnabled", "DeviceSelectiveSuspended")
Get-ChildItem "HKLM:\SYSTEM\CurrentControlSet\Enum\PCI", "HKLM:\SYSTEM\CurrentControlSet\Enum\USB" -ErrorAction SilentlyContinue | ForEach-Object {
    Get-ChildItem $_.PSPath -ErrorAction SilentlyContinue | ForEach-Object {
        $dp = Join-Path $_.PSPath "Device Parameters"
        if (-not (Test-Path $dp)) { return }
        $k = Get-Item $dp -ErrorAction SilentlyContinue
        if (-not $k) { return }
        $vNames = $k.GetValueNames()
        $allMatch = $true
        foreach ($req in @("EnhancedPowerManagementEnabled", "AllowIdleIrpInD3", "SelectiveSuspendEnabled")) {
            if (($vNames -notcontains $req) -or
                ($k.GetValueKind($req) -ne [Microsoft.Win32.RegistryValueKind]::DWord) -or
                ($k.GetValue($req) -ne 0)) {
                $allMatch = $false
                break
            }
        }
        if ($allMatch) {
            $removed = @()
            foreach ($n in $usbPowerValues) {
                if (($vNames -contains $n) -and ($k.GetValueKind($n) -eq [Microsoft.Win32.RegistryValueKind]::DWord)) {
                    Remove-ItemProperty -Path $dp -Name $n -ErrorAction SilentlyContinue
                    $removed += $n
                }
            }
            if ($removed.Count -gt 0) {
                Write-Host "  [REMOVED] $($k.Name) -> $($removed -join ', ')" -ForegroundColor Green
            }
        }
    }
}

# 3. VBS / BCD 復元
Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard" -Name "EnableVirtualizationBasedSecurity" -Value 1 -ErrorAction SilentlyContinue
Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity" -Name "Enabled" -Value 1 -ErrorAction SilentlyContinue
bcdedit /set hypervisorlaunchtype auto
bcdedit /deletevalue disabledynamictick 2>$null

# 4. MMCSS & IFEO 復元
Set-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile" -Name "SystemResponsiveness" -Value 20 -ErrorAction SilentlyContinue
Set-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile" -Name "NetworkThrottlingIndex" -Value 10 -ErrorAction SilentlyContinue
Set-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Pro Audio" -Name "Priority" -Value 1 -ErrorAction SilentlyContinue
Set-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Pro Audio" -Name "SFIO Priority" -Value "Normal" -ErrorAction SilentlyContinue

foreach ($exe in @("Helix Stadium Native (x64).exe", "Helix Native (x64).exe")) {
    Remove-Item "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\$exe" -Recurse -Force -ErrorAction SilentlyContinue
}

# 5. サービス復元
$autoSvcs = @("WSearch", "SysMain", "DiagTrack", "Spooler", "DusmSvc", "WlanSvc")
foreach ($s in $autoSvcs) {
    Set-Service -Name $s -StartupType Automatic -ErrorAction SilentlyContinue
    Start-Service -Name $s -ErrorAction SilentlyContinue
}
$manualSvcs = @("bthserv", "wuauserv", "UsoSvc", "MapsBroker", "WbioSrvc", "XblAuthManager", "XblGameSave", "XboxGipSvc", "XboxNetApiSvc")
foreach ($s in $manualSvcs) {
    Set-Service -Name $s -StartupType Manual -ErrorAction SilentlyContinue
}

# 6. Windows Update / Defender / Edge / UI ポリシー復元
Remove-Item "HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item "HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender" -Recurse -Force -ErrorAction SilentlyContinue
Remove-ItemProperty "HKLM:\SOFTWARE\Policies\Microsoft\Edge" -Name "StartupBoostEnabled" -ErrorAction SilentlyContinue
Remove-ItemProperty "HKLM:\SOFTWARE\Policies\Microsoft\Edge" -Name "BackgroundModeEnabled" -ErrorAction SilentlyContinue
Remove-ItemProperty "HKLM:\SOFTWARE\Policies\Microsoft\Windows\AppPrivacy" -Name "LetAppsRunInBackground" -ErrorAction SilentlyContinue
Remove-ItemProperty "HKLM:\SOFTWARE\Policies\Microsoft\Windows\GameDVR" -Name "AllowGameDVR" -ErrorAction SilentlyContinue

Set-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize" -Name "EnableTransparency" -Value 1 -ErrorAction SilentlyContinue
Set-ItemProperty "HKCU:\System\GameConfigStore" -Name "GameDVR_Enabled" -Value 1 -ErrorAction SilentlyContinue
Set-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications" -Name "GlobalUserDisabled" -Value 0 -ErrorAction SilentlyContinue

Set-MpPreference -DisableRealtimeMonitoring $false -DisableBehaviorMonitoring $false -DisableIOAVProtection $false -DisableScriptScanning $false -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "=== ロールバックが完了しました。PC を再起動して反映してください。 ===" -ForegroundColor Green
