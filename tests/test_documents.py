"""Document (spreadsheet/PDF/Office/text) upload: POST /api/chat/document and the note line it returns.
Runs against a temporary Hermes home; nothing is sent to any agent. Run: .venv/bin/python -m unittest tests.test_documents -v
"""
import base64
import functools
import io
import json
import os
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import config, documents  # noqa: E402
from server.media_notes import public_media, split_media  # noqa: E402

HDR = {"Host": "localhost:9122", "Origin": "http://localhost:9122", "X-HAM-Request": "1"}
CSV = b"name,amount\nalpha,1\nbeta,2\n"


@functools.cache
def tiny_xlsx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
    return buf.getvalue()


LINE_RE = re.compile(r"^\[The user sent a (text )?document: '([^']+)'\. It is saved at: (/[^\n]+)\.\]$")


class SanitizeTests(unittest.TestCase):
    def test_names(self):
        s = documents.sanitize_filename
        self.assertEqual(s("Q3 plan.xlsx"), "Q3 plan.xlsx")
        self.assertEqual(s("../../etc/passwd.csv"), "passwd.csv")
        self.assertEqual(s("..\\..\\win\\x.CSV"), "x.csv")
        self.assertEqual(s(".hidden.csv"), "hidden.csv")
        self.assertEqual(s("we'ird]\n[name.pdf"), "we_ird__name.pdf")
        long = s("a" * 500 + ".xlsx")
        self.assertLessEqual(len(long), documents.NAME_MAX)
        self.assertTrue(long.endswith(".xlsx"))
        for bad in ("evil.exe", "x.csv.exe", "noext", "..", "../", "x.html", "x.xlsx/"):
            with self.assertRaises(documents.DocumentError, msg=bad):
                s(bad)


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.p = mock.patch.object(config, "HERMES_HOME", self.home)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_layout_and_line(self):
        res = documents.save_document("default", "Sales Q3.xlsx", tiny_xlsx())
        m = LINE_RE.match(res["line"])
        self.assertTrue(m, res["line"])
        self.assertIsNone(m[1])  # binary formats: "a document"
        path = Path(m[3])
        self.assertEqual(path.name, "Sales Q3.xlsx")
        self.assertEqual(path.parent.parent, self.home / "cache" / "documents" / "native-inputs")
        self.assertRegex(path.parent.name, r"^[0-9a-f]{64}$")
        self.assertEqual(path.read_bytes(), tiny_xlsx())
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertNotIn("extract", res["line"].lower())  # no instruction text, only name + path
        # same name twice: two different random folders, nothing overwritten
        res2 = documents.save_document("default", "Sales Q3.xlsx", tiny_xlsx())
        self.assertNotEqual(res["line"], res2["line"])

    def test_text_label_and_other_profile(self):
        res = documents.save_document("default", "data.csv", CSV)
        self.assertTrue(res["line"].startswith("[The user sent a text document: 'data.csv'. It is saved at: "))
        self.assertIn("/cache/documents/native-inputs/", res["line"])

    def test_rejections(self):
        with self.assertRaises(documents.DocumentError):
            documents.save_document("nope", "a.csv", CSV)
        with self.assertRaises(documents.DocumentError):
            documents.save_document("default", "a.xlsx", b"MZ\x90\x00 not a zip")
        with self.assertRaises(documents.DocumentError):
            documents.save_document("default", "a.csv", b"")
        with self.assertRaises(documents.DocumentError) as cm:
            documents.save_document("default", "a.csv", b"x" * (documents.MAX_DOC_BYTES + 1))
        self.assertEqual(cm.exception.status, 413)

    def test_symlinked_store_refused(self):
        outside = self.home / "elsewhere"
        outside.mkdir()
        (self.home / "cache").mkdir()
        (self.home / "cache" / "documents").symlink_to(outside)
        with self.assertRaises(documents.DocumentError):
            documents.save_document("default", "a.csv", CSV)
        self.assertEqual(list(outside.rglob("*.csv")), [])


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp.test_utils import TestClient, TestServer
        from server import app as appmod
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.p = mock.patch.object(config, "HERMES_HOME", self.home)
        self.p.start()
        signed_in = mock.patch.object(appmod.auth, "signed_in", lambda request: True)
        signed_in.start()
        self.addCleanup(signed_in.stop)
        app = appmod.make_app(9122)
        app.on_startup.clear()   # no gateway connection, no poller: this test only exercises the upload route
        app.on_cleanup.clear()
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.p.stop()
        self.tmp.cleanup()

    async def post(self, body, headers=HDR):
        r = await self.client.post("/api/chat/document", data=json.dumps(body), headers={**headers, "Content-Type": "application/json"})
        try:
            data = await r.json()
        except Exception:  # noqa: BLE001
            data = {"raw": await r.text()}
        return r.status, data

    def body(self, name, data, profile="default"):
        return {"profile": profile, "session_id": "s1", "filename": name, "data_b64": base64.b64encode(data).decode()}

    def stored(self):
        root = self.home / "cache" / "documents" / "native-inputs"
        return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []

    async def test_accepts_xlsx_and_csv(self):
        st, d = await self.post(self.body("Budget 2027.xlsx", tiny_xlsx()))
        self.assertEqual(st, 200, d)
        self.assertEqual((d["name"], d["size"]), ("Budget 2027.xlsx", len(tiny_xlsx())))
        m = LINE_RE.match(d["line"])
        self.assertTrue(m, d["line"])
        self.assertEqual(Path(m[3]).read_bytes(), tiny_xlsx())
        st, d = await self.post(self.body("list.csv", CSV))
        self.assertEqual(st, 200, d)
        self.assertTrue(d["line"].startswith("[The user sent a text document: 'list.csv'."))
        self.assertEqual(len(self.stored()), 2)

    async def test_rejects(self):
        cases = [
            (self.body("setup.exe", b"MZ\x90\x00"), 415),
            (self.body("../../../../tmp/evil.exe", b"MZ"), 415),
            (self.body("notes", CSV), 415),
            (self.body("a.csv", CSV, profile="../../etc"), 400),
            (self.body("a.csv", CSV, profile="otherprofile"), 400),
            ({"profile": "default", "filename": "a.csv", "data_b64": "!!!not base64"}, 400),
            (self.body("a.xlsx", b"plain text pretending"), 415),
        ]
        for body, want in cases:
            st, d = await self.post(body)
            self.assertEqual(st, want, (body.get("filename"), body.get("profile"), d))
            self.assertIn("error", d)
        self.assertEqual(self.stored(), [])

    async def test_traversal_name_is_flattened(self):
        st, d = await self.post(self.body("../../../../Users/someone/.bashrc.csv", CSV))
        self.assertEqual(st, 200, d)
        self.assertEqual(d["name"], "bashrc.csv")
        [f] = self.stored()
        self.assertEqual(f.name, "bashrc.csv")
        self.assertEqual(f.parent.parent, self.home / "cache" / "documents" / "native-inputs")

    async def test_size_cap(self):
        # Exactly the cap is accepted, which needs this route's raised body limit (25 MB -> ~33.4 MB as base64,
        # above the app-wide 32 MB client_max_size).
        big = b"a," * (documents.MAX_DOC_BYTES // 2)
        st, d = await self.post(self.body("big.csv", big))
        self.assertEqual(st, 200, d.get("error"))
        st, d = await self.post(self.body("bigger.csv", big + b"x"))
        self.assertEqual(st, 413, d)
        self.assertEqual(len(self.stored()), 1)

    async def test_security_headers_still_enforced(self):
        st, _ = await self.post(self.body("a.csv", CSV), headers={**HDR, "Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _ = await self.post(self.body("a.csv", CSV), headers={k: v for k, v in HDR.items() if k != "X-HAM-Request"})
        self.assertEqual(st, 403)
        self.assertEqual(self.stored(), [])

    async def test_line_round_trips_to_a_file_chip(self):
        st, d = await self.post(self.body("Q3 plan.xlsx", tiny_xlsx()))
        text, items = split_media("Can you total column B?\n\n" + d["line"])
        self.assertEqual(text, "Can you total column B?")
        pub = public_media(items)
        self.assertEqual(pub, [{"i": 0, "kind": "document", "name": "Q3 plan.xlsx", "fetchable": False}])
        self.assertNotIn(str(self.home), json.dumps(pub))


if __name__ == "__main__":
    unittest.main()
