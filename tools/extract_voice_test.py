"""Check email trimming and output headers using made-up messages."""
import contextlib
from email.message import EmailMessage
import io
from pathlib import Path
import sys
import tempfile

import extract_voice as voice


def message(text, html=False):
    msg = EmailMessage()
    msg["Subject"] = "Test note"
    msg["Date"] = "Thu, 1 Jan 2026 12:00:00 +0000"
    msg["From"] = "sender@example.com"
    msg["To"] = "reader@example.com"
    msg.set_content(text, subtype="html" if html else "plain")
    return msg


def main():
    for ending in ("-- \nTest Sender", "Cheers,\nTest Sender", "Thanks!\nTest Sender",
                   "Best regards,\nTest Sender", "Regards\nTest Sender",
                   "On Thursday someone wrote:\nOld text", "-----Original Message-----\nOld text",
                   "----- Forwarded message -----\nOld text"):
        assert voice.extract(message("A test sentence.\n\n" + ending)) == "A test sentence."
    assert voice.extract(message("A test sentence.\n> Old text\n")) == "A test sentence."
    assert voice.extract(message("<p>A test sentence.</p><p>Thanks,</p><p>Test Sender</p>", True)) == "A test sentence."
    assert voice.extract(message("Thanks for testing.\nA second sentence.")) == "Thanks for testing.\nA second sentence."
    with tempfile.TemporaryDirectory() as scratch:
        (Path(scratch) / "test.eml").write_bytes(message("A test sentence.\n-- \nTest Sender").as_bytes())
        original = sys.argv
        sys.argv = ["extract_voice.py", scratch]
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                voice.main()
        finally:
            sys.argv = original
        assert "A test sentence." in out.getvalue() and "Test note" in out.getvalue()
        assert "@" not in out.getvalue() and "Test Sender" not in out.getvalue()
    print("PASS: signatures, common sign-offs, quoted replies, forwards, HTML and address-free headers")


if __name__ == "__main__":
    main()
