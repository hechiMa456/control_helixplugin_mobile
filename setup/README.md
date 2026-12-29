# PC セットアップスクリプト（`setup/`）

別の Windows 11 PC でも、このリポジトリを clone して `Run_Setup.bat` を実行するだけで、ControlGUI 運用環境を一発構築するためのスクリプト群です。

## 使い方（新規 PC）

1. リポジトリを取得します（例：`C:\Users\hechiMa\EffectSystem\controlgui`）：
   ```powershell
   git clone https://github.com/hechiMa456/control_helixplugin_mobile.git C:\Users\hechiMa\EffectSystem\controlgui
   ```
   ※ 別フォルダに置いた場合でも、`config.py` は親ディレクトリ基準で `HelixStadiumNative` を参照し、自動起動タスク（`\EffectSystem`）はその配置先の `EffectSystem.bat` を自動参照します。

2. `setup\Run_Setup.bat` をダブルクリック（UAC 許可）します。

3. 画面の案内に従って選択します：
   - **セットアップモード**
     - `[1] 標準セットアップ`（推奨）：Git / Python 3.12 / loopMIDI（`PYtoHSN` ポート事前登録含む）/ `pip install -r requirements.txt` / ファイアウォール TCP `8080` / 自動起動タスク `\EffectSystem` / 安全な低レイテンシ最適化（電源・USB・有線LAN・MMCSS・IFEO・GameDVR・Defender 除外）
     - `[2] 完全オフライン専用機向け`：上記に加え、Wi-Fi/BT・オンボード/HDMI音声無効化、不要サービス停止、Windows Update 停止、Edge 常駐停止、テレメトリタスク停止、VBS/HVCI/BCD 無効化、Defender リアルタイム保護停止、不要 UWP アプリ削除
   - **仮想ディスプレイドライバ（VDD / ヘッドレス縦長化）**
     - `[1] スキップ`（物理モニター運用 / 既に導入済み）
     - `[2] 1440x1920 @ 60Hz`（推奨・縦長）
     - `[3] 1440x2160 @ 60Hz`（さらに縦長）

4. 手動で必要な項目（スクリプト末尾のチェックリストに表示されます）：
   - **Helix Stadium Native (x64)**（SAVIHost + `.vst3` + ライセンス）を本リポジトリと同じ親フォルダ内の `HelixStadiumNative\`（例：`C:\Users\hechiMa\EffectSystem\HelixStadiumNative\`）へ配置
   - **ZOOM UAC-2** ドライバのインストール（別 I/F を使う場合は `config.py` の `AUDIO_DEVICE_KEYWORD` を調整）
   - PC 再起動

## 同梱バッチ一覧

| ファイル | 用途 |
|---|---|
| `Run_Setup.bat` | 一発セットアップ（対話メニュー） |
| `Run_Setup_VDD.bat` | 仮想ディスプレイドライバ（`1440x1920 @ 60Hz`）の導入・更新 |
| `Run_Uninstall_VDD.bat` | 仮想ディスプレイドライバの完全削除 |
| `Run_Rollback.bat` | OS 設定（電源・サービス・デバイス・VBS・WU・Defender・UI）のロールバック |
| `Run_Enable_WindowsUpdate.bat` | Windows Update の一時再有効化 |

※ コマンドラインから非対話実行したい例：
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_pc.ps1 -Mode standard -VddMode 1440x1920
```
