"""Autonomous Multi-Agent Triad Package."""

# Tags: engine, protocol-contract
# Links: triad/triad_engine.py, pyproject.toml
# Queries: "what version is the package", "what does importing triad expose"

try:
    from importlib.metadata import PackageNotFoundError, version as _pkg_version
    __version__ = _pkg_version("autonomous-triad")
except (PackageNotFoundError, Exception):
    __version__ = "3.3.0"
