"""台股生技醫療業每日重大訊息雲端存檔腳本（供 GitHub Actions 免費排程使用）。

原則：
- 零外部套件依賴，僅用 Python 3 標準函式庫。
- 僅呼叫證交所與櫃買中心官方免費 OpenAPI（政府資料開放授權條款第 1 版）：
  - 上市公司清單：t187ap03_L / 上市每日重大訊息：t187ap04_L
  - 上櫃公司清單：mopsfin_t187ap03_O / 上櫃每日重大訊息：mopsfin_t187ap04_O
  - 興櫃公司清單：mopsfin_t187ap03_R
- 只保留生技醫療業（產業別 22）公司與其重大訊息，每日合併寫入 archive/YYYY/YYYY-MM-DD.json。
  同一天多次執行（例如 14:30、18:30、23:30 台北時間）會自動合併去重，不覆蓋早先抓到的公告。
"""
import argparse
import hashlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import ssl
import sys
import time
import urllib.request

TWSE_ANN = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
TWSE_CO = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_ANN = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"
TPEX_CO = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
ESB_CO = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R"

TW_TZ = timezone(timedelta(hours=8))
UA = "PharmaIntel-TW-Archive/1.0 (OpenData Biotech Research)"


def get_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    ctx = ssl.create_default_context()
    for wait in (5, 20, None):  # 官網偶爾逾時、斷線或回 5xx：等一下再試，共三次
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read()
            break
        except OSError as ex:
            if wait is None or getattr(ex, "code", 500) < 500:  # 4xx 重試也沒用
                raise RuntimeError(f"抓取失敗：{url}（{ex}）") from ex
            time.sleep(wait)
    rows = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"來源清單未確認：{url}")
    return rows


def roc(d):
    """1151202 -> 2026-12-02；支援 8 碼西元並驗證日曆合法性。"""
    d = str(d or "").strip()
    if len(d) < 7 or not d.isdigit():
        return None
    yr = int(d[:-4])
    if len(d) == 8 and yr >= 1912:
        pass
    elif len(d) <= 7:
        yr += 1911
    else:
        return None
    try:
        return datetime(yr, int(d[-4:-2]), int(d[-2:])).strftime("%Y-%m-%d")
    except ValueError:
        return None


def norm_company(x, market):
    if market == "TWSE":
        return [
            market,
            (x.get("公司代號") or "").strip(),
            (x.get("公司簡稱") or "").strip(),
            (x.get("英文簡稱") or "").strip(),
            (x.get("產業別") or "").strip(),
            (x.get("公司名稱") or "").strip(),
        ]
    return [
        market,
        (x.get("SecuritiesCompanyCode") or "").strip(),
        (x.get("CompanyAbbreviation") or "").strip(),
        "",
        (x.get("SecuritiesIndustryCode") or "").strip(),
        (x.get("CompanyName") or "").strip(),
    ]


def norm_ann(x, market):
    subj = (x.get("主旨 ") or x.get("主旨") or "").replace("\r", "")
    return {
        "market": market,
        "code": (x.get("公司代號") or x.get("SecuritiesCompanyCode") or "").strip(),
        "name": (x.get("公司名稱") or x.get("CompanyName") or "").strip(),
        "subject": subj.strip(),
        "body": (x.get("說明") or "").replace("\r", ""),
        "date": roc(x.get("發言日期")),
        "time": str(x.get("發言時間") or "").strip(),
        "fact_date": roc(x.get("事實發生日")),
        "clause": (x.get("符合條款") or "").strip(),
    }


def _ann_key(a):
    return a.get("official_ref") or hashlib.sha256(
        json.dumps(a, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def valid_day(day):
    try:
        return datetime.strptime(day, "%Y-%m-%d").date().isoformat() == day
    except (ValueError, TypeError):
        return False


def save_snapshot(out_dir, companies, announcements, now=None):
    """將抓到的生技公司清單與重大訊息依發言日期合併寫入 archive/YYYY/YYYY-MM-DD.json 與 index.json。"""
    out = Path(out_dir)
    now = now or datetime.now(TW_TZ)
    today_s = now.strftime("%Y-%m-%d")
    biotech_cos = [c[:4] + [c[5]] for c in companies if len(c) >= 6 and c[4] == "22" and c[1]]
    biotech_codes = {c[1] for c in biotech_cos}

    if not biotech_codes:
        raise ValueError("生技公司名單為空")
    idx_path = out / "index.json"
    prev_dates = []
    if idx_path.exists():
        index = json.loads(idx_path.read_bytes())
        if (not isinstance(index, dict) or not isinstance(index.get("dates"), list)
                or not all(valid_day(d) and (out / d[:4] / (d + ".json")).is_file()
                           for d in index["dates"])):
            raise ValueError("索引損壞或缺少已索引日期，停止更新")
        prev_dates = index["dates"]
    by_date = {}
    skipped_no_date = 0
    for a in announcements:
        if a.get("code") not in biotech_codes:
            continue
        dt = a.get("date")
        if not dt:
            skipped_no_date += 1
            continue
        if not valid_day(dt) or dt > today_s:
            raise ValueError("公告日期異常")
        by_date.setdefault(dt, []).append(a)
    if skipped_no_date and by_date:
        raise ValueError("公告日期不齊，不合併部分資料")
    if today_s not in by_date and now.weekday() < 5:
        by_date[today_s] = []

    pending = []
    written = []
    for dt, new_anns in sorted(by_date.items()):
        if len(dt) != 10 or dt[4] != "-":
            continue
        yr_dir = out / dt[:4]
        yr_dir.mkdir(parents=True, exist_ok=True)
        path = yr_dir / f"{dt}.json"
        existing = {}
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except Exception as ex:
                raise ValueError(f"既有歸檔 JSON 損壞，拒絕清空覆寫：{path}") from ex
            if (not isinstance(existing, dict) or existing.get("date") != dt
                    or not isinstance(existing.get("companies"), list)
                    or not existing["companies"]
                    or not isinstance(existing.get("announcements"), list)
                    or not all(isinstance(row, dict) and row.get("date") == dt and row.get("code")
                               for row in existing["announcements"])):
                raise ValueError(f"既有歸檔結構異常：{dt}")
            if skipped_no_date:
                continue  # 缺日的診斷紀錄不得覆寫既有備份
        merged = {}
        for a in (existing.get("announcements") or []) + new_anns:
            merged[_ann_key(a)] = a
        anns_sorted = sorted(merged.values(), key=lambda x: (x.get("date") or "", x.get("time") or "", x.get("code") or "", x.get("subject") or ""))
        cos_sorted = sorted(biotech_cos, key=lambda c: (c[0], c[1]))
        # 若內容完全相同就不重寫檔案，避免 Git 產生無意義提交
        prev_anns = existing.get("announcements") or []
        prev_cos = existing.get("companies") or []
        if path.exists() and existing.get("complete") is True and prev_anns == anns_sorted and prev_cos == cos_sorted:
            continue
        payload = {
            "schema_version": 2,
            "date": dt,
            "complete": not skipped_no_date,
            "fetched_at": now.replace(microsecond=0).isoformat(),
            "companies": cos_sorted,
            "announcements": anns_sorted,
        }
        pending.append((path, payload))
    for path, payload in pending:
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp_path.replace(path)
        written.append(str(path))

    all_dates = sorted(
        p.stem for p in out.glob("*/*.json")
        if valid_day(p.stem) and p.parent.name == p.stem[:4]
    )
    if written or prev_dates != all_dates or not idx_path.exists():
        idx_payload = {
            "schema_version": 1,
            "updated_at": now.replace(microsecond=0).isoformat(),
            "dates": all_dates,
        }
        tmp = idx_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(idx_payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.replace(idx_path)
    return {"written": written, "biotech_companies": len(biotech_cos), "dates_total": len(all_dates), "skipped_no_date": skipped_no_date}


def fetch_and_save(out_dir="archive"):
    twse_co, tpex_co, esb_co = get_json(TWSE_CO), get_json(TPEX_CO), get_json(ESB_CO)
    if not twse_co or not tpex_co or not esb_co:
        raise ValueError("公司清單回傳空陣列，拒絕寫入不完整備份")
    cos = (
        [norm_company(x, "TWSE") for x in twse_co]
        + [norm_company(x, "TPEx") for x in tpex_co]
        + [norm_company(x, "ESB") for x in esb_co]
    )
    twse_ann, tpex_ann = get_json(TWSE_ANN), get_json(TPEX_ANN)
    if not all(c[1] and c[4] for c in cos):
        raise ValueError("公司代號或產業欄位異常")
    if not twse_ann or not tpex_ann:
        raise ValueError("上市或上櫃重訊來源為空，拒絕標記為完整備份")
    anns = (
        [norm_ann(x, "TWSE") for x in twse_ann]
        + [norm_ann(x, "TPEx") for x in tpex_ann]
    )
    if not all(a["code"] and a["date"] and a["subject"] for a in anns):
        raise ValueError("公告缺少代號、日期或主旨")
    return save_snapshot(out_dir, cos, anns)


def main():
    ap = argparse.ArgumentParser(description="備份當日台股生技醫療業官方重大訊息 JSON")
    ap.add_argument("--out", default="archive", help="輸出資料夾（預設 archive）")
    args = ap.parse_args()
    st = fetch_and_save(args.out)
    print(json.dumps(st, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
