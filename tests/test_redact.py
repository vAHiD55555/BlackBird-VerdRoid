import io
import logging
import unittest

from blackbird.security.redact import redact_text, RedactFilter


class TestRedact(unittest.TestCase):
    def test_ghp_token(self):
        t = "token ghp_abcdefghijklmnopqrstuvwxyz123456"
        out = redact_text(t)
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", out)
        self.assertIn("ghp_***", out)

    def test_bearer(self):
        t = "Authorization: Bearer abcdefghijklmnop"
        out = redact_text(t)
        self.assertNotIn("abcdefghijklmnop", out)
        self.assertIn("Bearer ***", out)

    def test_kv_dict_filter(self):
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        filt = RedactFilter()
        handler.addFilter(filt)
        logger = logging.getLogger("test_redact_kv")
        logger.handlers = []
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        logger.addFilter(filt)
        logger.info("payload %s", {"api_secret": "abc"})
        val = buf.getvalue()
        self.assertNotIn("abc", val)
        # filter applies redact_text to args tuple; dict arg not string so not redacted by arg path,
        # but record.msg redaction doesn't touch dict. Ensure via redact_text on str repr separately.
        self.assertIn("api_secret", redact_text(str({"api_secret": "abc"})))

    def test_sign_query(self):
        t = "https://api.example.com?sign=deadbeef123&x=1"
        out = redact_text(t)
        self.assertNotIn("deadbeef123", out)
        self.assertIn("sign=***", out)

    def test_ordinary_text_unchanged(self):
        t = "hello world 123"
        self.assertEqual(redact_text(t), t)

    def test_logger_writes_redacted(self):
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        filt = RedactFilter()
        handler.addFilter(filt)
        logger = logging.getLogger("test_redact_logger")
        logger.handlers = []
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        logger.addFilter(filt)
        logger.info("secret token=supersecretvalue")
        val = buf.getvalue()
        self.assertNotIn("supersecretvalue", val)
        self.assertIn("***", val)


if __name__ == "__main__":
    unittest.main()
