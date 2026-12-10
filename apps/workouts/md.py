"""Just enough markdown for the reference pages: ## / ### headings, - and 1.
lists, **bold**, *italic*, paragraphs. Escapes first, so page text can never
inject markup. Not worth a dependency."""
import html
import re

from markupsafe import Markup


def _inline(s):
    s = html.escape(s, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", s)
    return s


def render(text):
    out, lst, para = [], None, []

    def flush_para():
        if para:
            out.append("<p>" + " ".join(_inline(p) for p in para) + "</p>")
            para.clear()

    def close_list():
        nonlocal lst
        if lst:
            out.append(f"</{lst}>")
            lst = None

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            flush_para()
            close_list()
            continue
        m = re.match(r"^(#{2,3})\s+(.*)", line)
        if m:
            flush_para()
            close_list()
            tag = "h2" if len(m.group(1)) == 2 else "h3"
            out.append(f"<{tag}>{_inline(m.group(2))}</{tag}>")
            continue
        m = re.match(r"^(?:[-•]|(\d+)\.)\s+(.*)", line)
        if m:
            flush_para()
            kind = "ol" if m.group(1) else "ul"
            if lst != kind:
                close_list()
                start = f' start="{m.group(1)}"' if kind == "ol" and m.group(1) != "1" else ""
                out.append(f"<{kind}{start}>")
                lst = kind
            out.append(f"<li>{_inline(m.group(2))}</li>")
            continue
        close_list()
        para.append(line)
    flush_para()
    close_list()
    return Markup("\n".join(out))
