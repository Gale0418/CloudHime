# CloudHime 使用與開發指南

[回首頁](../README.md) · [歷史驗收紀錄](AUDIT_HISTORY.md)

## 核心特色

- **留在原畫面閱讀**：翻譯結果以透明覆蓋泡泡呈現，支援全螢幕掃描與拖曳框選。
- **辨識方式可調整**：可使用 Windows OCR，並可視需要安裝其他 OCR 引擎；支援的辨識方式依安裝內容而異。
- **翻譯引擎自己選**：從設定頁選 Google 翻譯、本機 Gemma、線上 Gemma 或 Luna，並查看目前設定與可用狀態。
- **漫畫譯文方向**：在「設定 → 擷取與顯示 → 譯文方向」選橫排、自動或直排。自動會讓中日文為主的高窄氣泡採直排；英文為主時橫排。直排支援右至左欄序、標點、英數及複合表情；空間不足會改回橫排，浮雕模式沿用原本排版。舊設定仍預設橫排。
- **作品專屬小本本**：輸入作品名稱或公開網址，搜尋公開資料並整理角色、專名與背景；候選內容經你確認後存到本機，由你選擇啟用，供支援的 AI 翻譯參考。建立小本本時需要網路連線。
- **本機或雲端皆可**：本機模型在裝置上執行；使用線上引擎前可先了解哪些內容會送往服務供應者。

線上 API 可能依供應商內容政策拒絕部分或敏感內容；需要時可切換本機翻譯，實際輸出效果仍取決於模型能力。

---

Windows OCR 的辨識語言取決於 Windows 已安裝的 OCR 語言資源；Microsoft 官方支援的桌面執行方式須具備 MSIX 套件身分。自行從原始碼建置時，請依[雙軌發行手冊](release-two-track.md)建立與安裝 MSIX；單獨複製 EXE 或直接執行 Python 的 OCR 結果，不能視為所有乾淨機都可用的保證。[Microsoft 官方說明](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr?view=winrt-26100)

CloudHime 適合快速理解畫面文字，尤其是你想繼續留在原本的遊戲、漫畫閱讀器或應用程式裡時。它是閱讀輔助工具，不能取代專業翻譯或保證每段文字都能正確辨識、翻譯。

字體很小、低對比、背景複雜、特效字或文字排列特殊時，OCR 可能漏字或辨識錯誤；翻譯也可能失去角色語氣、上下文或專有名詞。顯示縮放、擷取範圍和所選引擎都會影響結果。重要內容請回看原文核對。

## ⚙️ 運作方式與資料去向

1. **擷取**：抓取指定區域的畫面。
2. **辨識**：交給 Windows OCR 或你額外安裝的引擎處理。
3. **翻譯**：依你選擇的引擎，在本機處理，或將文字／影像送往相應的線上服務。
4. **顯示**：將結果以透明泡泡的形式貼回螢幕。

區域掃描會依流程進行影像前處理與文字辨識；選用支援圖片輸入的引擎時，也可將擷取畫面交由該服務直接理解。不同引擎的輸入方式不同。

### 翻譯引擎怎麼選？

| 引擎 | 需要金鑰 | 內容處理方式 |
| --- | --- | --- |
| Google 翻譯 | 不需要 | 需網路，將待翻譯文字送往 Google 翻譯服務。 |
| 本機 Gemma | 不需要雲端金鑰 | 在本機使用 Gemma 模型；首次使用時可能需要下載模型檔。 |
| 線上 Gemma | Google API Key | 依功能送出辨識文字或畫面影像至 Google。共用一把金鑰，可在兩個 Gemma 模型間選擇。 |
| Luna | OpenAI API Key | 支援文字與圖片輸入，請求會送往 OpenAI 服務。 |

免金鑰的 Google 翻譯使用非正式網頁介面，不是 Google Cloud Translation API；可用性不受保證，可能因流量限制而暫時無法翻譯。商用前請自行確認適用的服務條款。

本機 OCR 與本機模型可在裝置上處理內容；即使選了本機模型，啟用雲端 OCR 或設定其他電腦上的模型端點，仍會送出相應內容。線上翻譯或圖片理解會將相應文字、影像及提示送往所選服務。CloudHime 無法決定第三方服務如何保存或使用請求資料。API 金鑰以 Windows DPAPI 使用者範圍保護後存於本機。詳情請閱讀[隱私權政策](PRIVACY.md)。

---

## 📦 如何開始？

### 第一次翻譯

1. 開啟 CloudHime。Google 翻譯不需要 API Key；若要使用其他引擎，按主窗的「設定」進入「翻譯引擎」，查看各引擎的金鑰需求與狀態。
2. 按「框選翻譯」，拖曳圈出文字後放開滑鼠，程式會直接翻譯。按 Esc 或選取太小的範圍會取消，恢復原字幕與先前掃描／暫停狀態；不會送出這次框選的翻譯。
3. 想重翻同一範圍，按主按鈕；繁中介面會顯示「翻成繁體中文」。要翻整個畫面，先選「全螢幕」再按主按鈕。需要金鑰但尚未設定時，按鈕會改為「設定翻譯引擎」。按鈕倒數只表示再次操作前的等待時間。
4. 需要持續翻譯時，選擇間隔再開啟「自動掃描」，先處理目前畫面，完成後才開始倒數下一次；若有翻譯正在進行或操作冷卻，會先等候。運作中的按鈕會顯示「暫停」及距離下次掃描的倒數，或翻譯中的狀態；倒數不會蓋掉狀態列的錯誤訊息。想慢慢讀完時，按「暫停」會取消目前掃描並保留畫面上已顯示的字幕，再按「繼續自動掃描」會立即處理目前畫面，之後按原間隔繼續。暫停期間也能調整間隔或按主按鈕翻譯一次。按「停止」會取消目前翻譯並清除字幕；主窗有焦點時也可以按 Esc。

翻譯目標跟隨介面語言：英文介面翻成英文、日文介面翻成日文、繁體中文介面翻成繁體中文；可在設定切換介面語言。來源已是目標語言時，文字可能保持原樣。

同時玩遊戲或執行其他工作時，本機模型會與它們共用 CPU 與記憶體，載入和翻譯可能更久。CPU-only 會把本機推論交給 CPU，並非低負載模式。等模型顯示就緒後再翻譯；想先閱讀目前字幕，可以暫停自動掃描，讀完再繼續。

### 遇到問題時

- **沒有辨識到文字：** 放大原畫面，再按「框選翻譯」圈一小段清楚、完整的文字；也可改試全螢幕掃描。小字、低對比、複雜背景或特殊字體都可能影響辨識。
- **Windows OCR 無法啟動：** 它需要 Windows 已安裝的 OCR 語言套件。請在 Windows 設定安裝想辨識語言的 OCR 功能，或切換其他可用的 OCR 引擎；英文引擎可用不代表也能辨識日文。
- **遇到限流：** 先停止連續重試，查看主窗的引擎狀態；供應者恢復可用後再試，或到「設定」切換至狀態可用的引擎。線上引擎的額度由服務供應者管理。
- **模型尚未就緒：** 到「設定」→「翻譯引擎」查看狀態並完成畫面指出的準備；例如補上所需 API Key，或等待首次下載的本機模型完成。若仍無法使用，可先切換到另一個已可用的引擎。

「框選翻譯」會先暫停原本的掃描流程；選好範圍後翻譯一次，需要持續掃描時再開啟「自動掃描」。取消框選會恢復先前狀態：原本正在掃描就繼續，原本暫停就維持暫停。

設定中的引擎選擇會即時套用；需要金鑰的引擎請依畫面提示完成設定。關閉設定不會撤銷已套用的選項；若新引擎尚未完成必要設定，CloudHime 會保留原本的引擎。主窗可用 `Ctrl+,` 開啟設定，設定窗可用 `Ctrl+S` 儲存、`Esc` 關閉。

結束程式時若一般設定無法儲存，可選擇返回重試，或放棄未儲存變更後結束；金鑰儲存失敗時會保留視窗，讓你先處理問題。

## 開發環境

請從專案根目錄執行 `app\install.bat` 和 `run.bat`。以下開發、測試與建置指令均在 `app/` 內執行。

### 開發說明

- **打包**：使用 `build_exe.bat` 進行 PyInstaller 打包。
- **擴充**：支援透過 `ocr_backend_installer.py` 動態安裝額外的 OCR 堆疊。
- **隱私**：請勿將你的 `google_api_key` 或個人設定檔推送到公開倉庫。

---

有使用回饋或遇到問題，可到[專案支援頁](https://github.com/Gale0418/CloudHime/issues)回報。GitHub issue 是公開的，請勿貼上 API Key、私人畫面或其他個人資料。

## 開發者導引 (Developer Guide)

本專案採用模組化架構，主要分為以下幾個核心層級：

- `CloudHime.py`: 應用程式的進入點（Entry Point），負責初始化 QApplication 並掛載主控台介面。
- `cloudhime_core.py`: 核心業務邏輯層。包含獨立的文字處理、語言偵測、OCR 結果整併等不依賴 UI 的純函式與物件。
- `cloudhime_workers.py`: 背景處理層。包含負責重度運算（如 `OCRWorker`）與外部 API 呼叫的 QRunnable / QThread 類別，避免阻塞主執行緒。
- `cloudhime_ui.py`: 介面展示層。所有 PyQt / PySide6 的視覺元件（包含 `Controller`, `OverlayWindow`, `SettingsWindow` 等）皆定義於此。

### 如何執行測試

專案使用 `pytest` 與 `pytest-qt` 進行單元測試與 UI 冒煙測試，並已加入 GitHub Actions CI workflow。執行方式如下。

1. 確保已安裝測試相依套件：
   ```bash
   pip install pytest pytest-qt
   ```
2. 在 `app/` 下執行測試（CI / 無頭環境請加上 `QT_QPA_PLATFORM=offscreen`）：
   ```bash
   python -m pytest -q tests
   ```
   此指令會執行全部測試；目前單一程序混跑 Qt 案例仍有未定根因的 native crash 紀錄。Windows UI 回歸請沿用 CI 的分檔隔離方式，啟用開發環境後執行：

   ```powershell
   ./ci/run_pytest.ps1 -TestFiles tests/test_product_experience.py,tests/test_cloudhime_ui_smoke.py,tests/test_reading_overlay.py -IsolateUi
   ```

舊開發工具 `download_task5.py` 現在需要固定 runtime tag、ZIP 名稱、預期 SHA-256 與來源 commit；先執行 `python download_task5.py --help` 查看必要參數。它沿用安全 runtime fetcher，驗證整包後才解壓，不再自行抓取 latest；projector 使用既有固定 revision 與雜湊。一般使用者仍依上方的安裝／啟動流程操作。

### Online Provider 驗證邊界

- Online Gemma 使用同一把 API key，UI 只呈現遮罩與兩個模型狀態：`gemma-4-26b-a4b-it`、`gemma-4-31b-it`；Luna 支援文字與圖片請求。
- Provider 只在明確的 404／429／503 且尚未產生串流輸出時輪替；timeout、網路錯誤與已輸出後的失敗不重播，避免重複計費或重複 side effect。
- Live smoke 的憑證只能以暫時程序環境提供，禁止寫入 settings、log、截圖、passport 或 repository；外部 quota、Store／WACK、clean-machine 與 Research 仍是獨立 gate。
- 可追溯證據：`output/mission-center-evidence/ch-t109-luna-vision-20260909.md`、`output/mission-center-evidence/ch-t110-ui-20260909.md`、`output/mission-center-evidence/ch-t112-regression-visual-20260909.md`。

### OCR 準確度基準

- `benchmarks/ocr_accuracy_cases.json` 目前收錄 25 個由 `example/` 截圖整理出的 seed benchmark case，涵蓋英文段落、介面標題、日文 / 中文短句與混合 UI 文本。
- 可用以下指令重跑目前的 OCR 基準：
  ```bash
  python ocr_benchmark.py benchmarks/ocr_accuracy_cases.json
  ```
- 這份 seed dataset 的目的不是宣稱現在全部辨識都正確，而是讓後續 OCR 合併、字典修正與 fallback 微調都有固定對照組。

### 速度基準

- `speed_benchmark.py` 會使用同一份 seed case，分段量測 OCR 後處理、翻譯 prompt / cache 準備，以及氣泡 render layout。
- 可用以下指令重跑目前的本機速度基準：
  ```bash
  python speed_benchmark.py benchmarks/ocr_accuracy_cases.json
  ```
