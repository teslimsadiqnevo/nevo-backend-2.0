"""Which device and browser a sign-in came from, in words a person knows.

T18. The sessions list names each session ("iPhone", "Safari") so someone can
tell their own phone from a laptop they left signed in. Only these two short
words are kept. The raw User-Agent is not: it is a fingerprint, and nothing
here needs more than the two words.

Order matters in both tables. Every Chromium browser also says "Chrome" and
"Safari", and an iPad on iPadOS 13+ says "Macintosh", so the more specific
names are tried first. Anything unrecognised is None, never a guess.
"""

from __future__ import annotations

_DEVICES: tuple[tuple[str, str], ...] = (
    ("ipad", "iPad"),
    ("iphone", "iPhone"),
    ("android", "Android"),
    ("cros", "Chromebook"),
    ("windows", "Windows PC"),
    ("macintosh", "Mac"),
    ("linux", "Linux PC"),
)

_BROWSERS: tuple[tuple[str, str], ...] = (
    ("edg/", "Edge"),
    ("edga/", "Edge"),
    ("edgios/", "Edge"),
    ("opr/", "Opera"),
    ("samsungbrowser/", "Samsung Internet"),
    ("firefox/", "Firefox"),
    ("fxios/", "Firefox"),
    ("crios/", "Chrome"),
    ("chrome/", "Chrome"),
    ("safari/", "Safari"),
)


def describe_client(user_agent: str | None) -> tuple[str | None, str | None]:
    """(device, browser) for a User-Agent, either None when it is not known."""

    if not user_agent:
        return None, None
    agent = user_agent.lower()
    device = next((name for marker, name in _DEVICES if marker in agent), None)
    if device == "Android":
        device = "Android tablet" if "mobile" not in agent else "Android phone"
    browser = next((name for marker, name in _BROWSERS if marker in agent), None)
    return device, browser
