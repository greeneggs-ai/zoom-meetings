"""Pulls the host's own words out of sent emails (.eml) for the voice guide: drops quoted replies,
common sign-offs, -- signatures and forwarded material; keeps subject + date without address headers. Prints plain text."""
import email, re, sys
from email import policy
from pathlib import Path
from html import unescape

CUT = re.compile(r"^(On .{5,200}wrote:|-+ ?Original Message ?-+|-+ ?Forwarded message ?-+|Sent (?:with|from) .{1,80}|From: |--[ \t]+$|(?:cheers|thanks|best(?: regards)?|kind regards|regards)[!,.]?[ \t]*$)", re.M | re.I)

def body(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", text, flags=re.I)
        text = unescape(re.sub(r"<[^>]+>", "", text))
    return text

def extract(msg):
    text = body(msg)
    match = CUT.search(text)
    if match:
        text = text[:match.start()]
    text = "\n".join(line for line in text.splitlines() if not line.startswith(">"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def main():
    for f in sorted(Path(sys.argv[1]).glob("*.eml"), key=lambda p: p.name[-30:]):
        msg = email.message_from_bytes(f.read_bytes(), policy=policy.default)
        print(f"=== {msg['subject']} | {msg['date']}\n{extract(msg)}\n")


if __name__ == "__main__":
    main()
