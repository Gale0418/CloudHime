# CloudHime 雙軌發行手冊

## 發行策略（2026-12-29）

**CloudHime 本體免費，無須訂閱。** Microsoft Store 使用完整的 x64 MSIX，內含程式、執行環境與本機 Gemma 模型。使用者可透過[原產品頁](https://apps.microsoft.com/detail/9NH4B9GQ86FL)查詢供應狀態。GitHub 提供原始碼，不提供官方 EXE 或模型。

本次保留小本本、看圖翻譯等現有功能。若選用需要 API 金鑰的第三方服務，請自備金鑰，服務商可能另計費用。免費發行不改變授權範圍。維護者有權授權的新增與修改內容依[個人使用授權](../LICENSE)所列條件使用。已有的 Apache 2.0 權利與第三方授權不變，詳見[隨附授權](../app/LICENSE)和[第三方告知](../app/THIRD_PARTY_NOTICES.md)。

### 公開更新與驗收

0.1.2.0 的私人送審已撤回。0.1.3.0 沿用相同產品與套件身分，設定為認證通過後自動發佈。原私人預覽 0.1.1.0 的使用者可沿用原本的更新路徑。實際上架與否以商店供應狀態為準。

1. 在 [Pricing and availability](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/schedule-pricing-changes) 將本體定為 `Free`。檢查各市場的覆寫、促銷及未來調價，儲存後重開確認。
2. 依 [Microsoft 受眾規則](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/visibility-options) 核對 `Public audience`、可搜尋、供應市場與起訖時間。以公開受眾送出後，後續提交不能改回私人受眾。
3. 核對 `zh-tw`、`zh-hant-tw`、`en-us`、`ja-jp` 四份[商店文案](store-copy-gemini-draft.json)和[附加授權條款](store-third-party-terms.json)。逐一檢查本體免費、外部 API 費用、版本、螢幕擷取畫面和[隱私政策](PRIVACY.md)。包內 LICENSE、NOTICE 與 [Qt 函式庫替換指引](../app/packaging/third-party-licenses/QT-LIBRARY-REPLACEMENT.md)須與該版內容一致。
4. 核對新舊套件的身分、最低 Windows 版本與裝置覆蓋。草稿只保留本次通過驗收的完整 x64 包，設定通過認證即發佈，避免停止供應整個產品。

## 建置與驗證

本手冊說明 MSIX 本機開發驗證與 Microsoft Store 發行的界線。開發憑證只供本機 sideload；Store 上傳包使用 Partner Center 指定的 identity，由 Microsoft Store 簽署後發行。兩條流程共用凍結版建置及 payload 驗證，但簽章、信任與發行結果不能互相代替。

以下命令請在同一個 PowerShell 工作階段中，從 repository root 先進入 `app/`，再依序執行本手冊後續步驟：

```powershell
Set-Location app
```

後續命令中的相對路徑都以 `app/` 為基準；需要從 app 定位 repository root 的設定或工作流程時，使用 `../` 開頭的路徑。

## 開始前：建立凍結版

發行工具鎖定 CPython 3.10、Windows x64。先在 PowerShell 7（pwsh）建立專用環境，避免既有 OpenCV／OCR 套件覆寫相同 namespace：

```powershell
py -3.10-64 -m venv .venv-release
$env:CLOUDHIME_BUILD_PYTHON = (Resolve-Path '.venv-release/Scripts/python.exe').Path
& $env:CLOUDHIME_BUILD_PYTHON -m pip install --upgrade pip
& $env:CLOUDHIME_BUILD_PYTHON -m pip install --require-hashes -r requirements-lock-win-amd64-py310.txt
& $env:CLOUDHIME_BUILD_PYTHON -m pip install --require-hashes -r requirements-build-win-amd64-py310.txt
```

`build_exe.bat` 會先從 hash lock 下載可信 wheel，核對實際建置環境的 wheel bytes，拒絕 OpenCV 共用 namespace 衝突。Pillow 只用於 PNG 圖示轉換，不納入正式 runtime；生產報告與 SBOM 不包含建置工具。完整性檢查失敗時不刪除既有 dist。

`build_exe.bat` 會執行 provenance 準備、PyInstaller、啟動 import smoke 與 release dist 驗證。預設 `CLOUDHIME_RELEASE_FLAVOR=full`，會把固定模型與 projector 放入供 Microsoft Store/MSIX 使用的 `dist\CloudHime`；設為 `light` 才不附模型，程式仍可使用受管 AppData 模型路徑。一般本機及 GitHub Actions 建置都不會建立 EXE ZIP；CI 只在 runner 上建置及驗證 frozen dist，dependency reports／SBOM 等非二進位報告仍可作為 Actions artifact。`CLOUDHIME_MODEL_SOURCE` 可指定 full 模型來源，`LLAMA_RUNTIME_COMMIT` 或 `runtime\llama-runtime-commit.txt` 必須提供 runtime commit provenance。

```powershell
& .\build_exe.bat
```

**重建前先保留需要的舊產物。** 此入口會刪除並重建 `dist\CloudHime`，也會重建 `build\runtime` 與 `build\provenance`；失敗時只清理它自己的 runtime staging，並不會還原先前的 dist。每次建置請序列執行，保留原始錯誤輸出；依失敗階段修復後再從本節重跑。缺 runtime provenance、模型大小／雜湊不符、依賴鎖或 dist preflight 失敗時都應停下，不要把部分產物當作可發布版本。

要在尚未有 Windows SDK 的機器先驗 dist，可執行：

```powershell
pwsh -File packaging/build_msix.ps1 -DistDir dist/CloudHime -PreflightOnly
```

它會呼叫正式 payload verifier，驗證圖示、provenance、runtime 與模型組合等條件，不產生或簽署 MSIX。Python hash lock 僅適用於 CPython 3.10／Windows x64；更新 Python、平台或相依套件時須重新產生並審查對應鎖檔。

## 軌道 A：本機開發自簽與 sideload

這條軌道用預設 `CN=CloudHime Development` publisher 建立未簽名的 MSIX，再由本機短期開發憑證簽署並安裝測試。它不代表 Store identity、可信任的公開簽章或 Partner Center 驗收。repository 沒有通用的本機憑證管理命令；CI workflow 的 ephemeral certificate 步驟只供 CI runner 參考。

先用唯一版本與專屬輸出目錄產生未簽名套件；例如把 `$run` 換成此次測試的唯一名稱，避免與另一條建置共用暫存目錄或覆寫既有套件：

```powershell
$run = 'build/msix-dev-0.1.2.0'
pwsh -File packaging/build_msix.ps1 `
  -DistDir dist/CloudHime `
  -OutputDir "$run/output" `
  -Publisher 'CN=CloudHime Development' `
  -Version 0.1.2.0
```

需要 SDK 的 `makeappx.exe`。Builder 會先驗證 dist，套用 manifest identity，然後產生未簽名 `.msix`；沒有 `-CreateUpload` 時不建立 `.msixupload`。本機簽署時，建立只供此次開發驗證的程式碼簽署憑證，其 Subject 必須與 manifest 的 publisher 完全一致；只將該憑證公用部分匯入 LocalMachine TrustedPeople（需要系統管理員權限），再以 SDK `signtool.exe` 在 SHA-256 模式簽署剛產生的 MSIX。以下範例不匯出私鑰。憑證信任範圍依 [Microsoft MSIX 簽署指南](https://learn.microsoft.com/en-us/windows/msix/package/sign-msix-package-guide) 與本專案 CI 契約；簽章、安裝或驗證失敗時，也必須執行下方 thumbprint 清理段：

```powershell
$msix = Join-Path $run 'output/CloudHime-0.1.2.0-x64.msix'
$certificate = New-SelfSignedCertificate `
  -Type CodeSigningCert `
  -Subject 'CN=CloudHime Development' `
  -NotAfter (Get-Date).AddDays(1) `
  -KeyExportPolicy NonExportable `
  -CertStoreLocation 'Cert:\CurrentUser\My'
$cer = Join-Path $run 'cloudhime-dev.cer'
Export-Certificate -Cert $certificate -FilePath $cer | Out-Null
Import-Certificate -FilePath $cer -CertStoreLocation 'Cert:\LocalMachine\TrustedPeople' | Out-Null

# 執行前將此路徑改為已安裝 Windows SDK 的 x64 signtool.exe。
$signtool = 'C:\Program Files (x86)\Windows Kits\10\bin\<SDK版本>\x64\signtool.exe'
& $signtool sign /fd SHA256 /sha1 $certificate.Thumbprint /s My $msix
if ($LASTEXITCODE -ne 0) { throw 'MSIX signing failed.' }
```

`<SDK版本>` 是佔位文字，執行前須換成已安裝 SDK 的目錄名稱。LocalMachine TrustedPeople 的匯入與清理需要已授權的系統管理員工作階段；不要改動 Root 存放區或重用此憑證作 Store 發行。CI workflow [`../.github/workflows/ci.yml`](../.github/workflows/ci.yml) 示範了 ephemeral 憑證、套件簽署及依 thumbprint 清理的模式。

安裝／啟動 smoke 使用既有腳本：

```powershell
pwsh -File packaging/test_msix_install.ps1 `
  -PackagePath "$run/output/CloudHime-0.1.2.0-x64.msix" `
  -LaunchWaitSeconds 3
```

此腳本會在呼叫端已有同名套件時拒絕操作，並在 `finally` 中停止它啟動的 PID、移除此次安裝的套件，再確認套件已消失；它不會建立、信任或移除憑證。若安裝或啟動失敗，保留錯誤輸出，先確認測試套件已卸載，再以憑證 thumbprint 精確檢查並移除此次建立的憑證（CurrentUser `My` 與 LocalMachine `TrustedPeople` 存放區）。不要用清空憑證存放區或按程序名稱批次終止的命令。若 cleanup 本身失敗，先處理該次套件／憑證，再開始另一輪測試：

```powershell
$thumbprint = $certificate.Thumbprint
foreach ($store in @('Cert:\CurrentUser\My', 'Cert:\LocalMachine\TrustedPeople')) {
  Get-ChildItem -Path $store |
    Where-Object { $_.Thumbprint -eq $thumbprint } |
    Remove-Item -Force
}
Remove-Item -LiteralPath $cer -Force -ErrorAction SilentlyContinue
```

## 修改 Qt 的獨立 MSIX 路徑

正式 `build_exe.bat` 的 wheel 完整性檢查使用官方 production hash lock，會拒絕不符合該 lock 的自編 PySide6／Shiboken wheel。這個入口的通過結果只適用於正式基線；在原始碼環境替換 wheel 後，不能宣稱仍通過同一組完整性檢查。

修改版可從已驗證的完整 onedir 基線建立獨立可寫副本，再依 [`QT-LIBRARY-REPLACEMENT.md`](../app/packaging/third-party-licenses/QT-LIBRARY-REPLACEMENT.md) 替換 Qt／PySide6／Shiboken。使用相同版本、Release MSVC x64 與 CPython 3.10 ABI，保存自編來源、工具鏈、替換檔雜湊及相應授權原文；原基線與已安裝 Store 套件均保留。副本中的原始 dependency provenance 描述的是基線，不能當成修改 DLL 的編譯證明。

Windows OCR 的官方支援範圍要求 [MSIX 套件身分](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr)。因此修改版若需使用這項功能，應將副本重新封裝，使用獨立開發 identity；直接啟動可寫 EXE 的有限結果不能替代套件功能驗收。下例的兩個路徑需改為自己這次建立的專屬目錄，`OutputDir` 必須是尚未使用的新目錄：

```powershell
pwsh -File packaging/build_msix.ps1 `
  -DistDir 'build/qt-modified/modified-dist' `
  -OutputDir 'build/qt-modified/msix-output' `
  -IdentityName 'CloudHime.QtModified' `
  -Publisher 'CN=CloudHime Development' `
  -Version 0.1.2.0
```

此流程不使用 `-StoreRelease`，不修改已簽署的 MSIX，也不覆蓋正式 Store identity。Builder 仍會驗證 payload、provenance 與 Qt 模組清單；它沒有要求允許模組的 DLL 維持原始內容雜湊。修改版須另外保存完整檔案清單與來源，不能沿用官方基線的完整性聲稱。

依軌道 A 的開發簽章及 thumbprint 清理步驟處理新 MSIX，再使用 `test_msix_install.ps1 -IdentityName CloudHime.QtModified` 驗證 AUMID 啟動。獨立 identity 會有獨立設定目錄；不要為此移除或改動現有 Store 安裝。完整驗收仍須實際操作修改版 GUI 與套件身分下的 OCR／翻譯，記錄版本、產物雜湊、結果及清理。這是由現有封裝器推導的操作路徑，目前尚無自編 Qt 修改版 MSIX 的完整功能驗收，不作法律合規或已通過的聲稱。

## 軌道 B：Microsoft Store 正式發行

Store 路徑要求 Partner Center 已保留的產品 identity。`-StoreRelease` 必須搭配本機未納入版控的 `packaging/store-identity.local.json`；schema 1 欄位為 `identity_name`、`publisher`、`publisher_display_name` 與 `package_family_name`。檔案不能提交或貼入 issue。Builder 會拒絕 development、CI、test、example、placeholder publisher，以及不符 identity prefix 的 package family name。

版本需為四段數字且各段不超過 65535；Store 的第四段 revision 必須為 `0`。每次上傳使用 Partner Center 尚未使用且高於已發行版本的版本號。例如既有私人群組版本為 `0.1.1.0`，後續版本須依 Partner Center 的實際狀態選更高版本；不可重用已上傳版本，也不要只遞增第四段。

確認 T55 的版本設定及既有 Store 狀態，並用本輪來源重建且驗證 dist。Submission 3 已用過 `0.1.2.0`，請輸入經後台核對的新版本，使用專屬建置目錄。

```powershell
$storeVersion = Read-Host '輸入已核對且未使用的四段 Store 版本號'
$run = "build/msix-store-$storeVersion"
pwsh -File packaging/build_msix.ps1 `
  -StoreRelease `
  -StoreIdentityConfigPath packaging/store-identity.local.json `
  -DistDir dist/CloudHime `
  -OutputDir "$run/output" `
  -Version $storeVersion `
  -CreateUpload
```

建置需要 Windows SDK `makeappx.exe`。產物為 `.msix` 及手動組成、內含該 MSIX 的 `.msixupload`；Store 路徑輸入是未簽名套件。Builder 不會代替 Microsoft Store 簽署，也不會提交 Partner Center。上傳後的 Microsoft re-signing、認證、發布與安裝更新由 Partner Center／Store 流程完成；未取得該流程證據前，不宣稱已簽署、通過認證或發布。

`build_msix.ps1` 在打包前執行 release dist 驗證；Store identity 或版本 guard、dist preflight、SDK 或打包任一失敗都應視為未完成。它在失敗時會移除此次目標套件／upload 檔與暫存目錄，但不會修復 dist；為避免碰到舊檔，必須為每次執行指定新的專屬 `OutputDir`，不要讓不同建置同時執行。檢查設定、版本與失敗階段後，使用新目錄重跑；不要手動把開發簽章套件改成 Store 輸入。

## 歷史驗收快照

以下紀錄依日期倒序排列，僅適用於當時的套件、受眾與價格。2026-10-20 對帳時，0.1.2.0 候選仍在 Submission 3 草稿，提交認證按鈕停用。來源 CI147 八項必要檢查成功，兩項手動 frozen 跳過。稅務個人識別碼格式問題已向 Microsoft 補件。詳見[當日收尾紀錄](reviews/2026-10-20-store-closeout.md)。

截至 2026-10-07，0.1.2.0 候選的 host frozen import／OCR／CPU vision／GUI 檢查通過；全新 Windows Sandbox 的安裝、合成設定更新保留、副本 import／CPU vision、Qt 載入與 AUMID 啟動亦通過。完整 WACK 總判定 PASS：13 個必要測項全部通過，9 個選用測項通過、2 個選用測項失敗；不代表全部測項或 Windows S 模式相容。沙箱 Windows OCR 尚未通過，獨立原生 MSIX／真正 AUMID 對照亦在辨識階段回傳 E_FAIL，根因未定。獨立三席與仲裁已完成，未查證出需修補的程式碼缺陷；正式評論仍因驗收缺口而 blocked。四語 Gemini 行銷文案與額外條款已保存至商店草稿。0.1.2.0 候選已上傳並保存至 Submission 3 草稿，重開核對版本／x64／最低 Windows 版本一致；後台保留 runFullTrust 審核警告，尚未送認證或發布。最終 GUI 完整操作、真實設定升級、乾淨 Windows OCR 及 Store 認證仍待完成。完整證據與限制見[本輪驗收紀錄](reviews/2026-10-07-release-integrity.md)。Microsoft Store 正式現行版本仍為 `0.1.1.0`。

以下內容是截至 2026-10-05 的歷史快照，不代表目前 Store／GitHub 發行狀態。當時主機私人 Store 版仍為 `0.1.1.0`。產品候選固定於來源 `fe88bab940c02c7e271fefeea557bc004cb9d580`，位於 `output/store-release-20261005-gemini-copy/`；10/03 的候選是歷史產物，不用來接續本輪發行。該候選已通過 frozen import、Windows OCR 兩行、CPU Vision 1/1、GUI 啟動存活與 full provenance 驗證；隔離環境的合成 LocalState 更新保留、全新安裝／啟動／移除也已通過。

正式 SDK 隔離環境的完整 WACK 已取得 exit 0、`OVERALL_RESULT=PASS`、`PARTIAL_RUN=FALSE`；13 個 required 測項全 PASS。另有 10 個 optional PASS、1 個 optional FAIL：blocked executable 掃描器回報 `OverflowException`，未定位觸發檔案。這不是全部測項通過或 Windows S 模式相容的證據；[Microsoft 的 Desktop Bridge 規則](https://learn.microsoft.com/en-us/windows/uwp/debug-test-perf/windows-desktop-bridge-app-tests)以 required 測項決定總判定。完整報告、來源／產物雜湊及限制見 [10/05 驗收紀錄](reviews/2026-10-05-wack-critique.md)。

2026 年 10 月該次四席正式評論保留 `limited`。當時未完整驗收 GUI 操作、真實使用設定升級、Partner Center 認證與實際 Store 更新。該次紀錄只適用當時的 0.1.2.0，現況見本頁開頭。

## 公開更新的驗收順序

每個版本分開保留驗收證據。撤回的 0.1.2.0、先前候選檔與正式送審包各自核對，不能沿用其他套件的通過紀錄。

1. 使用與套件逐檔比對過的凍結程式檢查匯入、Windows OCR、漫畫框與橫直排、設定頁、CPU／GPU 本機看圖及關閉流程。合成圖、模擬翻譯、人工桌面操作與真實翻譯品質分開記錄。
2. 在獨立測試環境驗證實際使用設定的升級保留；既有合成 LocalState 雜湊相同只證明合成資料保留。不要用自簽測試包覆蓋主機 Store 安裝。
3. 上傳前核對產品身分、版本及原始 MSIX 與上傳封裝內檔案的 SHA-256。在 Partner Center 確認最終檔名、裝置覆蓋、舊檔移除、公開可搜尋、各市場免費及通過即發佈。確認能力申請與四份刊登內容後只送件一次。
4. 以後台確認預處理、認證、發佈結果，再核對公開商店頁與實際取得情形。將商店可見性、安裝或更新成功、使用者真實設定保留與本機測試分列。未完成的驗收保留於 CH-T55。
