"""Every ticket has one branch, cut from the internal main. All roles work on it."""

# Marks pokepod's branches, so a person looking through their repo can tell them from their own work.
PREFIX = "pp-"
PP_DEV = "pp-dev"  # the PokeRun branch (people read "PokeRun"); never pushed
OLD_PREFIX = "agent/"  # what branches were called before; merges made then are still found in history


def branch_for(key: str) -> str:
    return f"{PREFIX}{key}"
