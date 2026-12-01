"""One-time conservative gettext marking for legacy School Link templates.

Run from project root. Skips Django expressions, script/style bodies and any
already translated text. This is intentionally idempotent.
"""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"
TEXT_RE = re.compile(r"(?<=>)([^<>]+)(?=<)")
SCRIPT_RE = re.compile(r"<(script|style)\b[^>]*>[\s\S]*?</\1\s*>", re.I)
TAG_RE = re.compile(r"<[a-zA-Z][^<>]*>")
ATTRIBUTE_RE = re.compile(r"\b(placeholder|aria-label|title)=(['\"])(.*?)\2", re.S)
BLOCK_RE = re.compile(r"({%\s*block\s+(?:page_title|page_subtitle|title)\s*%})([^{}\n<>]{2,220})({%\s*endblock\s*%})")
SKIP = {"×", "—", "–", "•", "School Link Academy", "WorldLink Security Systems"}


def should_translate(value):
    clean = value.strip()
    if not (2 <= len(clean) <= 220) or clean in SKIP:
        return False
    if any(marker in clean for marker in ("{{", "}}", "{%", "%}", "{#", "#}")):
        return False
    if not re.search(r"[A-Za-z]", clean):
        return False
    if clean.startswith(("http", "data:", "mailto:", "javascript:")):
        return False
    return True


def trans(value):
    quotation = "'" if "'" not in value else '"'
    if quotation in value:
        return None
    return "{% trans " + quotation + value + quotation + " %}"


def mark_text(match):
    segment = match.group(1)
    clean = segment.strip()
    if not should_translate(clean):
        return match.group(0)
    marked = trans(clean)
    if marked is None:
        return match.group(0)
    leading = segment[:len(segment) - len(segment.lstrip())]
    trailing = segment[len(segment.rstrip()):]
    return leading + marked + trailing


def mark_tag(match):
    def mark_attr(attribute):
        name, quote, value = attribute.groups()
        if not should_translate(value):
            return attribute.group(0)
        wrapped = trans(value)
        if wrapped is None:
            return attribute.group(0)
        return name + "=" + quote + wrapped + quote

    return ATTRIBUTE_RE.sub(mark_attr, match.group(0))


def rewrite(source):
    # Hide script/style blocks while processing visible HTML content.
    segments = []
    previous = 0
    for found in SCRIPT_RE.finditer(source):
        segments.append((False, source[previous:found.start()]))
        segments.append((True, found.group(0)))
        previous = found.end()
    segments.append((False, source[previous:]))
    result = []
    for is_code, value in segments:
        if is_code:
            result.append(value)
            continue
        value = TAG_RE.sub(mark_tag, value)
        value = TEXT_RE.sub(mark_text, value)
        value = BLOCK_RE.sub(
            lambda m: m.group(1) + (trans(m.group(2).strip()) or m.group(2)) + m.group(3)
            if should_translate(m.group(2)) else m.group(0),
            value,
        )
        result.append(value)
    output = "".join(result)
    if output != source and "{% load i18n %}" not in output:
        match = re.search(r"{%\s*extends\s+[^%]+%}", output)
        if match:
            output = output[:match.end()] + "\n{% load i18n %}" + output[match.end():]
        else:
            output = "{% load i18n %}\n" + output
    return output


if __name__ == "__main__":
    changed = 0
    for path in sorted(TEMPLATES.rglob("*.html")):
        original = path.read_text(encoding="utf-8")
        updated = rewrite(original)
        if updated != original:
            path.write_text(updated, encoding="utf-8")
            changed += 1
    print(f"Marked static interface strings in {changed} templates")
