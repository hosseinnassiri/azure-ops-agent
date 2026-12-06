"""opsagent CLI."""

import sys
import warnings

# The deployment stacks SDK has a regex with an invalid escape; Python warns when it compiles
# that module. The package init runs before any command imports it.
warnings.filterwarnings("ignore", message=r"invalid escape sequence", category=SyntaxWarning)


def _utf8_stdio() -> None:
    """Write UTF-8 whatever the console's code page.

    In Git Bash (mintty) stdout is a pipe, so Python picks the Windows ANSI code page and the
    model's curly quotes come out as "Here�s". mintty and Windows Terminal both read UTF-8.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if reconfigure is not None and encoding != "utf8":
            reconfigure(encoding="utf-8", errors="replace")


_utf8_stdio()
