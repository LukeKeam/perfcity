"""Allow ``python -m perfcity`` alongside ``python -m perfcity.cli``.

Bare invocation serves the browser view (see ``cli._defaults_to_serve``);
``--terminal`` runs the glyph view instead.
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
