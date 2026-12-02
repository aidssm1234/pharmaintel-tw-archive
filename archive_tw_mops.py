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
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import ssl
import sys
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
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8-sig", errors="replace"))


def roc(d):
    """1151202 -> 2026-12-02"""
    d = str(d or "").strip()
    if len(d) < 7 or not d.isdigit():
        return None
    return f"{int(d[:-4]) + 1911}-{d[-4:-2]}-{d[-2:]}"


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
    return (a.get("market", ""), a.get("code", ""), a.get("date", ""), a.get("time", ""), a.get("subject", ""))


def save_snapshot(out_dir, companies, announcements, now=None):
    """將抓到的生技公司清單與重大訊息依發言日期合併寫入 archive/YYYY/YYYY-MM-DD.json 與 index.json。"""
    out = Path(out_dir)
    now = now or datetime.now(TW_TZ)
    today_s = now.strftime("%Y-%m-%d")
    biotech_cos = [c[:4] + [c[5]] for c in companies if len(c) >= 6 and c[4] == "22" and c[1]]
    biotech_codes = {c[1] for c in biotech_cos}

    by_date = {}
    for a in announcements:
        if a.get("code") not in biotech_codes:
            continue
        dt = a.get("date") or today_s
        by_date.setdefault(dt, []).append(a)
    if today_s not in by_date and now.weekday() < 5:
        by_date[today_s] = []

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
            except Exception:
                existing = {}
        merged = {}
        for a in (existing.get("announcements") or []) + new_anns:
            merged[_ann_key(a)] = a
        anns_sorted = sorted(merged.values(), key=lambda x: (x.get("date") or "", x.get("time") or "", x.get("code") or "", x.get("subject") or ""))
        cos_sorted = sorted(biotech_cos, key=lambda c: (c[0], c[1]))
        # 若內容完全相同就不重寫檔案，避免 Git 產生無意義提交
        prev_anns = existing.get("announcements") or []
        prev_cos = existing.get("companies") or []
        if path.exists() and prev_anns == anns_sorted and prev_cos == cos_sorted:
            continue
        payload = {
            "schema_version": 1,
            "date": dt,
            "fetched_at": now.replace(microsecond=0).isoformat(),
            "companies": cos_sorted,
            "announcements": anns_sorted,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        written.append(str(path))

    all_dates = sorted(
        p.stem for p in out.glob("*/*.json")
        if len(p.stem) == 10 and p.stem[4] == "-"
    )
    idx_path = out / "index.json"
    prev_dates = []
    if idx_path.exists():
        try:
            prev_dates = json.loads(idx_path.read_text(encoding="utf-8")).get("dates") or []
        except Exception:
            prev_dates = []
    if written or prev_dates != all_dates or not idx_path.exists():
        idx_payload = {
            "schema_version": 1,
            "updated_at": now.replace(microsecond=0).isoformat(),
            "dates": all_dates,
        }
        idx_path.write_text(json.dumps(idx_payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"written": written, "biotech_companies": len(biotech_cos), "dates_total": len(all_dates)}


def fetch_and_save(out_dir="archive"):
    cos = (
        [norm_company(x, "TWSE") for x in (get_json(TWSE_CO) or [])]
        + [norm_company(x, "TPEx") for x in (get_json(TPEX_CO) or [])]
        + [norm_company(x, "ESB") for x in (get_json(ESB_CO) or [])]
    )
    anns = (
        [norm_ann(x, "TWSE") for x in (get_json(TWSE_ANN) or [])]
        + [norm_ann(x, "TPEx") for x in (get_json(TPEX_ANN) or [])]
    )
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
