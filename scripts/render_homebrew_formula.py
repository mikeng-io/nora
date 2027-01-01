"""Write Formula/nora.rb, by which `brew install mikeng-io/tap/nora` installs `nora-cli`.

The sdist is PyPI's, which has to be the one that was built. Its dependencies are those uv.lock
pins, PyPI's sdists too. Every value is checked before it goes into the Ruby text, and one that is
not of its exact form stops the formula from being written."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
#: Homebrew's own bottled formulae for dependencies it does not want built as resources:
#: `cryptography` would need Rust and a build of minutes on every computer that installs Nora.
#: It brings cffi, and Homebrew's virtualenv sees it beside the resources.
FROM_HOMEBREW = {"cryptography": 'depends_on "cryptography" => :no_linkage'}
#: One that Homebrew builds `cryptography` for.
PYTHON = "python@3.15"
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SDIST_URL = re.compile(r"https://files\.pythonhosted\.org/packages/[0-9a-f]{2}/[0-9a-f]{2}/"
                        r"[0-9a-f]{60}/([A-Za-z0-9][A-Za-z0-9._]*)-([0-9][A-Za-z0-9.]*)\.tar\.gz")
_SHA256 = re.compile(r"[0-9a-f]{64}")

_FORMULA = """\
class Nora < Formula
  include Language::Python::Virtualenv

  desc "Run Nora on your own computer with Docker, and call her API"
  homepage "https://heynora.bot"
  url "{url}"
  sha256 "{sha256}"
  license "MIT"

  {depends_on}

{resources}
  # pip fetches the build backend of each package.
  allow_network_access! :build

  def install
    virtualenv_install_with_resources
  end

  test do
    assert_match version.to_s, shell_output("#{{bin}}/nora --version")
    system bin/"nora", "init", "--help"
  end
end
"""
_RESOURCE = """\
  resource "{name}" do
    url "{url}"
    sha256 "{sha256}"
  end
"""


class FormulaError(ValueError):
    """Why no formula is written."""


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Sdist:
    """One source distribution on PyPI. One that is not of the exact form cannot be made."""

    name: str
    version: str
    url: str
    sha256: str

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise FormulaError(f"not a distribution's name: {self.name!r}")
        file = _SDIST_URL.fullmatch(self.url)
        if file is None:
            raise FormulaError(f"{self.name}: not the address of an sdist on PyPI: {self.url!r}")
        if (_canonical(file[1]), file[2]) != (self.name, self.version):
            raise FormulaError(f"{self.name} {self.version}: the address is of another file: "
                               f"{self.url!r}")
        if not _SHA256.fullmatch(self.sha256):
            raise FormulaError(f"{self.name}: not a SHA-256: {self.sha256!r}")


def published(answer: Any, version: str) -> Sdist:
    """The sdist of nora-cli `version`, from PyPI's own answer about that release."""
    if not _VERSION.fullmatch(version):
        raise FormulaError(f"not a release's version: {version!r}")
    try:
        said = (answer["info"]["name"], answer["info"]["version"])
        found = [(str(one["url"]), str(one["digests"]["sha256"])) for one in answer["urls"]
                 if one["packagetype"] == "sdist" and one["yanked"] is False]
    except (KeyError, TypeError):
        raise FormulaError("PyPI's answer is not of the form it documents") from None
    if said != ("nora-cli", version):
        raise FormulaError(f"PyPI answered about {said}, not nora-cli {version}")
    if len(found) != 1:
        raise FormulaError(f"PyPI has {len(found)} usable sdists of nora-cli {version}, not one")
    return Sdist("nora-cli", version, *found[0])


def same_bytes(sdist: Sdist, built: bytes) -> None:
    """That PyPI has the very sdist this release's build made and tried."""
    if (found := hashlib.sha256(built).hexdigest()) != sdist.sha256:
        raise FormulaError(f"PyPI's sdist has the SHA-256 {sdist.sha256}, the built one {found}")


def locked(lock: Mapping[str, Any], wanted: Sequence[str]) -> tuple[Sdist, ...]:
    """The pinned sdists of `wanted` and of all they need, but for what Homebrew brings."""
    packages: dict[str, list[Any]] = {}
    for package in lock.get("package", ()):
        packages.setdefault(package["name"], []).append(package)
    found: dict[str, Sdist] = {}
    waiting = [_canonical(name) for name in wanted]
    while waiting:
        name = waiting.pop()
        if name in found or name in FROM_HOMEBREW:
            continue
        pinned = packages.get(name, [])
        if len(pinned) != 1 or "sdist" not in pinned[0]:
            raise FormulaError(f"uv.lock pins no single sdist of {name}")
        (package,) = pinned
        kind, _, digest = str(package["sdist"].get("hash", "")).partition(":")
        if kind != "sha256":
            raise FormulaError(f"uv.lock has no SHA-256 of {name}")
        found[name] = Sdist(name, package["version"], package["sdist"].get("url", ""), digest)
        waiting += [need["name"] for need in package.get("dependencies", ())]
    return tuple(found[name] for name in sorted(found))


def dependencies(project: Mapping[str, Any]) -> tuple[str, ...]:
    """The names nora-cli declares, without their bounds."""
    named = [re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", text)
             for text in project["project"]["dependencies"]]
    if not named or None in named:
        raise FormulaError("the package's dependencies cannot be read")
    return tuple(_canonical(one[0]) for one in named if one)


def render(sdist: Sdist, resources: Sequence[Sdist], needs: Sequence[str]) -> str:
    """The formula's text. `needs` are the declared dependencies, `resources` the pinned ones."""
    from_homebrew = [FROM_HOMEBREW[name] for name in needs if name in FROM_HOMEBREW]
    if any(one.name == "pyyaml" for one in resources):
        from_homebrew.append('depends_on "libyaml"')
    return _FORMULA.format(
        url=sdist.url, sha256=sdist.sha256,
        depends_on="\n  ".join(sorted([*from_homebrew, f'depends_on "{PYTHON}"'])),
        resources="\n".join(
            _RESOURCE.format(name=one.name, url=one.url, sha256=one.sha256) for one in resources))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="the release, such as 8.0.125")
    parser.add_argument("--pypi-json", type=Path, required=True,
                        help="what https://pypi.org/pypi/nora-cli/<version>/json answered")
    parser.add_argument("--sdist", type=Path, required=True,
                        help="the sdist that was built, which PyPI's has to equal")
    parser.add_argument("--out", type=Path, required=True, help="where to write the formula")
    args = parser.parse_args()
    try:
        sdist = published(json.loads(args.pypi_json.read_text(encoding="utf-8")), args.version)
        same_bytes(sdist, args.sdist.read_bytes())
        needs = dependencies(tomllib.loads(
            (ROOT / "packages/nora-cli/pyproject.toml").read_text(encoding="utf-8")))
        lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
        text = render(sdist, locked(lock, needs), needs)
    except ValueError as exc:
        parser.exit(1, f"error: {exc}\n")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print(f"{args.out}: nora-cli {args.version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
