# 雲朵翻譯姬 CloudHime

在 Windows 上框選漫畫或遊戲對話，譯文就會浮在原畫面上。想慢慢讀劇情，可以固定對話框範圍，開啟自動掃描，讀到一半隨時暫停。

| 漫畫閱讀 | 遊戲介面 | 角色對話 |
| :---: | :---: | :---: |
| ![Manga Example](https://pimg.1px.tw/blog/gale/album/101348418/848177067123312065.png) | ![Game UI Example](https://pimg.1px.tw/blog/gale/album/101348418/848177072458466684.png) | ![Game Dialogue Example](https://pimg.1px.tw/blog/gale/album/101348418/848177076325617017.png) |

- **作品專屬小本本**　輸入作品名稱或網址，從公開資料整理人名、術語和背景。確認後存到本機，讓支援的 AI 翻譯參考同一份設定。
- **看圖翻譯**　遇到手寫字或複雜背景，框選局部，讓支援圖片的模型直接讀圖。漫畫的高窄對話框還能自動切換直排。

## 開始使用

**CloudHime 本體免費，無須訂閱。** 0.1.3.0 公開版已送交微軟審核，通過後可從 [Microsoft Store](https://apps.microsoft.com/detail/9NH4B9GQ86FL) 免費安裝。商店版包含執行環境與本機 Gemma 模型，更新由商店處理。

GitHub 提供原始碼，沒有官方 EXE。想自行執行，請依下列步驟安裝。

1. 下載並解壓縮[原始碼](https://github.com/Gale0418/CloudHime/archive/refs/heads/main.zip)，確認 Windows 的 `python` 指令可用，建議使用 Python 3.10 x64。
2. 雙擊 `app\install.bat` 安裝相依套件。完成後回到最外層，雙擊 `run.bat`。
3. 在「設定 → 翻譯引擎」選擇引擎。按「框選翻譯」，圈住一段文字，放開滑鼠就會翻譯。目標語言跟隨介面語言。

Google 翻譯免金鑰，會連網傳送文字。線上 AI 可能傳送截圖並產生 API 費用。若想讓畫面留在電腦上，請搭配本機 OCR 與本機 Gemma，首次使用需準備模型。Windows OCR 需要對應語言資源，從原始碼執行時也可能受 MSIX 套件身分限制。

[使用與疑難排解](docs/guide.md) · [隱私說明](docs/PRIVACY.md) · [建置與發行](docs/release-two-track.md) · [回報問題](https://github.com/Gale0418/CloudHime/issues)

## 授權

[個人使用授權](LICENSE)適用於新版有權授權的新增與修改內容。個人可免費建置、修改及非商業自用。含新版受限內容的程式若要另行散布或商用，須先取得許可。[舊版](https://github.com/Gale0418/CloudHime/tree/7e35292cc3721866d609c5b9b9d18013563655b9)已有的 Apache 2.0 權利與第三方授權仍有效。[第三方元件與模型](app/THIRD_PARTY_NOTICES.md)各自適用原有條款。
