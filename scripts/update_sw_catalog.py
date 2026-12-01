"""Synchronize new template gettext tags into the Swahili catalog.

No auto-translation: unknown phrases remain visible in English until a human
translation is reviewed and supplied.
"""

from pathlib import Path
import json
import re
import sys

import polib

from sw_translation_map import SW


ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "locale/sw/LC_MESSAGES/django.po"
EXPLICIT = re.compile(r"{%\s*trans\s+(['\"])([^\r\n]*?)\1(?:\s+as\s+[A-Za-z_]\w*)?\s*%}")
BLOCK = re.compile(r"{%\s*blocktrans\b[^%]*%}([\s\S]*?){%\s*endblocktrans\s*%}")


def translated(msgid, existing):
    """Reuse reviewed glossary phrases in straightforward interface compounds."""
    if msgid in SW:
        return SW[msgid]
    if msgid in existing and existing[msgid].msgstr:
        return existing[msgid].msgstr
    if msgid.startswith('+ '):
        base = translated(msgid[2:], existing)
        return '+ ' + base if base else ''
    if msgid.endswith(' | School Link'):
        base = translated(msgid[:-len(' | School Link')], existing)
        return base + ' | School Link' if base else ''
    # These imperative actions are unambiguous across all modules.
    for prefix, sw_prefix in (
        ('Add ', 'Ongeza '), ('Save ', 'Hifadhi '),
        ('View ', 'Tazama '), ('Edit ', 'Hariri '),
        ('Select ', 'Chagua '), ('Choose ', 'Chagua '),
        ('Delete ', 'Futa '), ('Create ', 'Unda '),
        ('Record ', 'Rekodi '), ('Print ', 'Chapisha '),
    ):
        if msgid.startswith(prefix):
            base = translated(msgid[len(prefix):], existing)
            if base:
                return sw_prefix + base[0].lower() + base[1:] if base else ''
    for suffix, sw_prefix in (
        (' Records', 'Rekodi za '), (' List', 'Orodha ya '),
        (' Summary', 'Muhtasari wa '), (' Information', 'Taarifa za '),
        (' Details', 'Maelezo ya '), (' Report', 'Ripoti ya '),
    ):
        if msgid.endswith(suffix):
            base = translated(msgid[:-len(suffix)], existing)
            if base:
                return sw_prefix + base
    return ''


def main():
    po = polib.pofile(str(CATALOG), encoding="utf-8")
    # A previous extraction could mistake a tag with `as variable` for a
    # multiline message. Remove only those malformed synthetic entries.
    for entry in list(po):
        if entry.msgid.startswith("Delete this ") and "\n" in entry.msgid:
            po.remove(entry)
    original = {entry.msgid: entry for entry in po if entry.msgid and not entry.obsolete}
    obsolete = {entry.msgid: entry for entry in po.obsolete_entries() if entry.msgid}
    found = set()
    for template in (ROOT / "templates").rglob("*.html"):
        source = template.read_text(encoding="utf-8")
        found.update(match.group(2) for match in EXPLICIT.finditer(source))
        for match in BLOCK.finditer(source):
            raw = match.group(1).strip()
            found.add(re.sub(r"{{\s*(\w+)\s*}}", r"%(\1)s", raw))

    # Python field labels and validation messages also use Django gettext;
    # capture new communications copy so form labels switch with the flags.
    python_gettext = re.compile(r"\b_\(\s*(['\"])(.*?)\1\s*\)")
    for module in (ROOT / "communications").glob("*.py"):
        source = module.read_text(encoding="utf-8")
        found.update(match.group(2) for match in python_gettext.finditer(source))

    added = 0
    filled = 0
    for msgid in sorted(found):
        entry = original.get(msgid)
        if entry is None:
            entry = polib.POEntry(msgid=msgid, msgstr=obsolete[msgid].msgstr if msgid in obsolete else "")
            po.append(entry)
            added += 1
        translation = translated(msgid, original)
        if not entry.msgstr and translation:
            entry.msgstr = translation
            filled += 1

    for msgid, translation in SW.items():
        entry = original.get(msgid)
        if entry is not None and not entry.msgstr:
            entry.msgstr = translation

    po.save(str(CATALOG))
    po.save_as_mofile(str(CATALOG.with_suffix('.mo')))
    # Form labels are created by Django widgets rather than template strings.
    # Make the approved glossary available to a narrowly-scoped enhancement.
    # Dynamic Django ModelForm labels and fixed select choices are not always
    # present in template gettext tags. Keep the human-reviewed glossary
    # available for the existing form-only translation enhancement too.
    active_terms = {**SW, **{entry.msgid: entry.msgstr for entry in po if entry.msgid and entry.msgstr and not entry.obsolete}}
    js = ROOT / "static/schoollink/js/sw_terms.js"
    js.write_text("/* Compiled Kiswahili UI glossary; edit scripts/sw_translation_map.py */\nwindow.SchoolLinkSwahiliTerms = " +
                  json.dumps(active_terms, ensure_ascii=False, separators=(',', ':')) + ";\n", encoding="utf-8")
    remaining = sorted(msgid for msgid in found if not (po.find(msgid) and po.find(msgid).msgstr))
    print(f"Template strings: {len(found)}; newly cataloged: {added}; glossary filled: {filled}; untranslated: {len(remaining)}")
    print("Remaining sample: " + repr(remaining[:30]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
