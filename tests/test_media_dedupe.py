"""Fixtures for the duplicate-bubble bug: a web message with an image attachment
is stored as '<typed text>\\n\\n[Image attached at: <path>]\\n[screenshot]' with display_metadata.submission_id set to
Hermes Agent Manager's own submission id and platform_message_id = the admission id. Run: .venv/bin/python -m unittest discover -s tests
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import config, hermes_store  # noqa: E402
from server.gateway_bridge import _clean_pending  # noqa: E402
from server.media_notes import normalize_for_match, public_media, split_media  # noqa: E402

TYPED = ("The export page shows two files with the same name. Is that a mistake, or was one of them made before the "
         "folder was renamed? Please keep the newest one")
IMG = "/Users/someone/.hermes/profiles/juliet/cache/images/upload_1_abcdef.png"
ROW = {
    "id": 42, "role": "user", "timestamp": 1796016564.684924,
    "content": f"{TYPED}\n\n[Image attached at: {IMG}]\n[screenshot]",
    "platform_message_id": "0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a",
    "display_metadata": json.dumps({"gateway_input_owner": "33333333-3333-5333-8333-333333333333",
                                    "submission_id": "ham-22222222-2222-4222-8222-222222222222"}),
    "message_uid": "0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b",
}


class SplitMediaTests(unittest.TestCase):
    def test_row_shape(self):
        text, items = split_media(ROW["content"])
        self.assertEqual(text, TYPED)
        self.assertEqual(items, [{"kind": "image", "path": IMG}])
        pub = public_media(items)
        self.assertEqual(pub, [{"i": 0, "kind": "image", "name": "upload_1_abcdef.png", "fetchable": True}])
        self.assertNotIn("/home", json.dumps(pub))

    def test_other_note_formats(self):
        t, m = split_media('"Tell me more"\n[User sent audio: /h/.hermes/profiles/x/cache/documents/native-inputs/ab/audio_1.m4a]')
        self.assertEqual((t, [x["kind"] for x in m]), ('"Tell me more"', ["audio"]))
        t, m = split_media("[The user sent an image ~ A cat on a sofa.\nimage_url: /h/img/cat.jpg ~]\n\nwhat breed?")
        self.assertEqual((t, m[0]["kind"], m[0]["path"]), ("what breed?", "image", "/h/img/cat.jpg"))
        t, m = split_media("[User sent an image: /h/a.png]\n[User sent a file: /h/report.pdf]")
        self.assertEqual((t, [x["kind"] for x in m]), ("", ["image", "file"]))
        t, m = split_media("Here you go.\nMEDIA:/tmp/hermes_voice/tts_reply_x.ogg")
        self.assertEqual((t, m[0]["kind"]), ("Here you go.", "audio"))
        t, m = split_media("What do you see in this image?\n\n[Image attached at: /h/x.webp]\n[screenshot detail=low]")
        self.assertEqual((t, len(m)), ("", 1))
        t, m = split_media("[Image attached: https://example.com/a.png]")
        self.assertFalse(public_media(m)[0]["fetchable"])
        self.assertEqual(split_media("plain text [not a note]"), ("plain text [not a note]", []))

    def test_match_ignores_notes(self):
        self.assertEqual(normalize_for_match(ROW["content"]), " ".join(TYPED.split()))


DOC = "/Users/someone/.hermes/profiles/juliet/cache/documents/native-inputs/" + "ab" * 32 + "/Q3 plan.v2.xlsx"


class DocumentNoteTests(unittest.TestCase):
    """Document notes: the web upload's short form and Hermes' own forms for received documents (gateway/run.py
    _build_document_context_note) become a 'document' chip; images keep working as before."""

    def test_web_upload_line(self):
        t, m = split_media(f"Total column B please\n\n[The user sent a document: 'Q3 plan.v2.xlsx'. It is saved at: {DOC}.]")
        self.assertEqual(t, "Total column B please")
        self.assertEqual(m, [{"kind": "document", "path": DOC, "name": "Q3 plan.v2.xlsx"}])
        self.assertEqual(public_media(m), [{"i": 0, "kind": "document", "name": "Q3 plan.v2.xlsx", "fetchable": False}])
        self.assertEqual(normalize_for_match(f"Total column B please\n\n[The user sent a document: 'x.xlsx'. It is saved at: {DOC}.]"),
                         "Total column B please")

    def test_document_only_and_text_document(self):
        t, m = split_media(f"[The user sent a text document: 'data.csv'. It is saved at: /h/n/{'c' * 64}/data.csv.]")
        self.assertEqual((t, m[0]["kind"], m[0]["name"], m[0]["path"]), ("", "document", "data.csv", f"/h/n/{'c' * 64}/data.csv"))

    def test_slack_long_forms(self):
        slack = (f"[The user sent a document: 'report.pdf'. It is saved at: /h/docs/doc_1_report.pdf. Its text is not inlined "
                  f"here (it's a binary format such as PDF or DOCX). To read it, extract the document's text yourself — for "
                  f"example with the terminal tool or the ocr-and-documents skill — before answering, instead of asking the "
                  f"user to paste the contents.]\n\nWhat does page 2 say?")
        t, m = split_media(slack)
        self.assertEqual(t, "What does page 2 say?")
        self.assertEqual((m[0]["path"], m[0]["name"]), ("/h/docs/doc_1_report.pdf", "report.pdf"))
        inl = "[The user sent a text document: 'n.txt'. Its content has been included below. The file is also saved at: /h/n.txt]\n\nhello"
        t, m = split_media(inl)
        self.assertEqual((t, m[0]["path"]), ("hello", "/h/n.txt"))
        # a placeholder naming the same file yields one chip, not two
        t, m = split_media(f"[The user sent a document: 'a.pdf'. It is saved at: /h/a.pdf.]\n[User sent a file: /h/a.pdf]")
        self.assertEqual([x["kind"] for x in m], ["document"])

    def test_images_and_documents_together(self):
        t, m = split_media(f"look\n\n[The user sent a document: 'a.csv'. It is saved at: /h/a.csv.]\n\n[Image attached at: {IMG}]\n[screenshot]")
        self.assertEqual(t, "look")
        self.assertEqual([x["kind"] for x in m], ["document", "image"])
        pub = public_media(m)
        self.assertEqual([p["fetchable"] for p in pub], [False, True])

    def test_not_a_note(self):
        s = "I said [The user sent a document: 'x'] in passing"
        self.assertEqual(split_media(s), (s, []))

    def test_normalized_web_document_row(self):
        content = f"Can you check this?\n\n[The user sent a document: 'Q3 plan.v2.xlsx'. It is saved at: {DOC}.]"
        r = hermes_store.normalize_row({"id": 900, "role": "user", "content": content, "platform_message_id": "adm9",
                                        "display_metadata": '{"submission_id": "ham-doc-1"}'})
        self.assertEqual(r["text"], "Can you check this?")
        self.assertEqual(r["media"], [{"i": 0, "kind": "document", "name": "Q3 plan.v2.xlsx", "fetchable": False}])
        self.assertEqual((r["submission_id"], r["admission_id"]), ("ham-doc-1", "adm9"))
        self.assertNotIn("/Users/someone", json.dumps(r))
        out = _clean_pending([{"admission_id": "adm9", "input_id": "ham-doc-1", "status": "started", "text": content}])
        self.assertEqual((out[0]["text"], out[0]["media_count"]), ("Can you check this?", 1))


class NormalizeRowTests(unittest.TestCase):
    def test_row_normalized(self):
        r = hermes_store.normalize_row(dict(ROW))
        self.assertEqual(r["text"], TYPED)
        self.assertNotIn("Image attached", r["text"])
        self.assertNotIn("[screenshot]", r["text"])
        self.assertEqual(r["submission_id"], "ham-22222222-2222-4222-8222-222222222222")
        self.assertEqual(r["admission_id"], "0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a")
        self.assertTrue(r["meta"]["via_app"])
        self.assertEqual(r["media"][0]["kind"], "image")
        self.assertNotIn("/Users/someone", json.dumps(r))

    def test_slack_row_has_no_web_keys(self):
        r = hermes_store.normalize_row({"id": 359, "role": "user", "content": "Check", "platform_message_id": None,
                                        "display_metadata": '{"gateway_input_owner": "7aa6"}'})
        self.assertIsNone(r["submission_id"])
        self.assertIsNone(r["admission_id"])
        self.assertFalse(r["meta"].get("via_app"))

    def test_slack_voice_row(self):
        r = hermes_store.normalize_row({"id": 523, "role": "user", "display_metadata": '{"gateway_input_owner": "x"}',
                                        "content": '"Tell me more about it"\n[User sent audio: /h/.hermes/profiles/cg/cache/documents/native-inputs/0d/audio_baa.m4a]'})
        self.assertEqual(r["text"], '"Tell me more about it"')
        self.assertEqual([m["kind"] for m in r["media"]], ["audio"])
        self.assertNotIn("/h/.hermes", json.dumps(r))

    def test_web_voice_row(self):
        text = '"hello there"\n[Voice note sent from the web app]'
        r = hermes_store.normalize_row({"id": 400, "role": "user", "content": text, "platform_message_id": "adm1",
                                        "display_metadata": '{"submission_id": "ham-voice-1"}'})
        self.assertEqual(r["text"], text)  # the voice store matches on this exact text
        self.assertEqual((r["submission_id"], r["admission_id"]), ("ham-voice-1", "adm1"))


class PendingTests(unittest.TestCase):
    def test_pending_text_is_cleaned_and_keeps_ids(self):
        out = _clean_pending([{"admission_id": "a239", "input_id": "ham-2b71", "status": "started",
                               "text": ROW["content"]}])
        self.assertEqual(out[0]["text"], TYPED)
        self.assertEqual(out[0]["media_count"], 1)
        self.assertTrue(out[0]["mine"])
        self.assertEqual(out[0]["input_id"], "ham-2b71")


class RowMediaLookupTests(unittest.TestCase):
    def test_lookup_is_scoped_to_session_and_index(self):
        with tempfile.TemporaryDirectory() as d:
            prof = Path(d) / "profiles" / "juliet"
            prof.mkdir(parents=True)
            con = sqlite3.connect(prof / "state.db")
            con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT)")
            con.execute("INSERT INTO messages VALUES (42, 's1', ?)", (ROW["content"],))
            con.commit(); con.close()
            with mock.patch.object(config, "HERMES_HOME", Path(d)):
                self.assertEqual(hermes_store.row_media_path("juliet", "s1", 42, 0), ("image", IMG))
                self.assertIsNone(hermes_store.row_media_path("juliet", "other", 42, 0))
                self.assertIsNone(hermes_store.row_media_path("juliet", "s1", 42, 1))
                self.assertIsNone(hermes_store.row_media_path("juliet", "s1;drop", 42, 0))


if __name__ == "__main__":
    unittest.main()
