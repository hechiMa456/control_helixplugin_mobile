#Requires -RunAsAdministrator
<#
.SYNOPSIS
    ControlGUI / Helix Stadium Native (SAVIHost) 向け 一発環境構築スクリプト（他PC対応・汎用版）
.DESCRIPTION
    対話メニュー（または引数）で以下を一括実行します:
      - 標準セットアップ (standard):
          1. Git / Python 3.12 / loopMIDI を winget で確認・導入（loopMIDI の PYtoHSN ポート設定含む）
          2. pip install -r requirements.txt
          3. Windows ファイアウォール TCP 8080 受信許可（冪等）
          4. タスクスケジューラ \EffectSystem に自動起動登録（実行場所の EffectSystem.bat）
          5. 安全な低レイテンシ最適化（電源プラン、Core Parking/USB/PCIe省電力OFF、MMCSS、IFEO、GameDVR/UI軽量化、Defender除外）
      - 完全オフライン専用機向け最適化 (offline):
          上記に加えて Wi-Fi/BT/オンボード音声無効化、不要サービス停止、Windows Update 停止、
          Edge 常駐停止、テレメトリタスク停止、VBS/HVCI/BCD 無効化、Defender リアルタイム保護停止、
          不要 UWP アプリ削除（安全ガード付き）を適用します。
      - 仮想ディスプレイドライバ (VDD):
          skip / 1440x1920 / 1440x2160 から選択可能（setup_vdd.ps1 を呼び出し）。
#>

[CmdletBinding()]
param(
    [ValidateSet("prompt", "standard", "offline")]
    [string]$Mode = "prompt",

    [ValidateSet("prompt", "skip", "1440x1920", "1440x2160")]
    [string]$VddMode = "prompt",

    [int]$WebPort = 8080,
    [string]$TaskName = "EffectSystem",
    [switch]$SkipApps,
    [switch]$SkipAutoStart,
    [switch]$SkipUwpRemove
)

$ErrorActionPreference = "Continue"

$SetupDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = Split-Path -Parent $SetupDir
$LogDir = Join-Path $SetupDir "logs"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$LogFile = Join-Path $LogDir "setup_$Timestamp.log"
Start-Transcript -Path $LogFile -Force | Out-Null

function Write-Section([string]$Title) {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  $Title" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
}

function Set-RegValue {
    param(
        [string]$Path,
        [string]$Name,
        $Value,
        [string]$Type = "DWord"
    )
    try {
        if (-not (Test-Path $Path)) {
            New-Item -Path $Path -Force | Out-Null
        }
        New-ItemProperty -Path $Path -Name $Name -Value $Value -PropertyType $Type -Force | Out-Null
        Write-Host "  [OK] $Path -> $Name = $Value" -ForegroundColor Green
    } catch {
        Write-Host "  [WARN] $Path -> $Name failed: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

function Refresh-ProcessPath {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = ($machinePath, $userPath | Where-Object { $_ }) -join ";"
}

function Install-WingetPackage {
    param(
        [string]$Id,
        [string]$DisplayName
    )
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host "  [WARN] winget が見つかりません。$DisplayName を手動インストールしてください。" -ForegroundColor Yellow
        return $false
    }
    Write-Host "  winget で導入中: $DisplayName ($Id) ..." -ForegroundColor Cyan
    & winget install --id $Id -e --source winget --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -eq 0) {
        Refresh-ProcessPath
        Write-Host "  [OK] $DisplayName を導入しました。" -ForegroundColor Green
        return $true
    }
    Write-Host "  [WARN] $DisplayName の winget 導入がコード $LASTEXITCODE で終了しました（導入済み・環境差異の可能性）。" -ForegroundColor Yellow
    return $false
}

function Find-PythonExe {
    $candidates = @()
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") {
        $candidates += $cmd.Source
    }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $found = (& py -3.12 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($found -and (Test-Path $found)) {
                $candidates += $found.Trim()
            }
        } catch {}
    }
    $candidates += @(
        "$env:LocalAppData\Programs\Python\Python312\python.exe",
        "$env:ProgramFiles\Python312\python.exe",
        "$env:LocalAppData\Programs\Python\Python313\python.exe"
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) {
            return $p
        }
    }
    return $null
}

try {
    Write-Host "=== EffectSystem / ControlGUI 一発セットアップ ===" -ForegroundColor Magenta
    Write-Host "リポジトリ配置: $RepoDir"
    Write-Host "ログ出力先:     $LogFile"

    # ------------------------------------------------------------
    # 0. 対話メニュー
    # ------------------------------------------------------------
    if ($Mode -eq "prompt") {
        Write-Host ""
        Write-Host "セットアップモードを選択してください:" -ForegroundColor White
        Write-Host "  [1] 標準セットアップ（推奨: 依存関係・Firewall・自動起動・安全な低レイテンシ最適化）"
        Write-Host "  [2] 完全オフライン専用機向け（上記 + Wi-Fi/BT・WU・Defender・VBS・不要サービス/UWP停止）"
        $selMode = Read-Host "選択 [1/2] (Enter=1)"
        if ($selMode -eq "2") {
            $Mode = "offline"
        } else {
            $Mode = "standard"
        }
    }

    if ($VddMode -eq "prompt") {
        Write-Host ""
        Write-Host "仮想ディスプレイドライバ（VDD / ヘッドレス縦長化）の設定を選択してください:" -ForegroundColor White
        Write-Host "  [1] スキップ（物理モニター運用 / 既に導入済み）"
        Write-Host "  [2] 導入・更新: 1440x1920 @ 60Hz（推奨・縦長）"
        Write-Host "  [3] 導入・更新: 1440x2160 @ 60Hz（さらに縦長）"
        $selVdd = Read-Host "選択 [1/2/3] (Enter=1)"
        switch ($selVdd) {
            "2" { $VddMode = "1440x1920" }
            "3" { $VddMode = "1440x2160" }
            default { $VddMode = "skip" }
        }
    }

    Write-Host ""
    Write-Host "実行内容: Mode=$Mode / VDD=$VddMode / Port=$WebPort / Task=$TaskName" -ForegroundColor Cyan

    # ------------------------------------------------------------
    # 1. システムの復元ポイント作成（安全網）
    # ------------------------------------------------------------
    Write-Section "1. システムの復元ポイント作成"
    try {
        Enable-ComputerRestore -Drive "C:\" -ErrorAction SilentlyContinue
        Checkpoint-Computer -Description "Before_EffectSystem_Setup" -RestorePointType "MODIFY_SETTINGS" -ErrorAction Stop
        Write-Host "  [OK] 復元ポイントを作成しました。" -ForegroundColor Green
    } catch {
        Write-Host "  [INFO] 復元ポイントの作成をスキップ: $($_.Exception.Message)" -ForegroundColor Yellow
    }

    # ------------------------------------------------------------
    # 2. 必須アプリ確認・導入（Git / Python 3.12 / loopMIDI）
    # ------------------------------------------------------------
    Write-Section "2. 必須アプリ確認・導入（Git / Python / loopMIDI）"

    if (-not $SkipApps) {
        if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
            Install-WingetPackage -Id "Git.Git" -DisplayName "Git for Windows" | Out-Null
        } else {
            Write-Host "  [OK] Git は導入済みです: $((Get-Command git).Source)" -ForegroundColor Green
        }

        $pythonExe = Find-PythonExe
        if (-not $pythonExe) {
            Install-WingetPackage -Id "Python.Python.3.12" -DisplayName "Python 3.12" | Out-Null
            $pythonExe = Find-PythonExe
        }
        if ($pythonExe) {
            Write-Host "  [OK] Python: $pythonExe" -ForegroundColor Green
        } else {
            Write-Host "  [WARN] Python 3.12 が見つかりませんでした。手動導入後に再実行してください。" -ForegroundColor Yellow
        }

        $loopMidiPath = "C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe"
        if (-not (Test-Path $loopMidiPath)) {
            Install-WingetPackage -Id "TobiasErichsen.loopMIDI" -DisplayName "loopMIDI" | Out-Null
        } else {
            Write-Host "  [OK] loopMIDI は導入済みです: $loopMidiPath" -ForegroundColor Green
        }
    } else {
        $pythonExe = Find-PythonExe
        Write-Host "  [SKIP] -SkipApps 指定のためアプリ導入をスキップしました。" -ForegroundColor DarkGray
    }

    # loopMIDI の最小化起動と PYtoHSN ポートを事前登録
    $loopMidiReg = "HKCU:\Software\Tobias Erichsen\loopMIDI"
    $loopMidiPortsReg = "$loopMidiReg\Ports"
    Set-RegValue -Path $loopMidiReg -Name "StartMinimized" -Value 1 -Type "DWord"
    Set-RegValue -Path $loopMidiPortsReg -Name "PYtoHSN" -Value 1 -Type "DWord"

    # ------------------------------------------------------------
    # 3. Python 依存パッケージ導入 (pip install -r requirements.txt)
    # ------------------------------------------------------------
    Write-Section "3. Python 依存パッケージ導入"
    $reqPath = Join-Path $RepoDir "requirements.txt"
    if ($pythonExe -and (Test-Path $reqPath)) {
        Write-Host "  実行中: $pythonExe -m pip install -r $reqPath"
        & $pythonExe -m pip install --upgrade pip --disable-pip-version-check
        & $pythonExe -m pip install -r $reqPath --disable-pip-version-check
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  [OK] Python 依存パッケージの導入が完了しました。" -ForegroundColor Green
        } else {
            Write-Host "  [WARN] pip install がコード $LASTEXITCODE で終了しました。" -ForegroundColor Yellow
        }
    } else {
        Write-Host "  [WARN] Python または requirements.txt が見つからないためスキップしました。" -ForegroundColor Yellow
    }

    # ------------------------------------------------------------
    # 4. Windows ファイアウォール受信許可 (TCP WebPort)
    # ------------------------------------------------------------
    Write-Section "4. ファイアウォール設定（TCP $WebPort 受信許可）"
    $ruleName = "EffectSystem WebServer TCP $WebPort"
    $existingRule = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if (-not $existingRule) {
        New-NetFirewallRule `
            -DisplayName $ruleName `
            -Direction Inbound `
            -Action Allow `
            -Protocol TCP `
            -LocalPort $WebPort `
            -Profile Any `
            -ErrorAction SilentlyContinue | Out-Null
        Write-Host "  [OK] 受信許可ルールを追加しました: $ruleName" -ForegroundColor Green
    } else {
        Set-NetFirewallRule -DisplayName $ruleName -Enabled True -Action Allow -ErrorAction SilentlyContinue | Out-Null
        Write-Host "  [OK] 既存の受信許可ルールを確認しました: $ruleName" -ForegroundColor Green
    }

    # ------------------------------------------------------------
    # 5. 自動起動タスクスケジューラ登録（ログオン時・最上位特権）
    # ------------------------------------------------------------
    Write-Section "5. タスクスケジューラ自動起動登録（\$TaskName）"
    $batPath = Join-Path $RepoDir "EffectSystem.bat"
    if (-not $SkipAutoStart -and (Test-Path $batPath)) {
        $action = New-ScheduledTaskAction -Execute $batPath -WorkingDirectory $RepoDir
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
        $settings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -MultipleInstances IgnoreNew `
            -ExecutionTimeLimit (New-TimeSpan -Hours 72)

        Register-ScheduledTask `
            -TaskName $TaskName `
            -Action $action `
            -Trigger $trigger `
            -Principal $principal `
            -Settings $settings `
            -Force | Out-Null
        Write-Host "  [OK] タスク '\$TaskName' を登録しました: $batPath (WorkingDirectory=$RepoDir)" -ForegroundColor Green
    } elseif ($SkipAutoStart) {
        Write-Host "  [SKIP] -SkipAutoStart 指定のため自動起動タスク登録をスキップしました。" -ForegroundColor DarkGray
    } else {
        Write-Host "  [WARN] EffectSystem.bat が見つかりません: $batPath" -ForegroundColor Yellow
    }

    # ------------------------------------------------------------
    # 6. 安全な低レイテンシ最適化（標準・オフライン共通）
    # ------------------------------------------------------------
    Write-Section "6. 安全な低レイテンシ最適化（電源・USB・有線LAN・MMCSS・UI）"

    # 究極のパフォーマンス（無ければ高パフォーマンス）
    $ultGuid = $null
    $existingPlan = powercfg /list | Select-String "究極のパフォーマンス|Ultimate Performance"
    if ($existingPlan -and $existingPlan.Line -match "([0-9a-fA-F\-]{36})") {
        $ultGuid = $Matches[1]
    } else {
        $dupOut = powercfg -duplicatescheme e9a42b02-d5df-448d-aa00-03f14749eb61 2>&1
        if ($dupOut -match "([0-9a-fA-F\-]{36})") {
            $ultGuid = $Matches[1]
        }
    }
    if ($ultGuid) {
        powercfg /setactive $ultGuid
        Write-Host "  [OK] 究極のパフォーマンスを有効化: $ultGuid" -ForegroundColor Green
    } else {
        powercfg /setactive 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c
        Write-Host "  [OK] 高パフォーマンスを有効化しました。" -ForegroundColor Green
    }

    # CPU / Core Parking / ブースト / USB / PCIe / スリープ固定
    powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMIN 100
    powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMIN 100
    powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX 100
    powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX 100
    powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR 0cc5b647-c1df-4637-891a-dec35c318583 100
    powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR 0cc5b647-c1df-4637-891a-dec35c318583 100
    powercfg /setacvalueindex SCHEME_CURRENT SUB_PROCESSOR be337238-0d82-4146-a960-4f3749d470c7 2
    powercfg /setdcvalueindex SCHEME_CURRENT SUB_PROCESSOR be337238-0d82-4146-a960-4f3749d470c7 2
    powercfg /setacvalueindex SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
    powercfg /setdcvalueindex SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 0
    powercfg /setacvalueindex SCHEME_CURRENT SUB_PCIEXPRESS ASPM 0
    powercfg /setdcvalueindex SCHEME_CURRENT SUB_PCIEXPRESS ASPM 0
    powercfg /change disk-timeout-ac 0
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    powercfg /change monitor-timeout-ac 0
    powercfg /setactive SCHEME_CURRENT

    # 休止状態・高速スタートアップ無効化
    powercfg /h off
    Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power" "HiberbootEnabled" 0

    # 個別 USB デバイスの省電力サスペンド無効化
    Get-PnpDevice -Class USB -Status OK -ErrorAction SilentlyContinue | ForEach-Object {
        $dp = "HKLM:\SYSTEM\CurrentControlSet\Enum\$($_.InstanceId)\Device Parameters"
        if (Test-Path $dp) {
            Set-RegValue $dp "EnhancedPowerManagementEnabled" 0
            Set-RegValue $dp "AllowIdleIrpInD3" 0
            Set-RegValue $dp "SelectiveSuspendEnabled" 0
            Set-RegValue $dp "DeviceSelectiveSuspended" 0
        }
    }

    # 有線 LAN（Wi-Fi/BT/仮想アダプタ以外）の省電力・EEE無効化（汎用検出）
    $wiredNics = Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object {
        $_.MediaType -eq "802.3" -and
        $_.InterfaceDescription -notmatch "Wi-Fi|Wireless|Bluetooth|Virtual" -and
        $_.Name -notmatch "Wi-Fi|Bluetooth"
    }
    foreach ($nic in $wiredNics) {
        try {
            Disable-NetAdapterPowerManagement -Name $nic.Name -ErrorAction SilentlyContinue
            Set-NetAdapterAdvancedProperty -Name $nic.Name -RegistryKeyword "*EEE" -RegistryValue 0 -ErrorAction SilentlyContinue
            Set-NetAdapterAdvancedProperty -Name $nic.Name -RegistryKeyword "EEE" -RegistryValue 0 -ErrorAction SilentlyContinue
            Set-NetAdapterAdvancedProperty -Name $nic.Name -RegistryKeyword "PowerSavingMode" -RegistryValue 0 -ErrorAction SilentlyContinue
            Write-Host "  [OK] 有線LAN省電力無効化: $($nic.Name) ($($nic.InterfaceDescription))" -ForegroundColor Green
        } catch {
            Write-Host "  [INFO] 有線LAN詳細省電力設定スキップ: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }

    # MMCSS / 優先度設定（ASIO 向け）
    Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\PriorityControl" "Win32PrioritySeparation" 24
    Set-RegValue "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile" "SystemResponsiveness" 10
    Set-RegValue "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile" "NetworkThrottlingIndex" ([int]-1)
    $proAudioKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Pro Audio"
    Set-RegValue $proAudioKey "Priority" 6
    Set-RegValue $proAudioKey "Scheduling Category" "High" "String"
    Set-RegValue $proAudioKey "SFIO Priority" "High" "String"
    Set-RegValue $proAudioKey "GPU Priority" 8
    $audioKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Audio"
    Set-RegValue $audioKey "Priority" 6
    Set-RegValue $audioKey "Scheduling Category" "High" "String"
    Set-RegValue $audioKey "SFIO Priority" "High" "String"

    # SAVIHost 実行ファイルの高 CPU/IO 優先度 (IFEO)
    foreach ($exe in @("Helix Stadium Native (x64).exe", "Helix Native (x64).exe")) {
        $perfKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\$exe\PerfOptions"
        Set-RegValue $perfKey "CpuPriorityClass" 3
        Set-RegValue $perfKey "IoPriority" 3
    }

    # Defender 除外パス・プロセス（リアルタイム保護は標準モードでは維持）
    $docsDir = [Environment]::GetFolderPath("MyDocuments")
    $excludePaths = @(
        "C:\EffectSystem",
        $RepoDir,
        "C:\Program Files\Common Files\VST3",
        "C:\ProgramData\Line 6",
        (Join-Path $env:APPDATA "Line 6"),
        (Join-Path $docsDir "Line 6"),
        "C:\Program Files\ZOOM",
        "C:\Program Files (x86)\Tobias Erichsen"
    ) | Select-Object -Unique
    foreach ($ep in $excludePaths) {
        try {
            Add-MpPreference -ExclusionPath $ep -ErrorAction Stop
            Write-Host "  [OK] Defender 除外パス追加: $ep" -ForegroundColor Green
        } catch {
            Write-Host "  [WARN] 除外パス追加スキップ: $ep ($($_.Exception.Message))" -ForegroundColor Yellow
        }
    }
    foreach ($pr in @("Helix Stadium Native (x64).exe", "Helix Native (x64).exe", "loopMIDI.exe", "python.exe", "zmuac2service.exe")) {
        Add-MpPreference -ExclusionProcess $pr -ErrorAction SilentlyContinue
    }

    # UI 軽量化・GameDVR 無効化
    Set-RegValue "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects" "VisualFXSetting" 2
    Set-RegValue "HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize" "EnableTransparency" 0
    Set-RegValue "HKCU:\System\GameConfigStore" "GameDVR_Enabled" 0
    Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows\GameDVR" "AllowGameDVR" 0
    Set-RegValue "HKCU:\Software\Microsoft\GameBar" "AutoGameModeEnabled" 0
    Set-RegValue "HKCU:\Software\Microsoft\GameBar" "AllowAutoGameMode" 0
    Set-RegValue "HKCU:\Software\Microsoft\GameBar" "UseNexusForGameBarEnabled" 0

    # ------------------------------------------------------------
    # 7. 完全オフライン専用機向け最適化（Mode == "offline" のみ）
    # ------------------------------------------------------------
    if ($Mode -eq "offline") {
        Write-Section "7. 完全オフライン専用機向け最適化"

        # 不要ハードウェアデバイス無効化（Wi-Fi / BT / オンボード・HDMI音声のみ。ZOOM / 有線LAN は絶対保護）
        $devTargets = Get-PnpDevice -Status OK -ErrorAction SilentlyContinue | Where-Object {
            $name = $_.FriendlyName
            $isProtected = ($name -match "ZOOM|UAC-2|Motorcomm|Ethernet|イーサネット|Realtek PCIe GbE|Intel\(R\) Ethernet|Virtual Display|MttVDD")
            $isTarget = (
                ($_.Class -eq "Net" -and $name -match "Wi-Fi|Wireless|802\.11") -or
                ($_.Class -eq "Bluetooth") -or
                ($_.Class -eq "MEDIA" -and $name -match "High Definition Audio|HD Audio Driver for Display Audio|Display Audio")
            )
            $isTarget -and (-not $isProtected)
        }
        foreach ($d in $devTargets) {
            try {
                Disable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false -ErrorAction Stop
                Write-Host "  [OK] デバイス無効化: $($d.FriendlyName)" -ForegroundColor Green
            } catch {
                Write-Host "  [WARN] デバイス無効化失敗: $($d.FriendlyName) ($($_.Exception.Message))" -ForegroundColor Yellow
            }
        }

        # VBS / HVCI / BCD 無効化
        Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard" "EnableVirtualizationBasedSecurity" 0
        Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard" "RequirePlatformSecurityFeatures" 0
        Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity" "Enabled" 0
        Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\SystemGuard" "Enabled" 0
        Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\CredentialGuard" "Enabled" 0
        Set-RegValue "HKLM:\SYSTEM\CurrentControlSet\Control\Lsa" "LsaCfgFlags" 0
        bcdedit /set hypervisorlaunchtype off
        bcdedit /set vsmlaunchtype off
        bcdedit /set disabledynamictick yes
        Write-Host "  [OK] bcdedit: hypervisorlaunchtype=off, vsmlaunchtype=off, disabledynamictick=yes" -ForegroundColor Green

        # 不要サービス停止
        $servicesToDisable = @(
            "WSearch", "SysMain", "DiagTrack", "dmwappushservice", "Spooler",
            "MapsBroker", "DusmSvc", "WlanSvc", "bthserv",
            "XblAuthManager", "XblGameSave", "XboxGipSvc", "XboxNetApiSvc",
            "WbioSrvc", "IntelGraphicsSoftwareService", "cplspcon",
            "jhi_service", "WMIRegistrationService",
            "edgeupdate", "edgeupdatem", "wuauserv", "UsoSvc", "uhssvc"
        )
        foreach ($svc in $servicesToDisable) {
            $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
            if ($s) {
                try {
                    Stop-Service -Name $svc -Force -ErrorAction SilentlyContinue
                    Set-Service -Name $svc -StartupType Disabled -ErrorAction Stop
                    Write-Host "  [OK] サービス無効化: $svc" -ForegroundColor Green
                } catch {
                    Write-Host "  [WARN] サービス変更スキップ: $svc ($($_.Exception.Message))" -ForegroundColor Yellow
                }
            }
        }

        # Windows Update 自動更新停止 & キャッシュ削除
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU" "NoAutoUpdate" 1
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU" "AUOptions" 2
        Stop-Service -Name BITS -Force -ErrorAction SilentlyContinue
        Set-Service -Name BITS -StartupType Manual -ErrorAction SilentlyContinue
        $wuDl = "C:\Windows\SoftwareDistribution\Download"
        if (Test-Path $wuDl) {
            Get-ChildItem -Path $wuDl -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
            Write-Host "  [OK] Windows Update キャッシュを掃除しました。" -ForegroundColor Green
        }

        # Edge 自動起動・バックグラウンド常駐停止
        $hkcuRun = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
        if (Test-Path $hkcuRun) {
            (Get-Item $hkcuRun).Property | Where-Object { $_ -like "MicrosoftEdgeAutoLaunch*" } | ForEach-Object {
                Remove-ItemProperty -Path $hkcuRun -Name $_ -ErrorAction SilentlyContinue
                Write-Host "  [OK] 自動起動削除: $_" -ForegroundColor Green
            }
        }
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Edge" "StartupBoostEnabled" 0
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Edge" "BackgroundModeEnabled" 0

        # 不要スケジュールタスク停止（\EffectSystem は保護）
        $taskPatterns = @(
            "\Microsoft\Windows\Application Experience\Microsoft Compatibility Appraiser",
            "\Microsoft\Windows\Application Experience\ProgramDataUpdater",
            "\Microsoft\Windows\Customer Experience Improvement Program\Consolidator",
            "\Microsoft\Windows\Customer Experience Improvement Program\UsbCeip",
            "\Microsoft\Windows\Defrag\ScheduledDefrag",
            "\Microsoft\Windows\WindowsUpdate\Scheduled Start"
        )
        foreach ($tp in $taskPatterns) {
            $splitIdx = $tp.LastIndexOf("\")
            $tPath = $tp.Substring(0, $splitIdx + 1)
            $tName = $tp.Substring($splitIdx + 1)
            try {
                Disable-ScheduledTask -TaskPath $tPath -TaskName $tName -ErrorAction Stop | Out-Null
                Write-Host "  [OK] タスク無効化: $tp" -ForegroundColor Green
            } catch {}
        }
        Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object {
            $_.TaskName -ne $TaskName -and
            ($_.TaskName -like "*EdgeUpdate*" -or $_.TaskName -like "*Compatibility Appraiser*" -or $_.TaskPath -like "\SoftLanding\*") -and
            $_.State -ne "Disabled"
        } | ForEach-Object {
            Disable-ScheduledTask -TaskPath $_.TaskPath -TaskName $_.TaskName -ErrorAction SilentlyContinue | Out-Null
            Write-Host "  [OK] タスク無効化: $($_.TaskPath)$($_.TaskName)" -ForegroundColor Green
        }

        # Defender リアルタイム保護停止
        try {
            Set-MpPreference -DisableRealtimeMonitoring $true -DisableBehaviorMonitoring $true -DisableIOAVProtection $true -DisableScriptScanning $true -ScanAvgCPULoadFactor 5 -ErrorAction Stop
            Write-Host "  [OK] Defender リアルタイム保護を無効化しました。" -ForegroundColor Green
        } catch {
            Write-Host "  [WARN] Defender 設定の一部がブロックされました（改ざん防止が ON の可能性）。" -ForegroundColor Yellow
        }
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender" "DisableAntiSpyware" 1
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender\Real-Time Protection" "DisableRealtimeMonitoring" 1
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender\Real-Time Protection" "DisableBehaviorMonitoring" 1
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender\Real-Time Protection" "DisableOnAccessProtection" 1
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows Defender\Real-Time Protection" "DisableScanOnRealtimeEnable" 1

        $mpStatus = Get-MpComputerStatus -ErrorAction SilentlyContinue
        if ($mpStatus -and $mpStatus.IsTamperProtected) {
            Write-Host "  [注意] 改ざん防止が ON のため、設定 > Windows セキュリティ で手動 OFF が1回必要です。" -ForegroundColor Yellow
        }

        # バックグラウンドアプリ・広告・テレメトリ無効化
        Set-RegValue "HKCU:\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications" "GlobalUserDisabled" 1
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows\AppPrivacy" "LetAppsRunInBackground" 2
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows\CloudContent" "DisableWindowsConsumerFeatures" 1
        Set-RegValue "HKLM:\SOFTWARE\Policies\Microsoft\Windows\DataCollection" "AllowTelemetry" 0

        # 不要 UWP ブロートウェア削除
        if (-not $SkipUwpRemove) {
            $appxRemoveList = @(
                "Microsoft.YourPhone", "MicrosoftWindows.CrossDevice",
                "Microsoft.XboxGamingOverlay", "Microsoft.XboxIdentityProvider", "Microsoft.XboxSpeechToTextOverlay",
                "Microsoft.BingSearch", "Microsoft.WidgetsPlatformRuntime", "MicrosoftWindows.Client.WebExperience",
                "Microsoft.Windows.DevHome", "Microsoft.GetHelp", "Microsoft.ZuneMusic",
                "Microsoft.WindowsAlarms", "Microsoft.WindowsCamera", "Microsoft.WindowsSoundRecorder",
                "Microsoft.Windows.Photos", "Microsoft.Paint", "Microsoft.ScreenSketch",
                "Microsoft.StartExperiencesApp", "AppUp.IntelArcSoftware", "AppUp.IntelGraphicsExperience"
            )
            foreach ($pkgName in $appxRemoveList) {
                Get-AppxPackage -AllUsers -Name $pkgName -ErrorAction SilentlyContinue | ForEach-Object {
                    try {
                        Remove-AppxPackage -Package $_.PackageFullName -AllUsers -ErrorAction Stop
                        Write-Host "  [OK] UWP削除: $($_.Name)" -ForegroundColor Green
                    } catch {
                        Remove-AppxPackage -Package $_.PackageFullName -ErrorAction SilentlyContinue
                    }
                }
                Get-AppxProvisionedPackage -Online -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq $pkgName } | ForEach-Object {
                    Remove-AppxProvisionedPackage -Online -PackageName $_.PackageName -ErrorAction SilentlyContinue | Out-Null
                }
            }
        }
    } else {
        Write-Section "7. 完全オフライン専用機向け最適化（スキップ）"
        Write-Host "  [SKIP] 標準モードのため Wi-Fi/BT・Windows Update・Defender・VBS・UWP は変更しません。" -ForegroundColor DarkGray
    }

    # ------------------------------------------------------------
    # 8. 仮想ディスプレイドライバ（VDD）
    # ------------------------------------------------------------
    Write-Section "8. 仮想ディスプレイドライバ（VDD）"
    $vddScript = Join-Path $SetupDir "setup_vdd.ps1"
    if ($VddMode -ne "skip" -and (Test-Path $vddScript)) {
        $parts = $VddMode -split "x"
        $vddW = [int]$parts[0]
        $vddH = [int]$parts[1]
        & $vddScript -Width $vddW -Height $vddH -RefreshRate 60
    } else {
        Write-Host "  [SKIP] VDD セットアップをスキップしました。" -ForegroundColor DarkGray
    }

    # ------------------------------------------------------------
    # 9. 最終ヘルスチェック＆手動準備チェックリスト
    # ------------------------------------------------------------
    Write-Section "9. 最終チェック（自動項目・手動準備項目）"

    $stadiumPath = "C:\EffectSystem\HelixStadiumNative\Helix Stadium Native (x64).exe"
    $checks = @(
        @{ Label = "Python"; OK = [bool](Find-PythonExe); Detail = (Find-PythonExe) },
        @{ Label = "loopMIDI.exe"; OK = (Test-Path "C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe"); Detail = "winget: TobiasErichsen.loopMIDI" },
        @{ Label = "loopMIDI PYtoHSN"; OK = (Test-Path $loopMidiPortsReg) -and ($null -ne (Get-ItemProperty $loopMidiPortsReg -Name "PYtoHSN" -ErrorAction SilentlyContinue)); Detail = "HKCU\...\loopMIDI\Ports\PYtoHSN" },
        @{ Label = "Firewall TCP $WebPort"; OK = [bool](Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue); Detail = $ruleName },
        @{ Label = "Task \$TaskName"; OK = [bool](Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue); Detail = $batPath },
        @{ Label = "VDD (Root\MttVDD)"; OK = [bool](Get-PnpDevice -Class Display -Status OK -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like "ROOT\MTTVDD*" -or $_.FriendlyName -like "*Virtual Display*" }); Detail = "任意（ヘッドレス縦長化用）" },
        @{ Label = "Helix Stadium Native (手動)"; OK = (Test-Path $stadiumPath); Detail = $stadiumPath },
        @{ Label = "ZOOM UAC-2 ドライバ (手動)"; OK = [bool](Get-Service -Name "zmuac2service" -ErrorAction SilentlyContinue); Detail = "サービス: zmuac2service" }
    )
    foreach ($c in $checks) {
        $tag = if ($c.OK) { "[OK]     " } else { "[MISSING]" }
        $color = if ($c.OK) { "Green" } else { "Yellow" }
        Write-Host "  $tag $($c.Label) -- $($c.Detail)" -ForegroundColor $color
    }

    Write-Host ""
    $protected = @("Audiosrv", "AudioEndpointBuilder", "MMCSS", "midisrv", "zmuac2service", "TermService", "Dhcp", "Dnscache")
    Get-Service -Name $protected -ErrorAction SilentlyContinue | Select-Object Name, Status, StartType | Format-Table -AutoSize

    Write-Host "============================================================" -ForegroundColor Green
    Write-Host "  セットアップが完了しました！（ログ: $LogFile）" -ForegroundColor Green
    Write-Host "  ※ 変更を完全反映するため、PC の再起動をおすすめします。" -ForegroundColor Green
    Write-Host "============================================================" -ForegroundColor Green
} finally {
    Stop-Transcript | Out-Null
}
