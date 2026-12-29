import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import archive_tw_mops as m


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.now = m.datetime(2026, 12, 17, tzinfo=m.TW_TZ)
        self.cos = [["TWSE", "1234", "x", "", "22", "x"]]
        self.row = dict(code="1234", date="2026-12-17", subject="a", market="TWSE")
        self.day = self.out / "2026/2026-12-17.json"

    def save(self, *rows):
        return m.save_snapshot(self.out, self.cos, list(rows), self.now)

    def test_calendar(self):
        self.assertEqual(m.roc("1151217"), m.roc("20261217"))
        self.assertIsNone(m.roc("1150230"))
        for dt in ("2026-02-30", "2026-12-18"):
            with self.assertRaises(ValueError):
                self.save(dict(self.row, date=dt))
        self.assertFalse(self.day.exists())

        missing = dict(self.row, date=None)
        self.assertEqual(self.save(missing)["skipped_no_date"], 1)
        self.assertFalse(json.loads(self.day.read_bytes())["complete"])
        self.save(self.row)
        before = self.day.read_bytes()
        self.save(missing)
        self.assertEqual(before, self.day.read_bytes())
        with self.assertRaises(ValueError):
            self.save(missing, self.row)

    def test_merge_and_repeat(self):
        self.save(self.row)
        self.save(dict(self.row, subject="b"))
        self.assertEqual(self.save(self.row)["written"], [])
        self.assertEqual(len(json.loads(self.day.read_bytes())["announcements"]), 2)

    def test_preserve_damage(self):
        self.save(self.row)
        for file in (self.out / "index.json", self.day):
            orig = file.read_bytes()
            for bad in (b"{", b"{}", b"[]"):
                file.write_bytes(bad)
                with self.assertRaises(ValueError):
                    self.save(dict(self.row, subject="b"))
                self.assertEqual(file.read_bytes(), bad)
            file.write_bytes(orig)
        self.assertEqual(len(json.loads(self.day.read_bytes())["announcements"]), 1)

    def _get(self, *replies):
        with patch.object(m.urllib.request, "urlopen", side_effect=replies) as op, patch.object(m.time, "sleep") as nap:
            try:
                return m.get_json("https://example.test/x"), op.call_count, nap.call_count
            except (RuntimeError, ValueError) as ex:
                return ex, op.call_count, nap.call_count

    def test_retry_connection_trouble(self):
        err = lambda code: urllib.error.HTTPError("u", code, "x", {}, None)
        ok = lambda: io.BytesIO(b'[{"a": 1}]')
        for bad in (err(525), TimeoutError("read"), urllib.error.URLError(ConnectionResetError(104, "reset"))):
            self.assertEqual(self._get(bad, ok()), ([{"a": 1}], 2, 1))
        self.assertEqual(self._get(err(525), err(502), ok()), ([{"a": 1}], 3, 2))
        out = self._get(err(525), err(525), err(525))
        self.assertIsInstance(out[0], RuntimeError)
        self.assertIn("example.test", str(out[0]))  # 訊息要看得出是哪個網址
        self.assertEqual(out[1:], (3, 2))
        self.assertEqual(self._get(err(404))[1:], (1, 0))
        self.assertEqual(self._get(io.BytesIO(b'{}'))[1:], (1, 0))  # 內容不對就停，不重試

    def test_missing_sources(self):
        co = [{"公司代號":"1234","產業別":"22"}]
        otc = [{"SecuritiesCompanyCode":"5678","SecuritiesIndustryCode":"22"}]
        ann = [{"公司代號":"1234","主旨":"公告","發言日期":"1151217"}]
        for inputs in (([],otc,otc,ann,ann), (co,otc,otc,[],ann),
                       (co,otc,otc,[],[]), (co,otc,otc,[{}],ann),
                       ([{}],otc,otc,ann,ann)):
            with patch.object(m, "get_json", side_effect=inputs), self.assertRaises(ValueError):
                m.fetch_and_save(self.out)
        self.assertFalse(list(self.out.iterdir()))
