"""Everything is said in pyproject.toml. This only links what the package takes from Nora's
repository, before a build there; the sdist holds those files, and nothing is linked."""

from pathlib import Path

from setuptools import setup

HERE = Path(__file__).resolve().parent
for name in ("LICENSE", "nora/__init__.py", "nora/clients", "nora/host_cli"):
    link = HERE / name
    if not link.exists():
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(HERE.parents[1] / name)

setup()
