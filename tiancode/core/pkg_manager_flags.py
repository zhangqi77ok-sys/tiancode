"""Pure stdlib package-manager flag tables and corepack unwrapping helpers.

Shared by shell command guards and MCP launch verification without pulling
heavyweight MCP transports or HTTP client dependencies on cold start.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

_COREPACK_BIN = {
    "npm": "npm",
    "npx": "npx",
    "pnpm": "pnpm",
    "pnpx": "pnpm",
    "yarn": "yarn",
    "yarnpkg": "yarn",
}

_NPM_ALIASES = {
    "run-script": "run",
    "rum": "run",
    "urn": "run",
    "t": "test",
    "tst": "test",
    "add": "install",
    "i": "install",
    "in": "install",
    "ins": "install",
    "inst": "install",
    "insta": "install",
    "instal": "install",
    "isnt": "install",
    "isnta": "install",
    "isntal": "install",
    "isntall": "install",
    "it": "install-test",
    "cit": "install-ci-test",
    "clean-install-test": "install-ci-test",
    "sit": "install-ci-test",
    "clean-install": "ci",
    "ic": "ci",
    "install-clean": "ci",
    "isntall-clean": "ci",
    "unlink": "uninstall",
    "remove": "uninstall",
    "rm": "uninstall",
    "r": "uninstall",
    "un": "uninstall",
    "rb": "rebuild",
    "ln": "link",
    "up": "update",
    "upgrade": "update",
    "udpate": "update",
    "ddp": "dedupe",
    "x": "exec",
    "verison": "version",
}

_PNPM_ALIASES = {
    "run-script": "run",
    "t": "test",
    "tst": "test",
    "i": "install",
    "it": "install-test",
    "ln": "link",
    "rb": "rebuild",
    "rm": "uninstall",
    "un": "uninstall",
    "uni": "uninstall",
    "remove": "uninstall",
    "up": "update",
    "upgrade": "update",
    "ic": "ci",
    "clean-install": "ci",
    "install-clean": "ci",
    "ls": "list",
    "la": "ll",
    "c": "config",
    "dislink": "unlink",
}

_YARN_ALIASES = {
    "upgradeinteractive": "upgrade-interactive",
    "generatelockentry": "generate-lock-entry",
}

_MANAGER_ALIASES = {
    "npm": _NPM_ALIASES,
    "pnpm": _PNPM_ALIASES,
    "yarn": _YARN_ALIASES,
}

_NPM_VALUE_FLAGS = frozenset({
    "--_auth", "--access", "--also", "--audit-level", "--auth-type", "--before",
    "--ca", "--cache", "--cache-max", "--cache-min", "--cafile", "--call",
    "--cert", "--cidr", "--cpu", "--depth", "--diff", "--diff-dst-prefix",
    "--diff-src-prefix", "--diff-unified", "--editor", "--expect-result-count",
    "--fetch-retries", "--fetch-retry-factor", "--fetch-retry-maxtimeout",
    "--fetch-retry-mintimeout", "--fetch-timeout", "--git", "--globalconfig",
    "--heading", "--https-proxy", "--include", "--init-author-email",
    "--init-author-name", "--init-author-url", "--init-license", "--init-module",
    "--init-version", "--init.author.email", "--init.author.name",
    "--init.author.url", "--init.license", "--init.module", "--init.version",
    "--install-strategy", "--key", "--libc", "--local-address", "--location",
    "--lockfile-version", "--loglevel", "--logs-dir", "--logs-max",
    "--maxsockets", "--message", "--node-options", "--noproxy", "--omit",
    "--only", "--os", "--otp", "--package", "--pack-destination", "--prefix",
    "--preid", "--provenance-file", "--proxy", "--registry",
    "--replace-registry-host", "--save-prefix", "--sbom-format", "--sbom-type",
    "--scope", "--script-shell", "--searchexclude", "--searchlimit",
    "--searchopts", "--searchstaleness", "--shell", "--tag",
    "--tag-version-prefix", "--umask", "--user-agent", "--userconfig",
    "--viewer", "--which", "--workspace",
})
_NPM_SHORT_VALUES = frozenset({"C", "w", "c", "m", "L"})

_PNPM_LONG_VALUES = frozenset({
    "--dir", "--filter", "--prefix", "--cwd", "--config", "--reporter",
    "--loglevel", "--npm-path", "--use-node-version", "--workspace-concurrency",
    "--resume-from", "--store-dir", "--cache-dir", "--modules-dir",
    "--global-dir", "--virtual-store-dir", "--package-import-method",
    "--node-linker", "--registry", "--https-proxy", "--proxy", "--noproxy",
    "--userconfig", "--globalconfig", "--depth", "--filter-prod",
    "--test-pattern", "--changed-files-ignore-pattern",
})
_PNPM_SHORT_VALUES = frozenset({"C", "F"})

_YARN_VALUE_FLAGS = frozenset({
    "--cwd", "--cache-folder", "--global-folder", "--link-folder", "--modules-folder",
    "--mutex", "--network-concurrency", "--network-timeout", "--https-proxy", "--proxy",
    "--otp", "--preferred-cache-folder", "--registry", "--use-yarnrc",
})


def _program_name(token: str) -> str:
    name = Path(token).name.lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name


def _corepack_forward_plan(token: str) -> Optional[Tuple[str, str, List[str]]]:
    """Return `(spec, program, leading)` when corepack would forward `token`."""
    if not token or token.startswith("-") or token == "--":
        return None
    name, sep, version = token.partition("@")
    program = _COREPACK_BIN.get(name)
    if program is None:
        return None
    if name == "pnpx":
        spec = f"pnpm@{version}" if sep else "pnpm"
        return spec, "pnpm", ["dlx"]
    if name == "yarnpkg":
        return token, "yarn", []
    return token, program, []


def _unwrap_corepack(words: List[str]) -> List[str]:
    """Treat `corepack pnpm` as pnpm. Corepack forwards only its first argument."""
    if not words or _program_name(words[0]) != "corepack" or len(words) < 2:
        return words
    plan = _corepack_forward_plan(words[1])
    if plan is None:
        return words
    _spec, program, leading = plan
    return [program, *leading, *words[2:]]


def _canonicalize_manager(program: str, word: str) -> str:
    """Map `t` to `test` and `rb` to `rebuild`. Unknown words stay as written."""
    return _MANAGER_ALIASES.get(program, {}).get(word, word)
