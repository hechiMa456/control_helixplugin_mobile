#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Virtual Display Driver (VirtualDrivers/Virtual-Display-Driver) を自動導入し、
    縦長ヘッドレス運用向け解像度 (既定: 1440x1920 @ 60Hz, SDR) を設定します。
.NOTES
    - Helix Stadium Native は起動時の初期幅が 1265px のため、横幅は 1300px 以上 (既定 1440px) を推奨します。
    - すでに導入済みの場合は重複作成せず、vdd_settings.xml 更新＋デバイス再起動＋解像度適用のみ行います。
#>

[CmdletBinding()]
param(
    [int]$Width = 1440,
    [int]$Height = 1920,
    [int]$RefreshRate = 60,
    [string]$NefConURL = "https://github.com/nefarius/nefcon/releases/download/v1.14.0/nefcon_v1.14.0.zip",
    [string]$DriverURL = "https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/latest/download/VirtualDisplayDriver-x64.Driver.Only.zip"
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Write-Step([string]$Message) {
    Write-Host "[VDD] $Message" -ForegroundColor Cyan
}

function Write-VddSettingsXml {
    param(
        [string]$Path,
        [int]$TargetWidth,
        [int]$TargetHeight,
        [int]$TargetHz
    )

    $dir = Split-Path -Parent $Path
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }

    $candidates = @(
        @{ W = $TargetWidth; H = $TargetHeight },
        @{ W = 1440; H = 1920 },
        @{ W = 1440; H = 2160 },
        @{ W = 1920; H = 1080 }
    )
    $seen = @{}
    $resBlocks = New-Object System.Collections.Generic.List[string]
    foreach ($c in $candidates) {
        $key = "$($c.W)x$($c.H)"
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $resBlocks.Add(@"
        <resolution>
            <width>$($c.W)</width>
            <height>$($c.H)</height>
            <refresh_rate>$TargetHz</refresh_rate>
        </resolution>
"@.TrimEnd())
    }
    $resXml = ($resBlocks -join "`r`n")

    $xml = @"
<?xml version='1.0' encoding='utf-8'?>
<vdd_settings>
    <monitors>
        <count>1</count>
    </monitors>

    <gpu>
        <friendlyname>default</friendlyname>
    </gpu>

    <global>
        <g_refresh_rate>$TargetHz</g_refresh_rate>
    </global>

    <resolutions>
$resXml
    </resolutions>

    <logging>
        <SendLogsThroughPipe>false</SendLogsThroughPipe>
        <logging>false</logging>
        <debuglogging>false</debuglogging>
    </logging>

    <colour>
        <SDR10bit>false</SDR10bit>
        <HDRPlus>false</HDRPlus>
        <ColourFormat>RGB</ColourFormat>
    </colour>

    <cursor>
        <HardwareCursor>true</HardwareCursor>
        <CursorMaxX>128</CursorMaxX>
        <CursorMaxY>128</CursorMaxY>
        <AlphaCursorSupport>true</AlphaCursorSupport>
    </cursor>

    <edid>
        <CustomEdid>false</CustomEdid>
        <CustomDisplayId>false</CustomDisplayId>
        <PreventSpoof>false</PreventSpoof>
        <EdidCeaOverride>false</EdidCeaOverride>
    </edid>

    <iddcx>
        <D3D12SwapChain>true</D3D12SwapChain>
        <VirtualI2c>false</VirtualI2c>
        <StaticDesktopReencodeFrameCount>0</StaticDesktopReencodeFrameCount>
    </iddcx>

    <edid_integration>
        <enabled>false</enabled>
        <auto_configure_from_edid>false</auto_configure_from_edid>
        <edid_profile_path>EDID/monitor_profile.xml</edid_profile_path>
        <override_manual_settings>false</override_manual_settings>
        <fallback_on_error>true</fallback_on_error>
    </edid_integration>

    <hdr_advanced>
        <hdr10_static_metadata>
            <enabled>false</enabled>
        </hdr10_static_metadata>
    </hdr_advanced>

    <auto_resolutions>
        <enabled>false</enabled>
        <source_priority>manual</source_priority>
        <preferred_mode>
            <use_edid_preferred>false</use_edid_preferred>
            <fallback_width>$TargetWidth</fallback_width>
            <fallback_height>$TargetHeight</fallback_height>
            <fallback_refresh>$TargetHz</fallback_refresh>
        </preferred_mode>
    </auto_resolutions>

    <color_advanced>
        <bit_depth_management>
            <auto_select_from_color_space>false</auto_select_from_color_space>
            <force_bit_depth>8</force_bit_depth>
            <fp16_surface_support>true</fp16_surface_support>
        </bit_depth_management>
    </color_advanced>
</vdd_settings>
"@

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $xml, $utf8NoBom)
    Write-Step "Wrote $Path (preferred=${TargetWidth}x${TargetHeight}@${TargetHz}Hz, SDR 8-bit)"
}

function Set-VirtualDisplayResolution {
    param(
        [int]$TargetWidth,
        [int]$TargetHeight,
        [int]$TargetHz
    )

    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class VddDisplayHelper
{
    public const int ENUM_CURRENT_SETTINGS = -1;
    public const int CDS_UPDATEREGISTRY = 0x00000001;
    public const int CDS_RESET = 0x40000000;
    public const int DM_PELSWIDTH = 0x00080000;
    public const int DM_PELSHEIGHT = 0x00100000;
    public const int DM_DISPLAYFREQUENCY = 0x00400000;
    public const int DM_DISPLAYORIENTATION = 0x00000080;
    public const int DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x00000001;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct DISPLAY_DEVICE
    {
        public int cb;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string DeviceName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string DeviceString;
        public int StateFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string DeviceID;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)]
        public string DeviceKey;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct DEVMODE
    {
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string dmDeviceName;
        public short dmSpecVersion;
        public short dmDriverVersion;
        public short dmSize;
        public short dmDriverExtra;
        public int dmFields;
        public int dmPositionX;
        public int dmPositionY;
        public int dmDisplayOrientation;
        public int dmDisplayFixedOutput;
        public short dmColor;
        public short dmDuplex;
        public short dmYResolution;
        public short dmTTOption;
        public short dmCollate;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string dmFormName;
        public short dmLogPixels;
        public int dmBitsPerPel;
        public int dmPelsWidth;
        public int dmPelsHeight;
        public int dmDisplayFlags;
        public int dmDisplayFrequency;
        public int dmICMMethod;
        public int dmICMIntent;
        public int dmMediaType;
        public int dmDitherType;
        public int dmReserved1;
        public int dmReserved2;
        public int dmPanningWidth;
        public int dmPanningHeight;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern bool EnumDisplayDevices(string lpDevice, uint iDevNum, ref DISPLAY_DEVICE lpDisplayDevice, uint dwFlags);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern bool EnumDisplaySettings(string lpszDeviceName, int iModeNum, ref DEVMODE lpDevMode);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int ChangeDisplaySettingsEx(string lpszDeviceName, ref DEVMODE lpDevMode, IntPtr hwnd, int dwflags, IntPtr lParam);

    public static string ApplyToVdd(int width, int height, int hz)
    {
        var dd = new DISPLAY_DEVICE();
        dd.cb = Marshal.SizeOf(dd);
        for (uint i = 0; EnumDisplayDevices(null, i, ref dd, 0); i++)
        {
            bool isVdd = (dd.DeviceString != null && (
                dd.DeviceString.IndexOf("Virtual Display", StringComparison.OrdinalIgnoreCase) >= 0 ||
                dd.DeviceString.IndexOf("MttVDD", StringComparison.OrdinalIgnoreCase) >= 0 ||
                dd.DeviceString.IndexOf("IddSampleDriver", StringComparison.OrdinalIgnoreCase) >= 0
            ));
            if (isVdd && (dd.StateFlags & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP) != 0)
            {
                var dm = new DEVMODE();
                dm.dmSize = (short)Marshal.SizeOf(dm);
                if (!EnumDisplaySettings(dd.DeviceName, ENUM_CURRENT_SETTINGS, ref dm))
                    continue;
                dm.dmPelsWidth = width;
                dm.dmPelsHeight = height;
                dm.dmDisplayFrequency = hz;
                dm.dmDisplayOrientation = 0;
                dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY | DM_DISPLAYORIENTATION;
                int res = ChangeDisplaySettingsEx(dd.DeviceName, ref dm, IntPtr.Zero, CDS_UPDATEREGISTRY | CDS_RESET, IntPtr.Zero);
                return dd.DeviceName + " (" + dd.DeviceString + "): code=" + res;
            }
            dd.cb = Marshal.SizeOf(dd);
        }
        return "NOT_FOUND";
    }
}
"@ -ErrorAction SilentlyContinue

    $result = [VddDisplayHelper]::ApplyToVdd($TargetWidth, $TargetHeight, $TargetHz)
    Write-Step "Display mode apply result: $result"
    return ($result -like "*code=0*")
}

$vddConfigPath = "C:\VirtualDisplayDriver\vdd_settings.xml"
Write-VddSettingsXml -Path $vddConfigPath -TargetWidth $Width -TargetHeight $Height -TargetHz $RefreshRate

$existing = Get-PnpDevice -Class Display -ErrorAction SilentlyContinue |
    Where-Object { $_.InstanceId -like "ROOT\MTTVDD*" -or $_.FriendlyName -like "*Virtual Display*" }

if ($existing) {
    Write-Step "Virtual Display Driver is already installed ($($existing.FriendlyName -join ', ')). Restarting device to reload vdd_settings.xml..."
    foreach ($dev in $existing) {
        Disable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
        Start-Sleep -Seconds 1
        Enable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
    }
    Start-Sleep -Seconds 3
} else {
    $tempDir = Join-Path $env:TEMP ("VDDInstall_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
    try {
        Write-Step "Downloading NefCon..."
        $nefConZip = Join-Path $tempDir "nefcon.zip"
        Invoke-WebRequest -Uri $NefConURL -OutFile $nefConZip -UseBasicParsing
        Expand-Archive -Path $nefConZip -DestinationPath $tempDir -Force
        $nefConExe = Join-Path $tempDir "x64\nefconw.exe"
        if (-not (Test-Path $nefConExe)) {
            throw "nefconw.exe not found in NefCon archive."
        }

        Write-Step "Downloading Virtual Display Driver (x64)..."
        $driverZip = Join-Path $tempDir "driver.zip"
        Invoke-WebRequest -Uri $DriverURL -OutFile $driverZip -UseBasicParsing
        Expand-Archive -Path $driverZip -DestinationPath $tempDir -Force

        $infFile = Get-ChildItem -Path $tempDir -Filter "MttVDD.inf" -Recurse | Select-Object -First 1
        $catFile = Get-ChildItem -Path $tempDir -Filter "mttvdd.cat" -Recurse | Select-Object -First 1
        if (-not $infFile) {
            throw "MttVDD.inf not found in driver archive."
        }

        if ($catFile) {
            Write-Step "Trusting driver signing certificate ($($catFile.Name))..."
            $catBytes = [System.IO.File]::ReadAllBytes($catFile.FullName)
            $certs = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2Collection
            $certs.Import($catBytes)
            $certsFolder = Join-Path $tempDir "ExportedCerts"
            New-Item -ItemType Directory -Path $certsFolder -Force | Out-Null
            foreach ($cert in $certs) {
                $cerPath = Join-Path $certsFolder "$($cert.Thumbprint).cer"
                [System.IO.File]::WriteAllBytes($cerPath, $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert))
                Import-Certificate -FilePath $cerPath -CertStoreLocation "Cert:\LocalMachine\TrustedPublisher" | Out-Null
            }
        }

        Write-Step "Installing Virtual Display Driver via NefCon..."
        $proc = Start-Process -FilePath $nefConExe -ArgumentList @("install", "`"$($infFile.FullName)`"", "`"Root\MttVDD`"") -Wait -PassThru -NoNewWindow
        Write-Step "NefCon exited with code $($proc.ExitCode)"
        Start-Sleep -Seconds 6
    } finally {
        Remove-Item -Path $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$applied = $false
for ($i = 1; $i -le 3; $i++) {
    if (Set-VirtualDisplayResolution -TargetWidth $Width -TargetHeight $Height -TargetHz $RefreshRate) {
        $applied = $true
        break
    }
    Start-Sleep -Seconds 2
}

Write-Host ""
Write-Host "=== Current Display Devices ===" -ForegroundColor Yellow
Get-PnpDevice -Class Display -Status OK -ErrorAction SilentlyContinue |
    Select-Object FriendlyName, InstanceId | Format-Table -AutoSize

if ($applied) {
    Write-Host "[OK] Virtual Display Driver setup complete (${Width}x${Height}@${RefreshRate}Hz)." -ForegroundColor Green
} else {
    Write-Host "[INFO] Driver installed, but resolution could not be applied automatically." -ForegroundColor Yellow
    Write-Host "       Windows Display Settings -> Select Virtual Display -> Set ${Width}x${Height} (Scale 100%)." -ForegroundColor Yellow
}
