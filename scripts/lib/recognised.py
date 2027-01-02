"""How a key is recognised in a text that leaves the run. scripts/run-container.md, "What holds", says what is."""
import re

PIECE = 12  # characters of a key that count as a part of it


class Keys:
    """Takes keys out of a text: each whole, and any piece of one from PIECE characters on, however it
    was cut or wrapped. A key can be a file of settings, so what counts is what looks like the secret
    in it: a value that stands alone or is named as one, a private key's lines, and long runs with a digit."""

    def __init__(self, keys):
        self.pieces, self.short = {}, {}
        for name, data in keys:  # a name can come again, with another login
            text = data.decode("utf-8", "replace").replace("\\n", "\n").strip()
            secret = [w for w in re.findall(r"[A-Za-z0-9+/_-]{16,}=*", text) if re.search("[0-9]", w)]
            if "\n" not in text and not text.startswith("{") and len(text) >= 8:
                secret.append(text)
            secret += re.findall(r"""(?i)(?:key|secret|token|password)["']?[ \t]*[=:][ \t]*["']?(?!-----)([^\s"',]{8,})""", text)
            for block in re.findall(r"BEGIN [A-Z ]*-+(.*?)-+END", text, re.S):
                secret += [line for line in block.split() if len(line) >= 4] + ["".join(block.split())]
            for part in secret:
                if len(part) < PIECE:
                    self.short.setdefault(part, name)
                for i in range(len(part) - PIECE + 1):
                    self.pieces.setdefault(part[i:i + PIECE], name)

    def out_of(self, text):
        out, at, copied = [], 0, 0
        while at <= len(text) - PIECE:
            name = self.pieces.get(text[at:at + PIECE])
            if name is None:
                at += 1
                continue
            out += [text[copied:at], f"(key {name} removed)"]
            while text[at:at + PIECE] in self.pieces:
                at += 1
            at = copied = at + PIECE - 1
        text = "".join([*out, text[copied:]])
        for part, name in self.short.items():
            text = text.replace(part, f"(key {name} removed)")
        return text

    def in_it(self, text):
        return self.out_of(text) != text
