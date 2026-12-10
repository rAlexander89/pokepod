"""`python -m pokepod`: the same command as the `pokepod` script, for an install whose script is not on PATH."""

import sys

from pokepod.entrypoints.cli import main

sys.exit(main())
