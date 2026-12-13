"""Tests for external-tool Baidu Netdisk attachment downloads.

All command execution is local and hermetic. No real Netdisk requests, pip
packages, credentials, or third-party executables are needed.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import pan_download  # noqa: E402


class AttachmentRefTests(unittest.TestCase):
    def test_extracts_share_url_and_chinese_password(self):
        text = "题目附件：链接: https://pan.baidu.com/s/1abc_DEF-2。\n提取码: JDXA"
        refs = pan_download.extract_baidu_attachment_refs(text)
        self.assertEqual(refs, [{
            "type": "baidu_pan",
            "url": "https://pan.baidu.com/s/1abc_DEF-2",
            "password": "JDXA",
        }])

    def test_extracts_share_init_query_password_and_deduplicates(self):
        url = "https://pan.baidu.com/share/init?surl=abc123&pwd=A1b2"
        refs = pan_download.extract_baidu_attachment_refs(url + "\n" + url)
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["url"], url)
        self.assertEqual(refs[0]["password"], "A1b2")

    def test_ignores_non_baidu_urls_and_plain_text(self):
        self.assertEqual(pan_download.extract_baidu_attachment_refs(
            "https://example.com/file.zip"), [])
        self.assertEqual(pan_download.extract_baidu_attachment_refs(None), [])

    def test_with_password_preserves_query_and_existing_pwd(self):
        url = "https://pan.baidu.com/s/1abc?foo=bar"
        with_pwd = pan_download._with_password(url, "JDXA")
        self.assertIn("foo=bar", with_pwd)
        self.assertIn("pwd=JDXA", with_pwd)
        self.assertEqual(pan_download._with_password(with_pwd, "XXXX"), with_pwd)


class ToolSelectionTests(unittest.TestCase):
    def test_auto_only_selects_baidupcs_not_media_fallbacks(self):
        def which(name):
            return "/usr/bin/yt-dlp" if name == "yt-dlp" else None
        with mock.patch.object(pan_download.shutil, "which", side_effect=which):
            self.assertIsNone(pan_download._find_tool("auto"))

    def test_baidupcs_alias_resolves_actual_binary_name(self):
        def which(name):
            return "/usr/local/bin/BaiduPCS-Go" if name == "BaiduPCS-Go" else None
        with mock.patch.object(pan_download.shutil, "which", side_effect=which):
            self.assertEqual(pan_download._find_tool("baidupcs"),
                             "/usr/local/bin/BaiduPCS-Go")

    def test_explicit_media_tool_remains_available(self):
        with mock.patch.object(pan_download.shutil, "which",
                               return_value="/usr/bin/yt-dlp") as which:
            self.assertEqual(pan_download._find_tool("yt-dlp"), "/usr/bin/yt-dlp")
            which.assert_called_once_with("yt-dlp")


class BaiduPcsCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name)
        self.ref = {"url": "https://pan.baidu.com/s/1abc", "password": "JDXA"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_commands_login_configure_then_transfer_without_logging_cookie(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            if command[1] == "transfer":
                (self.dest / "challenge.zip").write_bytes(b"zip")
            return subprocess.CompletedProcess(command, 0, "ok", "")

        with mock.patch.dict(os.environ, {"BAIDUPCS_COOKIES": "BDUSS=secret"}, clear=False), \
                mock.patch.object(pan_download, "_run", side_effect=fake_run), \
                mock.patch.object(pan_download, "_find_tool",
                                  return_value="/usr/local/bin/BaiduPCS-Go"):
            files = pan_download.download_ref(self.ref, self.dest)

        self.assertEqual(files, ["challenge.zip"])
        self.assertEqual([call[0][1] for call in calls],
                         ["login", "config", "transfer"])
        self.assertEqual(calls[0][0][2], "-cookies=BDUSS=secret")
        self.assertFalse(calls[0][1]["log_command"])
        self.assertEqual(calls[1][0][2:], ["set", "-savedir", str(self.dest)])
        self.assertEqual(calls[2][0][1:], [
            "transfer", self.ref["url"], "JDXA", "--download",
        ])

    def test_zero_exit_with_failure_text_is_rejected_even_with_old_file(self):
        (self.dest / "partial.zip").write_bytes(b"partial")
        result = subprocess.CompletedProcess([], 0, "转存文件失败: 提取码错误", "")
        with mock.patch.object(pan_download, "_run", return_value=result):
            with self.assertRaises(pan_download.PanDownloadError):
                pan_download._download_with_baidupcs(
                    "/usr/local/bin/BaiduPCS-Go", self.ref, self.dest, 10)


class DownloadFlowTests(unittest.TestCase):
    def test_existing_manual_files_skip_tool_execution(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td)
            (dest / "manual.zip").write_bytes(b"zip")
            with mock.patch.object(pan_download, "download_ref") as download:
                result = pan_download.download_refs(
                    [{"url": "https://pan.baidu.com/s/1abc"}], dest)
            self.assertTrue(result["ok"])
            self.assertTrue(result["skipped"])
            self.assertEqual(result["files"], ["manual.zip"])
            download.assert_not_called()

    def test_partial_files_from_failed_attempt_do_not_skip_retry(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td)
            (dest / "partial.zip").write_bytes(b"partial")
            (dest / ".download.failed").write_text("previous failure", encoding="utf-8")
            with mock.patch.object(pan_download, "download_ref",
                                   return_value=["partial.zip"]) as download:
                result = pan_download.download_refs(
                    [{"url": "https://pan.baidu.com/s/1abc"}], dest)
            self.assertTrue(result["ok"])
            self.assertFalse(result["skipped"])
            self.assertFalse((dest / ".download.failed").exists())
            download.assert_called_once()

    def test_custom_command_downloads_and_cli_returns_json(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            refs = root / "refs.json"
            dest = root / "attachments"
            refs.write_text(json.dumps([{
                "url": "https://pan.baidu.com/s/1abc", "password": "JDXA",
            }]), encoding="utf-8")
            code = (
                "import pathlib,sys; "
                "pathlib.Path(sys.argv[1], 'flag.zip').write_text(sys.argv[2])"
            )
            template = '"{python}" -c "' + code + '" "{dest}" "{password}"'
            with mock.patch.dict(os.environ,
                                 {"SAPPER_PAN_DOWNLOAD_CMD": template}, clear=False):
                proc = subprocess.run([
                    sys.executable, str(ROOT / "lib" / "pan_download.py"),
                    "--refs-file", str(refs), "--dest", str(dest),
                ], capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertEqual((dest / "flag.zip").read_text(encoding="utf-8"), "JDXA")
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["files"], ["flag.zip"])

    def test_missing_tool_is_a_clean_error(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(pan_download, "_find_tool", return_value=None):
                result = pan_download.download_refs(
                    [{"url": "https://pan.baidu.com/s/1abc"}], Path(td))
            self.assertFalse(result["ok"])
            self.assertIn("no attachment downloader found", result["errors"][0])
            self.assertTrue((Path(td) / ".download.failed").exists())


if __name__ == "__main__":
    unittest.main()
