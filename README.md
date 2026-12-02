# 台股生技重大訊息每日官方存檔（PharmaIntel 備援庫）

本儲存庫透過免費 GitHub Actions，每個交易日（週一至週五 14:30、18:30、23:30 台北時間）呼叫證交所與櫃買中心官方免費 OpenAPI，將生技醫療業（產業別 22）每日重大訊息存成 JSON（`archive/YYYY/YYYY-MM-DD.json`）。

- 資料來源：證交所 OpenAPI（`t187ap04_L`、`t187ap03_L`）與櫃買中心 OpenAPI（`mopsfin_t187ap04_O`、`mopsfin_t187ap03_O`、`mopsfin_t187ap03_R`），政府資料開放授權條款第 1 版。
- 搭配本機 PharmaIntel：在 `settings.ini` 的 `[tw_archive]` 填入本庫的 `archive` 網址即可於漏抓交易日時自動補齊。
