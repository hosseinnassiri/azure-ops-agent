"""opsagent CLI."""

import warnings

# The deployment stacks SDK has a regex with an invalid escape; Python warns when it compiles
# that module. The package init runs before any command imports it.
warnings.filterwarnings("ignore", message=r"invalid escape sequence", category=SyntaxWarning)
