import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.audit_public_hygiene import audit, inspect_blob, path_issue, text_issue


class PublicHygiene(unittest.TestCase):
    def test_checked_in_and_pending_public_sources(self):
        root = Path(__file__).resolve().parents[1]
        count, findings = audit(root)
        self.assertGreater(count, 0)
        self.assertEqual(findings, [])

    def test_encoded_private_marker_and_casefold(self):
        self.assertTrue(text_issue("note " + chr(32769) + chr(29241)))
        self.assertTrue(text_issue("API".lower() + str(2) + "CN"))
        self.assertTrue(path_issue(chr(32769) + chr(29241) + ".py"))
        self.assertFalse(text_issue("自定义的温和角色"))

    def test_keys_accounts_remote_assets_and_binaries(self):
        fake = "sk" + "-" + "x" * 25
        self.assertEqual(text_issue(fake), "疑似密钥")
        self.assertEqual(text_issue("CUSTOM_API_KEY=" + "p" * 24), "疑似密钥")
        number = "7" * 7
        for line in (f"群号：{number}", f'{{"user_id":"{number}"}}', f"bot_ids = ['8', '{number}']"):
            self.assertEqual(text_issue(line), "疑似具体账号")
        self.assertTrue(inspect_blob("theme.css", b'@import "//assets.example.invalid/fonts.css"'))
        self.assertTrue(inspect_blob("image.svg", b"<script href='https://assets.example.invalid/a.js'/>"))
        self.assertEqual(inspect_blob("icon.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>'), [])
        self.assertEqual(inspect_blob("README.md", b"https://example.org/help"), [])
        self.assertEqual(inspect_blob("help.js", b'const endpoint="http://127.0.0.1:3000"'), [])
        self.assertTrue(inspect_blob("data.txt", b"\xff\x00\x80"))
        self.assertTrue(path_issue("export/old.env"))
        self.assertTrue(path_issue("misc/backups/book.txt"))

    def test_staged_secret_with_clean_worktree_and_untracked_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
            tracked = root / "tracked.txt"
            tracked.write_text("sk" + "-" + "y" * 25, encoding="utf-8")
            subprocess.run(["git", "add", "tracked.txt"], cwd=root, check=True)
            tracked.write_text("public", encoding="utf-8")
            (root / "pending.js").write_text('fetch("//assets.example.invalid/lib.js")', encoding="utf-8")
            (root / ".gitignore").write_text("scratch/\n", encoding="utf-8")
            (root / "scratch").mkdir()
            (root / "scratch" / "cache.db").write_bytes(b"\xff")
            count, findings = audit(root)
            self.assertEqual(count, 3)
            self.assertEqual({(name, src, issue) for name, src, _, issue in findings},
                             {("tracked.txt", "索引", "疑似密钥"), ("pending.js", "工作区", "外部前端资源")})
