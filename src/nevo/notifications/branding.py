"""One look for every email Nevo sends.

Every message went out as plain text: correct, delivered, and indistinguishable
from a script. A school being asked to click a consent link, or a parent given
a sign-in code, has no way to tell a real Nevo email from anything else that
knows their address, and that matters most on exactly the messages that ask
somebody to click something.

The layout is a nest of tables with inline styles on purpose. Mail clients strip
stylesheets, several ignore flexbox entirely, and Outlook renders through Word -
so the things that would be obvious in a browser are the things that break here.

The plain-text part is never dropped. It is what a screen reader, a watch, and a
client with images turned off actually render, so every message still has to
stand up without any of this.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

#: Nevo's own palette, taken from the landing page rather than invented.
INK = "#2b2b2f"
INDIGO = "#3b3f6e"
CREAM = "#f7f1e6"
PAPER = "#ffffff"
MUTED = "#6b6b73"
RULE = "#ded7c8"
#: The code block: a soft tint of the indigo, so the code is the one thing on
#: the page in colour besides the button.
CODE_BG = "#eef0fa"
CODE_RULE = "#9ea3d6"

#: The mark and wordmark together (Teslim, 10 Dec), served by the API itself
#: so the email never depends on the website's build or a redirect: a mail
#: client that will not follow one shows a broken image instead. Drawn at
#: 2.9x for sharp screens, transparent so it sits on the cream.
LOGO_PATH = Path(__file__).parent / "assets" / "nevo-logo.png"
LOGO_ROUTE = "/email-assets/nevo-logo.png"
LOGO_URL = f"https://api.nevolearning.com{LOGO_ROUTE}"
LOGO_WIDTH = 160
LOGO_HEIGHT = 51

SUPPORT_EMAIL = "support@nevolearning.com"

MONO_STACK = "'SFMono-Regular',Menlo,Consolas,'Liberation Mono','Courier New',monospace"
FONT_STACK = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif"


def _paragraph(text: str) -> str:
    return (
        f'<p style="margin:0 0 16px;font-family:{FONT_STACK};font-size:16px;'
        f'line-height:1.65;color:{INK}">{text}</p>'
    )


def _button(label: str, url: str) -> str:
    """A link that looks like a button without relying on CSS.

    Rendered as a single-cell table because a padded anchor collapses in
    Outlook, which is the client a Nigerian school office is most likely to be
    reading this in.
    """

    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="margin:12px 0 28px">'
        f'<tr><td align="center" bgcolor="{INDIGO}" style="border-radius:999px">'
        f'<a href="{escape(url, quote=True)}" '
        f'style="display:inline-block;padding:15px 34px;font-family:{FONT_STACK};'
        f"font-size:16px;font-weight:700;color:#ffffff;text-decoration:none;"
        f'border-radius:999px;letter-spacing:0.2px">{escape(label)} &rarr;</a>'
        "</td></tr></table>"
    )


def _code(code: str, label: str, note: str | None) -> str:
    """A one-time code on its own, big, and easy to copy.

    The digits are one unbroken word: the spacing between them is
    letter-spacing, never spaces, so a double-click or a long press selects
    the whole code and nothing else, and what is pasted is exactly what the
    app asks for. Monospace so a 1 is never read as a 7. Gmail and iOS also
    offer their own Copy button on a code that stands alone like this.
    """

    hint = (
        f'<p style="margin:10px 0 0;font-family:{FONT_STACK};font-size:13px;'
        f'line-height:1.4;color:{MUTED}">{escape(note)}</p>'
        if note
        else ""
    )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" style="margin:8px 0 24px">'
        f'<tr><td align="center" bgcolor="{CODE_BG}" '
        f'style="background:{CODE_BG};border:2px dashed {CODE_RULE};border-radius:14px;'
        'padding:22px 12px 20px">'
        f'<p style="margin:0 0 8px;font-family:{FONT_STACK};font-size:12px;'
        f"font-weight:700;letter-spacing:1.6px;text-transform:uppercase;"
        f'color:{INDIGO}">{escape(label)}</p>'
        f'<p style="margin:0;font-family:{MONO_STACK};font-size:38px;line-height:1.1;'
        f"font-weight:700;letter-spacing:10px;color:{INDIGO};"
        f'-webkit-user-select:all;user-select:all">{escape(code)}</p>'
        f"{hint}"
        "</td></tr></table>"
    )


def render_email(
    *,
    heading: str,
    paragraphs: list[str],
    cta: tuple[str, str] | None = None,
    footnote: str | None = None,
    preheader: str | None = None,
    code: str | None = None,
    code_label: str = "Your code",
    code_note: str | None = "Double-click or press and hold to copy it.",
) -> str:
    """Wrap a message in Nevo's shell.

    ``paragraphs`` and ``heading`` are escaped, because several callers pass a
    school name, a lesson title or a teacher's own words straight through.
    ``cta`` is a (label, url) pair rendered as a button; a link in the text is
    still the fallback for anybody the button does not reach.
    ``code`` is a one-time code, shown on its own under the first paragraph
    in a block made to be copied (see _code).
    ``preheader`` is the grey line an inbox shows beside the subject. Left
    unset it is the first paragraph, rather than the logo's alt text.
    """

    blocks = [_paragraph(escape(item)) for item in paragraphs]
    if code is not None:
        blocks.insert(min(1, len(blocks)), _code(code, code_label, code_note))
    body = "".join(blocks)
    if cta is not None:
        body += _button(*cta)
    if footnote:
        body += (
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'border="0" style="margin:20px 0 0"><tr><td style="border-top:1px solid {RULE};'
            f'padding-top:16px"><p style="margin:0;font-family:{FONT_STACK};font-size:13px;'
            f'line-height:1.55;color:{MUTED}">{escape(footnote)}</p></td></tr></table>'
        )

    preview = preheader or (paragraphs[0] if paragraphs else heading)
    hidden = (
        '<div style="display:none;max-height:0;overflow:hidden;opacity:0;'
        f'mso-hide:all">{escape(preview)}</div>'
    )

    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<title>{escape(heading)}</title>
</head>
<body style="margin:0;padding:0;background:{CREAM}">
{hidden}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background:{CREAM};padding:36px 12px">
  <tr><td align="center">
    <table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0"
           style="width:100%;max-width:600px">
      <tr><td align="center" style="padding:0 4px 22px">
        <img src="{LOGO_URL}" width="{LOGO_WIDTH}" height="{LOGO_HEIGHT}" alt="Nevo"
             style="display:block;border:0;outline:none;text-decoration:none">
      </td></tr>
      <tr><td style="background:{PAPER};border:1px solid {RULE};border-radius:16px;
                     overflow:hidden;box-shadow:0 2px 0 {RULE}">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
          <tr><td height="6" bgcolor="{INDIGO}"
                  style="background:{INDIGO};height:6px;line-height:6px;font-size:0">&nbsp;</td></tr>
          <tr><td style="padding:34px 32px 30px">
            <h1 style="margin:0 0 20px;font-family:{FONT_STACK};font-size:24px;
                       line-height:1.3;font-weight:800;letter-spacing:-0.2px;
                       color:{INK}">{escape(heading)}</h1>
            {body}
          </td></tr>
        </table>
      </td></tr>
      <tr><td align="center" style="padding:24px 16px 0">
        <p style="margin:0 0 6px;font-family:{FONT_STACK};font-size:13px;
                  line-height:1.5;color:{MUTED}">
          <strong style="color:{INDIGO}">Nevo</strong> &middot; learning that adapts to the child
        </p>
        <p style="margin:0;font-family:{FONT_STACK};font-size:13px;
                  line-height:1.5;color:{MUTED}">
          Need help? <a href="mailto:{SUPPORT_EMAIL}"
             style="color:{INDIGO};font-weight:600;text-decoration:underline">{SUPPORT_EMAIL}</a>
        </p>
      </td></tr>
    </table>
  </td></tr>
</table>
</body></html>"""


def render_alert(*, heading: str, lines: list[str]) -> str:
    """An internal alert to the team, in the same shell as everything else."""

    return render_email(
        heading=heading,
        paragraphs=[line for line in lines if line.strip()],
        preheader=lines[0] if lines else heading,
    )
