"""Commands that a safe-looking argv actually runs.

`timeout 5 sudo` is peeled before the danger patterns run. These are the
cases that stay hidden after that peel: `sed` executes the `e` flag,
`sqlite3 .shell` runs a shell, `git -c` and `git config` plant a shell,
`find -exec` and `xargs` run the utility they name, `ansible -a` is a
command, `ssh -o ProxyCommand` runs on this machine, and `tar --to-command`,
`-I`, and `--checkpoint-action=exec` run a program. `sort --compress-program`
and `scp -S` exec a program. `env --split-string` runs its string.
`vim -c`, `emacs --eval`, and a `groff -U` heredoc run a shell that is not
the outer command. `pic -U` and `groff -U -p` run a `sh` request from a
heredoc. `sftp -S` and `sftp -D` exec a program, `tar --rsh-command` does
too when the archive is remote, `zip -T -TT` runs a shell, and
`gcc -wrapper` execs its wrapper. `pnpm exec` forwards its tail. `perl -d`
runs `PERL5DB`, and so does `prove` when `PERL5OPT=-d`. `go build
-toolexec` and `go test`/`go run -exec` exec that program; `go build -n`
still runs `-toolexec`, while `-n` and `go test -c` do not run `-exec`.
`git config --edit`, `notes append`/`edit`, `merge`/`cherry-pick`/`revert
--edit`, and `filter-branch --*-filter` run a shell. Signing runs
`gpg.program`, `gpg.ssh.program`, or `gpg.x509.program` for `commit`, `tag`,
`cherry-pick`, `revert`, `merge`, `rebase`, and `am`. `trailer.<name>.cmd`
runs for `commit --trailer` and `interpret-trailers`. `difftool.<tool>.cmd`
runs when the prompt is off. `git archive` runs `tar.<format>.command`
for `tar.gz`, `tgz`, and `zip`. Verifying a signature runs `gpg.program`.
`mergetool.<tool>.cmd` runs when its prompt is off. `credential fill` runs
`GIT_ASKPASS` or `core.askPass`. `web--browse` runs `browser.<tool>.cmd`.
`log`/`show`/`format-patch`/`whatchanged`/`stash show` run an external diff
when `--ext-diff` is set. `GIT_SSH_COMMAND` replaces `core.sshCommand`, and
`GIT_SSH` is the program when neither is set. `archive --remote` uses that
program only for an ssh URL. `core.gitProxy` / `GIT_PROXY_COMMAND` is the
program `git://` contacts. `gpg.ssh.defaultKeyCommand` runs when an ssh
signature has no signing key. `grep -O` and `interactive.diffFilter` are
shells. A local `remote.<name>.uploadpack` / `receivepack` is a shell.
A pipe whose program is not in the text (`sed e`, `.shell` with no command,
`pic -U`) is unseen. `ext::` runs its command when the ext transport is
allowed (`protocol.ext.allow`, `protocol.allow`, or `GIT_ALLOW_PROTOCOL`).
`url.*.insteadOf` can rewrite an ordinary URL into that command. On `push`,
a matching `pushInsteadOf` wins. A non-shell alias is expanded before those
checks. An absolute `include.path` from `-c` or `GIT_CONFIG_*` is applied in
order when a loader is given.
The caller checks each returned string with the same danger rules. This is
not a language parser.
"""

from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple


_GIT_BUILTINS = frozenset({
    "add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch",
    "bugreport", "bundle", "cat-file", "check-attr", "check-ignore", "check-mailmap",
    "check-ref-format", "checkout", "checkout--worker", "checkout-index", "cherry",
    "cherry-pick", "clean", "clone", "column", "commit", "commit-graph", "commit-tree",
    "config", "count-objects", "credential", "credential-cache", "credential-cache--daemon",
    "credential-store", "describe", "diagnose", "diff", "diff-files", "diff-index",
    "diff-tree", "difftool", "fast-export", "fast-import", "fetch", "fetch-pack",
    "fmt-merge-msg", "for-each-ref", "for-each-repo", "format-patch", "fsck",
    "fsck-objects", "fsmonitor--daemon", "gc", "get-tar-commit-id", "grep", "hash-object",
    "help", "hook", "index-pack", "init", "init-db", "interpret-trailers", "log",
    "ls-files", "ls-remote", "ls-tree", "mailinfo", "mailsplit", "maintenance", "merge",
    "merge-base", "merge-file", "merge-index", "merge-ours", "merge-recursive",
    "merge-recursive-ours", "merge-recursive-theirs", "merge-subtree", "merge-tree",
    "mktag", "mktree", "multi-pack-index", "mv", "name-rev", "notes", "pack-objects",
    "pack-redundant", "pack-refs", "patch-id", "pickaxe", "prune", "prune-packed",
    "pull", "push", "range-diff", "read-tree", "rebase", "receive-pack", "reflog",
    "remote", "remote-ext", "remote-fd", "repack", "replace", "rerere", "reset",
    "restore", "rev-list", "rev-parse", "revert", "rm", "send-pack", "shortlog",
    "show", "show-branch", "show-index", "show-ref", "sparse-checkout", "stage",
    "stash", "status", "stripspace", "submodule--helper", "switch", "symbolic-ref",
    "tag", "unpack-file", "unpack-objects", "update-index", "update-ref",
    "update-server-info", "upload-archive", "upload-archive--writer", "upload-pack",
    "var", "verify-commit", "verify-pack", "verify-tag", "version", "whatchanged",
    "worktree", "write-tree",
})
# Proved to invoke core.fsmonitor. A later git command is not assumed.
# `show` and `log` were proved not to. `stash list` was not, but `stash`
# stays because `stash push` was. `repack` was proved, including `-n`.
_GIT_FS_COMMANDS = frozenset({
    "status", "diff", "checkout", "ls-files", "stash", "merge", "commit",
    "add", "reset", "restore", "rebase", "update-index", "diff-files",
    "diff-index", "grep", "blame", "annotate", "checkout-index", "mv", "rm",
    "repack",
})
# The value is only refused when it is itself dangerous, so a local fetch
# that would not have called ssh is an acceptable extra block.
_GIT_SSH_COMMANDS = frozenset({
    "ls-remote", "fetch", "pull", "push", "clone", "submodule",
    "fetch-pack", "send-pack",
})
# `git://` runs core.gitProxy on this machine. ssh and https do not.
_GIT_PROXY_COMMANDS = frozenset({
    "ls-remote", "fetch", "pull", "clone", "fetch-pack",
})
_LOCAL_HELPER_COMMANDS = frozenset({"fetch", "pull", "ls-remote", "push"})
_GIT_CONFIG_READS = frozenset({
    "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color",
    "--get-colorbool", "--unset", "--unset-all", "--list", "-l", "--edit", "-e",
    "--rename-section", "--remove-section", "--show-origin", "--show-scope",
    "--help", "--version",
})
_GIT_GLOBAL_VALUES = frozenset({
    "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path",
    "--super-prefix", "--list-cmds", "-c", "--config-env",
})
_GIT_CONFIG_VALUES = frozenset({"-f", "--file", "--blob", "--default", "--type", "--comment"})
_SHELL_KEYS = frozenset({
    "core.fsmonitor", "core.sshcommand", "core.editor", "core.askpass",
    "tar.tar.gz.command", "tar.tgz.command", "tar.zip.command",
})
_SOURCE_HOOKS = {
    "commit": ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"),
    "merge": ("pre-merge-commit", "commit-msg", "post-merge"),
    "checkout": ("post-checkout",),
    "switch": ("post-checkout",),
    "rebase": ("pre-rebase", "post-checkout", "post-rewrite"),
    "push": ("pre-push",),
    "am": ("applypatch-msg", "pre-applypatch", "post-applypatch"),
}
# Hooks in the repository that receives a push. The source repo's pre-push
# hook is separate and lives in `_SOURCE_HOOKS`.
RECEIVE_HOOKS = (
    "pre-receive", "update", "post-receive", "post-update", "push-to-checkout",
    "reference-transaction",
)
_INDEX_HOOK_COMMANDS = frozenset({
    "add", "status", "commit", "checkout", "reset", "switch",
    "update-index", "mv", "rm", "restore",
})
_ALIAS_DEPTH = 8
_KNOWN_BROWSERS = frozenset({
    "firefox", "iceweasel", "seamonkey", "iceape", "chrome", "google-chrome",
    "chromium", "chromium-browser", "konqueror", "opera", "w3m", "elinks",
    "links", "lynx", "dillo", "open", "start", "cygstart", "xdg-open",
})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_END = frozenset({";", "+", r"\;"})
_ANSIBLE_MODULES = frozenset({"command", "shell", "raw"})
_ANSIBLE_TEST_VALUES = frozenset({
    "--truncate", "--export", "--docker-network", "--docker-terminate",
    "--python", "--python-interpreter", "--docker-seccomp", "--docker-memory",
    "--controller", "--target-posix",
})
_ANSIBLE_TEST_OPTIONAL = frozenset({"--color", "--docker"})
_SED_SUBST = frozenset({"s", "y"})
_SED_LINE = frozenset({"a", "c", "i"})
_BACKREF = re.compile(r"(?<!\\)(?:\\\\)*\\[1-9]")
_SLOT_KEY = re.compile(r"^GIT_CONFIG_KEY_(\d+)$")
_SLOT_VALUE = re.compile(r"^GIT_CONFIG_VALUE_(\d+)$")


def _execution():
    from tiancode.tools import execution

    return execution


def _plain(word: str) -> str:
    return _execution()._unquote_shell_word(word).strip()


def _shell_join(words: Sequence[str]) -> str:
    """Join argv the way the shell would see it again, keeping spaces inside quotes."""
    rendered: List[str] = []
    for word in words:
        if word and not re.search(r"[\s;|&<>\"'$\\*?()]", word):
            rendered.append(word)
            continue
        rendered.append("'" + word.replace("'", "'\\''") + "'")
    return " ".join(rendered)


def _basename(word: str) -> str:
    return _execution()._command_basename(_plain(word))


def concealed_commands(raw: str) -> List[str]:
    """Shell text this command will run that the outer words do not show."""
    commands, _unseen = _scan(raw)
    return commands


def conceals_unseen_input(raw: str) -> bool:
    """True when the executed text is not present, as with a bare `sed e`."""
    _commands, unseen = _scan(raw)
    return unseen


def commands_git_will_run(
    words: Sequence[str],
    assignments: Sequence[str],
    *,
    file_config: Optional[Dict[str, str]] = None,
    parent_env: Optional[Dict[str, str]] = None,
    credential_helpers: Optional[Sequence[str]] = None,
    default_remote: str = "",
    include_loader: Optional[Callable[[str], Tuple[Dict[str, str], Optional[str]]]] = None,
    includeif_matches: Optional[Callable[[str], bool]] = None,
    include_errors: Optional[List[str]] = None,
) -> List[str]:
    """Shell strings this git argv would execute.

    On-disk config is the base. `GIT_CONFIG_*` from the parent and from this
    command override it, and `-c` wins. A non-shell alias is expanded first,
    so `alias.st=status` still runs the programs `status` would run. A `git
    config` write of a shell-valued key is included even when this invocation
    would not run it yet. `credential_helpers` are the on-disk helpers in the
    order git will try them, before `-c`. An empty `-c credential.helper=`
    clears that list.
    """
    if not words or _basename(words[0]) != "git":
        return []
    config = effective_git_config(
        words,
        assignments,
        file_config,
        parent_env,
        include_loader=include_loader,
        includeif_matches=includeif_matches,
        include_errors=include_errors,
    )
    if include_errors:
        return []
    expanded, error = _expand_git_alias(list(words), config)
    if error:
        return []
    found = _triggered_git_commands(
        config, expanded, assignments, parent_env or {}, default_remote
    )
    found.extend(_credential_shells(expanded, list(credential_helpers or [])))
    found.extend(_planted_git_commands(expanded))
    return [item for item in found if item.strip()]


def _scan(raw: str) -> Tuple[List[str], bool]:
    execution = _execution()
    from tiancode.tools.command_scan import _heredoc_entries

    commands: List[str] = []
    unseen = False
    heredocs = _heredoc_entries(raw)
    for segment in execution._quote_aware_segments(raw):
        parts = execution._pipe_parts(segment)
        for index, part in enumerate(parts):
            raw_words = execution._split_words(part.strip())
            commands.extend(_env_split_commands(raw_words))
            peeled = execution._peel_prefixes(raw_words)
            if peeled is None:
                continue
            assignments, command = peeled
            command = execution._shell_words(command)
            if not command:
                continue
            from tiancode.core.pkg_manager_flags import _unwrap_corepack

            command = _unwrap_corepack([_plain(word) for word in command])
            if not command:
                continue
            # A launcher or env/nice wrapper was in front of this command.
            # The patterns never see `sudo` in `env -C /tmp sudo` unless the
            # inner argv is checked on its own. Quote-aware words keep a
            # value like `xvfb-run -s '-screen 0 1x1x8'` in one piece.
            outer = _plain_command_words(raw_words)
            inner = [_plain(word) for word in command]
            if inner and inner != outer:
                commands.append(_shell_join(inner))
            program = _basename(command[0])
            previous = parts[index - 1] if index else ""
            extra, hidden = _commands_of(program, command, assignments, previous, heredocs)
            commands.extend(extra)
            unseen = unseen or hidden
    return commands, unseen


def _plain_command_words(words: Sequence[str]) -> List[str]:
    """Words after leading assignments, with one layer of quotes removed."""
    execution = _execution()
    index = 0
    while index < len(words) and execution._is_assignment_word(words[index]):
        index += 1
    return [_plain(word) for word in words[index:]]


def _commands_of(
    program: str,
    command: Sequence[str],
    assignments: Sequence[str],
    previous: str,
    heredocs: Sequence[Tuple[Sequence[str], str]],
) -> Tuple[List[str], bool]:
    if program == "sed":
        return _sed_commands(command)
    if program in {"sqlite3", "sqlite"}:
        return _sqlite_commands(command, previous, heredocs)
    if program == "git":
        return commands_git_will_run(command, assignments), False
    if program == "find":
        return _find_commands(command), False
    if program == "xargs":
        return _xargs_commands(command), False
    if program == "ansible":
        return _ansible_commands(command), False
    if program == "ansible-test":
        return _ansible_test_commands(command), False
    if program in {"ssh", "scp", "sftp"}:
        found = _ssh_proxy_commands(command)
        if program in {"scp", "sftp"}:
            found.extend(_scp_program(command))
        if program == "sftp":
            found.extend(_sftp_server(command))
        return found, False
    if program == "tar":
        return _tar_commands(command, assignments), False
    if program == "zip":
        return _zip_commands(command), False
    if program in {"gcc", "g++"} or program.endswith("-gcc") or program.endswith("-g++"):
        return _compiler_wrappers(command), False
    if program == "pic":
        return _pic_commands(command, heredocs), False
    if program == "perl":
        return _perl_debug_commands(command, assignments), False
    if program == "prove":
        # prove is a perl program. Its own flags are not `perl -d`; the
        # debugger still starts when PERL5OPT asks for it.
        return _perl_debug_commands(["perl"], assignments), False
    if program == "go":
        return commands_go_will_run(command, assignments), False
    if program == "sort":
        return _sort_commands(command), False
    if program in {"vim", "vi", "ex", "view"}:
        return _vim_commands(command), False
    if program == "emacs":
        return _emacs_commands(command), False
    if program in {"groff", "troff", "nroff"}:
        return _roff_commands(command, heredocs), False
    if program in {"npm", "pnpm", "yarn"}:
        tail = _package_exec_tail(program, command[1:])
        if tail:
            return [_shell_join(tail)], False
    return [], False


def _sed_commands(command: Sequence[str]) -> Tuple[List[str], bool]:
    scripts = _sed_scripts(command)
    commands: List[str] = []
    unseen = False
    for script in scripts:
        extra, hidden = _scan_sed_script(script)
        commands.extend(extra)
        unseen = unseen or hidden
    return commands, unseen


def _sed_scripts(command: Sequence[str]) -> List[str]:
    """Scripts from `-e` and the positional program. `-f file` is explicit."""
    scripts: List[str] = []
    saw_file = False
    index = 1
    while index < len(command):
        word = command[index]
        if word == "--":
            rest = command[index + 1 :]
            if rest and not scripts and not saw_file:
                scripts.append(_plain(rest[0]))
            break
        if word in {"-e", "--expression"}:
            if index + 1 < len(command):
                scripts.append(_plain(command[index + 1]))
                index += 2
                continue
            break
        if word.startswith("--expression="):
            scripts.append(_plain(word.split("=", 1)[1]))
            index += 1
            continue
        if word.startswith("--file="):
            saw_file = True
            index += 1
            continue
        if word in {"-f", "--file"}:
            saw_file = True
            index += 2
            continue
        if word.startswith("-") and not word.startswith("--"):
            cluster = word[1:]
            if "e" in cluster:
                rest = cluster.split("e", 1)[1]
                if rest:
                    scripts.append(_plain(rest))
                    index += 1
                    continue
                if index + 1 < len(command):
                    scripts.append(_plain(command[index + 1]))
                    index += 2
                    continue
            if "f" in cluster:
                saw_file = True
                rest = cluster.split("f", 1)[1]
                index += 1 if rest else 2
                continue
            index += 1
            continue
        if word.startswith("--"):
            index += 1
            continue
        if not scripts and not saw_file:
            scripts.append(_plain(word))
        break
    return scripts


def _scan_sed_script(script: str) -> Tuple[List[str], bool]:
    commands: List[str] = []
    unseen = False
    index = 0
    limit = len(script)
    while index < limit:
        while index < limit and script[index] in " \t\r":
            index += 1
        if index >= limit:
            break
        char = script[index]
        if char == "\n":
            index += 1
            continue
        if char in ";{}":
            index += 1
            continue
        if char == "#":
            newline = script.find("\n", index)
            index = limit if newline < 0 else newline + 1
            continue
        index = _skip_sed_addresses(script, index)
        if index >= limit:
            break
        if script[index] == "!":
            index += 1
            while index < limit and script[index] in " \t":
                index += 1
            if index >= limit:
                break
        char = script[index]
        if char in _SED_SUBST:
            parsed = _sed_substitution(script, index)
            if parsed is None:
                index += 1
                continue
            replacement, flags, index = parsed
            if char == "s" and "e" in flags:
                if _sed_replacement_is_unseen(replacement):
                    unseen = True
                else:
                    rendered = _sed_unescape(replacement).strip()
                    if rendered:
                        commands.append(rendered)
            continue
        if char == "e":
            end = index + 1
            while end < limit and script[end] not in ";\n":
                end += 1
            body = script[index + 1 : end].strip()
            if body:
                commands.append(body)
            else:
                unseen = True
            index = end
            continue
        if char in _SED_LINE:
            newline = script.find("\n", index)
            index = limit if newline < 0 else newline + 1
            continue
        end = index + 1
        while end < limit and script[end] not in ";\n":
            end += 1
        index = end
    return commands, unseen


def _skip_sed_addresses(script: str, index: int) -> int:
    for _ in range(2):
        nxt = _skip_one_sed_address(script, index)
        if nxt == index:
            return index
        index = nxt
        while index < len(script) and script[index] in " \t":
            index += 1
        if index >= len(script) or script[index] != ",":
            return index
        index += 1
        while index < len(script) and script[index] in " \t":
            index += 1
    return index


def _skip_one_sed_address(script: str, index: int) -> int:
    if index >= len(script):
        return index
    char = script[index]
    if char.isdigit():
        while index < len(script) and script[index].isdigit():
            index += 1
        return index
    if char == "$":
        return index + 1
    if char in "+~" and index + 1 < len(script) and script[index + 1].isdigit():
        index += 1
        while index < len(script) and script[index].isdigit():
            index += 1
        return index
    delim = ""
    if char == "\\":
        if index + 2 >= len(script):
            return index
        delim = script[index + 1]
        index += 2
    elif char == "/":
        delim = "/"
        index += 1
    else:
        return index
    while index < len(script):
        if script[index] == "\\":
            index += 2
            continue
        if script[index] == delim:
            return index + 1
        if script[index] == "\n":
            return index
        index += 1
    return index


def _sed_substitution(script: str, index: int) -> Optional[Tuple[str, str, int]]:
    if index + 1 >= len(script):
        return None
    delim = script[index + 1]
    if delim.isalnum() or delim in " \t\n\\;{}":
        return None
    parts: List[str] = []
    buf: List[str] = []
    cursor = index + 2
    while cursor < len(script) and len(parts) < 2:
        char = script[cursor]
        if char == "\\":
            buf.append(script[cursor : cursor + 2] if cursor + 1 < len(script) else "\\")
            cursor += 2
            continue
        if char == delim:
            parts.append("".join(buf))
            buf = []
            cursor += 1
            continue
        if char == "\n":
            return None
        buf.append(char)
        cursor += 1
    if len(parts) < 2:
        return None
    flags: List[str] = []
    while cursor < len(script) and script[cursor].isalpha():
        flags.append(script[cursor])
        cursor += 1
    return parts[1], "".join(flags), cursor


def _sed_replacement_is_unseen(replacement: str) -> bool:
    """True when `&` or a backreference makes the executed text depend on input.

    `\\&` is a literal ampersand. `s/foo/bar/e` runs `bar`.
    """
    index = 0
    while index < len(replacement):
        if replacement[index] == "\\" and index + 1 < len(replacement):
            index += 2
            continue
        if replacement[index] == "&":
            return True
        index += 1
    return _BACKREF.search(replacement) is not None


def _sed_unescape(text: str) -> str:
    rendered: List[str] = []
    index = 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text):
            rendered.append(text[index + 1])
            index += 2
            continue
        rendered.append(text[index])
        index += 1
    return "".join(rendered)


def _sqlite_commands(
    command: Sequence[str],
    previous: str,
    heredocs: Sequence[Tuple[Sequence[str], str]],
) -> Tuple[List[str], bool]:
    texts = [_plain(word) for word in command[1:] if not _plain(word).startswith("-")]
    if previous:
        texts.extend(_echo_literals(previous))
    for words, body in heredocs:
        if words and _basename(words[0]) in {"sqlite3", "sqlite"}:
            texts.append(body)
    commands: List[str] = []
    unseen = False
    for text in texts:
        extra, hidden = _dot_shells(text)
        commands.extend(extra)
        unseen = unseen or hidden
    return commands, unseen


def _dot_shells(text: str) -> Tuple[List[str], bool]:
    commands: List[str] = []
    unseen = False
    lines = text.splitlines() or [text]
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("."):
            continue
        head, _, rest = stripped.partition(" ")
        if head.lower() not in {".shell", ".system"}:
            continue
        body = rest.strip()
        if body:
            commands.append(body)
        else:
            unseen = True
    return commands, unseen


def _echo_literals(part: str) -> List[str]:
    execution = _execution()
    peeled = execution._peel_prefixes(execution._split_words(part.strip()))
    if peeled is None:
        return []
    _assignments, command = peeled
    command = execution._shell_words(command)
    if not command:
        return []
    program = _basename(command[0])
    if program not in {"echo", "printf"}:
        return []
    literals: List[str] = []
    for word in command[1:]:
        plain = _plain(word)
        if program == "echo" and plain in {"-n", "-e", "-E"}:
            continue
        if plain:
            literals.append(plain)
    return literals


def effective_git_config(
    words: Sequence[str],
    assignments: Sequence[str],
    file_config: Optional[Dict[str, str]] = None,
    parent_env: Optional[Dict[str, str]] = None,
    *,
    include_loader: Optional[Callable[[str], Tuple[Dict[str, str], Optional[str]]]] = None,
    includeif_matches: Optional[Callable[[str], bool]] = None,
    include_errors: Optional[List[str]] = None,
) -> Dict[str, str]:
    """Config git will see: on-disk, then `GIT_CONFIG_*`, then `-c`.

    Later keys replace earlier ones, including keys loaded from an absolute
    `include.path` that sits between them. A relative `-c` include is not
    loaded: git rejects it and does not run the file. Repeated credential
    helpers are not stored here; the credential path keeps every value.
    """
    config = {key.lower(): value for key, value in (file_config or {}).items()}
    for key, value in _ordered_config_pairs(words, assignments, parent_env or {}):
        spec = _include_spec(key)
        if spec is not None and include_loader is not None and value.startswith("/"):
            kind, condition = spec
            if kind == "if" and (includeif_matches is None or not includeif_matches(condition)):
                continue
            loaded, error = include_loader(value)
            if error:
                if include_errors is not None:
                    include_errors.append(error)
                return config
            for item_key, item_value in (loaded or {}).items():
                config[item_key.lower()] = item_value
            continue
        lowered = key.strip().lower()
        if lowered:
            config[lowered] = value
    return config


def _ordered_config_pairs(
    words: Sequence[str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> List[Tuple[str, str]]:
    """`GIT_CONFIG_*` slots, then `-c`, keeping duplicates and key case."""
    env = dict(parent_env)
    for name, value in _assignment_pairs(assignments):
        if name.startswith("GIT_CONFIG_"):
            env[name] = value
    return _slot_pairs(env) + _inline_git_pairs(words)


def _include_spec(key: str) -> Optional[Tuple[str, str]]:
    """`("path", "")` or `("if", condition)`. The condition keeps its case."""
    raw = key.strip()
    lowered = raw.lower()
    if lowered == "include.path":
        return ("path", "")
    prefix = "includeif."
    suffix = ".path"
    if (
        lowered.startswith(prefix)
        and lowered.endswith(suffix)
        and len(raw) > len(prefix) + len(suffix)
    ):
        condition = raw[len(prefix) : len(raw) - len(suffix)]
        if condition:
            return ("if", condition)
    return None


def _inline_git_config(words: Sequence[str]) -> Dict[str, str]:
    config: Dict[str, str] = {}
    for key, value in _inline_git_pairs(words):
        config[key.lower()] = value
    return config


def _inline_git_pairs(words: Sequence[str]) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if name in {"--version", "--help", "-h"}:
            break
        if word.startswith("-"):
            index += 1
            if name in {"-c", "--config-env"} and not eq and index < len(words):
                if name == "-c":
                    pair = _raw_config_pair(words[index])
                    if pair is not None:
                        pairs.append(pair)
                index += 1
                continue
            if name == "-c" and eq:
                pair = _raw_config_pair(word)
                if pair is not None:
                    pairs.append(pair)
            elif name in _GIT_GLOBAL_VALUES and not eq and index < len(words):
                index += 1
            continue
        break
    return pairs


def _raw_config_pair(word: str) -> Optional[Tuple[str, str]]:
    text = _plain(word)
    if "=" not in text:
        return None
    key, value = text.split("=", 1)
    key = key.strip()
    if not key:
        return None
    return key, _plain(value).strip()


def _config_pair(word: str) -> Optional[Tuple[str, str]]:
    pair = _raw_config_pair(word)
    if pair is None:
        return None
    return pair[0].lower(), pair[1]


def _expand_git_alias(
    words: Sequence[str], config: Dict[str, str], depth: int = 0
) -> Tuple[List[str], Optional[str]]:
    """Replace a non-shell alias with the command it names.

    `alias.st=status` becomes `status`, and the original arguments stay.
    A `!` alias is left in place for the shell-alias check. A cycle stops
    at `_ALIAS_DEPTH` instead of following itself forever.
    """
    if depth > _ALIAS_DEPTH:
        return list(words), "git 别名展开层数过多，已拒绝执行"
    split = _split_git_argv(words)
    if split is None:
        return list(words), None
    prefix, sub, rest = split
    if not sub or sub in _GIT_BUILTINS:
        return list(words), None
    alias = config.get(f"alias.{sub}", "")
    if not alias.strip() or alias.lstrip().startswith("!"):
        return list(words), None
    try:
        import shlex

        parts = shlex.split(alias)
    except ValueError:
        parts = alias.split()
    if not parts:
        return list(words), None
    return _expand_git_alias(prefix + parts + rest, config, depth + 1)


def _split_git_argv(words: Sequence[str]) -> Optional[Tuple[List[str], str, List[str]]]:
    """Global options, the subcommand, and the words after it."""
    if not words:
        return None
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            if index + 1 >= len(words):
                return None
            return list(words[: index + 1]), _basename(words[index + 1]), list(words[index + 2 :])
        name, eq, _value = word.partition("=")
        if name in {"--version", "--help", "-h"}:
            return None
        if word.startswith("-") and word != "-":
            index += 1
            if name in _GIT_GLOBAL_VALUES and not eq and index < len(words):
                index += 1
            continue
        return list(words[:index]), _basename(word), list(words[index + 1 :])
    return None


def _git_subcommand(words: Sequence[str]) -> str:
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            return _basename(words[index + 1]) if index + 1 < len(words) else ""
        name, eq, _value = word.partition("=")
        if name in {"--version", "--help", "-h"}:
            return ""
        if word.startswith("-"):
            index += 1
            if name in _GIT_GLOBAL_VALUES and not eq and index < len(words):
                index += 1
            continue
        return _basename(word)
    return ""


def _git_args(words: Sequence[str]) -> List[str]:
    """Words after the subcommand."""
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            return list(words[index + 2 :]) if index + 1 < len(words) else []
        name, eq, _value = word.partition("=")
        if word.startswith("-"):
            index += 1
            if name in _GIT_GLOBAL_VALUES and not eq and index < len(words):
                index += 1
            continue
        return list(words[index + 1 :])
    return []


def _env_override(name: str, assignments: Sequence[str], parent_env: Dict[str, str]) -> Optional[str]:
    """The assignment in this command, otherwise the parent environment.

    None means the variable was not set. An empty string was set and wins
    over a later fallback, the same way an empty `GIT_EXTERNAL_DIFF` does.
    """
    chosen: Optional[str] = None
    for key, value in _assignment_pairs(assignments):
        if key == name:
            chosen = value
    if chosen is None and name in parent_env:
        chosen = parent_env[name]
    return chosen


def _add_editor(
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> str:
    """Editor for `git add -e`. An empty `GIT_EDITOR` does not fall back.

    Git tries that empty name and never reaches `core.editor`. Other editor
    commands keep `_resolved_editor`, which still falls through.
    """
    git_editor = _env_override("GIT_EDITOR", assignments, parent_env)
    if git_editor is not None:
        return git_editor.strip()
    return _resolved_editor(config, assignments, parent_env)


def _resolved_editor(
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> str:
    """The editor git runs on a dumb terminal.

    `GIT_EDITOR` beats `core.editor`, which beats `EDITOR`. `VISUAL` was not
    used when the terminal was dumb, so it is not consulted here.
    """
    git_editor = _env_override("GIT_EDITOR", assignments, parent_env)
    if git_editor is not None and git_editor.strip():
        return git_editor.strip()
    configured = config.get("core.editor", "").strip()
    if configured:
        return configured
    editor = _env_override("EDITOR", assignments, parent_env)
    if editor is not None and editor.strip():
        return editor.strip()
    return ""


def _resolved_sequence_editor(
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> str:
    """The editor `git rebase -i` opens before it falls back to the commit editor."""
    sequence = _env_override("GIT_SEQUENCE_EDITOR", assignments, parent_env)
    if sequence is not None and sequence.strip():
        return sequence.strip()
    configured = config.get("sequence.editor", "").strip()
    if configured:
        return configured
    return _resolved_editor(config, assignments, parent_env)


def _git_bool(value: str) -> bool:
    return value.strip().lower() in {"true", "yes", "on", "1"}


def _flag_present(args: Sequence[str], names: frozenset) -> bool:
    for word in args:
        if word == "--":
            return False
        name = word.split("=", 1)[0]
        if name in names:
            return True
        if (
            len(name) == 2
            and name.startswith("-")
            and not name.startswith("--")
            and name in names
        ):
            return True
    return False


def _rebase_is_interactive(words: Sequence[str]) -> bool:
    if _git_subcommand(words) != "rebase":
        return False
    # `--edit-todo` opens the sequence editor on a rebase that is already going.
    return _flag_present(_git_args(words), frozenset({"-i", "--interactive", "--edit-todo"}))


def _tag_uses_editor(words: Sequence[str]) -> bool:
    """Annotated or signed tags open the editor unless `-m` or `-F` gave a message.

    `git tag -a` and `git tag -s` were proved. `git tag -a -m` was not.
    """
    if _git_subcommand(words) != "tag":
        return False
    annotated = False
    has_message = False
    index = 0
    args = _git_args(words)
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if name in {"-a", "--annotate", "-s", "--sign"}:
            annotated = True
        if name in {"-u", "--local-user"}:
            annotated = True
            if not eq:
                index += 2
                continue
        if name in {"-m", "--message", "-F", "--file"}:
            has_message = True
            if not eq:
                index += 2
                continue
        index += 1
    return annotated and not has_message


def _notes_uses_editor(words: Sequence[str]) -> bool:
    """`notes add` and `notes append` open the editor unless `-m` gave a message.

    `notes edit` always opens it. `notes add -m` and `notes append -m` do not.
    `notes show` does not.
    """
    if _git_subcommand(words) != "notes":
        return False
    action = ""
    has_message = False
    index = 0
    args = _git_args(words)
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if name in {"-m", "--message", "-F", "--file", "-c", "--reuse-message", "-C", "--reedit-message"}:
            has_message = True
            if not eq and name in {"-m", "--message", "-F", "--file", "-c", "--reuse-message", "-C"}:
                index += 2
                continue
        if word.startswith("-"):
            index += 1
            continue
        if not action:
            action = _plain(word)
        index += 1
    if action == "edit":
        return True
    return action in {"add", "append"} and not has_message


def _trailing_edit(args: Sequence[str]) -> bool:
    """Whether the last of `--edit` / `-e` / `--no-edit` asks for an editor.

    The last flag wins. `merge --edit --no-edit` does not open one, and
    `merge --no-edit --edit` does.
    """
    editing = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"-e", "--edit"}:
            editing = True
        elif name == "--no-edit":
            editing = False
    return editing


def _config_uses_editor(words: Sequence[str]) -> bool:
    """`git config --edit` and `git config -e` open the editor."""
    if _git_subcommand(words) != "config":
        return False
    for word in _git_args(words):
        if word == "--":
            break
        if word.split("=", 1)[0] in {"-e", "--edit"}:
            return True
    return False


def _merge_uses_editor(words: Sequence[str]) -> bool:
    """`git merge --edit` opens the editor when a merge commit is created.

    `--ff-only` never creates one, so the editor stays closed. A fast-forward
    without `--ff-only` also stays closed, but that depends on ancestry this
    check does not compute. `--edit` is still reported unless `--ff-only` is set.
    `--no-edit` after `--edit` turns it back off.
    """
    if _git_subcommand(words) != "merge":
        return False
    args = _git_args(words)
    if _flag_present(args, frozenset({"--ff-only"})):
        return False
    return _trailing_edit(args)


def _cherry_pick_uses_editor(words: Sequence[str]) -> bool:
    """`git cherry-pick -e` / `--edit` opens the editor. A plain pick does not."""
    if _git_subcommand(words) != "cherry-pick":
        return False
    return _trailing_edit(_git_args(words))


def _revert_uses_editor(words: Sequence[str]) -> bool:
    """`git revert -e` / `--edit` opens the editor. `--no-edit` does not."""
    if _git_subcommand(words) != "revert":
        return False
    return _trailing_edit(_git_args(words))


_FILTER_BRANCH = frozenset({
    "--setup", "--env-filter", "--tree-filter", "--index-filter",
    "--parent-filter", "--msg-filter", "--commit-filter", "--tag-name-filter",
})


def _filter_branch_commands(words: Sequence[str]) -> List[str]:
    """Shell strings `git filter-branch` evals. A subdirectory filter is a path.

    Each of these was proved with a marker. The default message filter is
    `cat` and the default commit filter is `git commit-tree`, so only an
    explicit value is returned.
    """
    if _git_subcommand(words) != "filter-branch":
        return []
    found: List[str] = []
    index = 0
    args = _git_args(words)
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name in _FILTER_BRANCH:
            if eq:
                body = value
            elif index + 1 < len(args):
                body = args[index + 1]
                index += 1
            else:
                body = ""
            body = _plain(body).strip()
            if body:
                found.append(body)
        index += 1
    return found


def _rebase_execs(words: Sequence[str]) -> List[str]:
    """Shell commands from `git rebase --exec` / `-x`. Each one was proved to run."""
    if _git_subcommand(words) != "rebase":
        return []
    found: List[str] = []
    index = 0
    args = _git_args(words)
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name == "--exec":
            if eq:
                body = value
            elif index + 1 < len(args):
                body = args[index + 1]
                index += 1
            else:
                body = ""
            body = _plain(body).strip()
            if body:
                found.append(body)
        elif word == "-x" or (word.startswith("-x") and not word.startswith("--") and len(word) > 2):
            if word == "-x":
                body = args[index + 1] if index + 1 < len(args) else ""
                if word == "-x" and index + 1 < len(args):
                    index += 1
            else:
                body = word[2:]
            body = _plain(body).strip()
            if body:
                found.append(body)
        index += 1
    return found


def _bisect_run(words: Sequence[str]) -> str:
    """The command after `git bisect run`. Git execs those arguments."""
    if _git_subcommand(words) != "bisect":
        return ""
    args = [_plain(word) for word in _git_args(words)]
    if not args or args[0] != "run" or len(args) < 2:
        return ""
    return " ".join(args[1:]).strip()


def _difftool_extcmd(words: Sequence[str], config: Dict[str, str]) -> str:
    """The shell `git difftool` runs once the prompt is off.

    `--extcmd` / `-x` wins. Otherwise the command is `difftool.<tool>.cmd`,
    and `--tool` replaces `diff.tool`. Without `-y`, `--no-prompt`, or
    `difftool.prompt=false`, a non-tty does not launch the tool.
    """
    if _git_subcommand(words) != "difftool":
        return ""
    prompt = config.get("difftool.prompt", "").strip().lower() not in {"false", "no", "off", "0"}
    ext = ""
    tool = ""
    index = 0
    args = _git_args(words)
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name in {"-y", "--no-prompt"}:
            prompt = False
        elif name == "--prompt":
            prompt = True
        elif name in {"--tool", "-t"} or (
            word.startswith("-t") and not word.startswith("--") and word != "-t"
        ):
            if name == "--tool" and eq:
                tool = value
            elif word.startswith("-t") and word != "-t" and not word.startswith("--"):
                tool = word[2:]
            elif index + 1 < len(args):
                tool = args[index + 1]
                index += 1
            else:
                tool = ""
        elif name == "--extcmd" or name == "-x" or (
            word.startswith("-x") and not word.startswith("--") and word != "-x"
        ):
            if name == "--extcmd" and eq:
                ext = value
            elif word.startswith("-x") and word != "-x" and not word.startswith("--"):
                ext = word[2:]
            elif index + 1 < len(args):
                ext = args[index + 1]
                index += 1
            else:
                ext = ""
        index += 1
    if prompt:
        return ""
    explicit = _plain(ext).strip()
    if explicit:
        return explicit
    chosen = _plain(tool).strip() or config.get("diff.tool", "").strip()
    if not chosen:
        return ""
    return config.get(f"difftool.{chosen.lower()}.cmd", "").strip()


def _ext_diff_on(args: Sequence[str]) -> bool:
    """The last of `--ext-diff` / `--no-ext-diff`. Default is off for this helper."""
    enabled = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name == "--ext-diff":
            enabled = True
        elif name == "--no-ext-diff":
            enabled = False
    return enabled


def _patch_requested(args: Sequence[str]) -> bool:
    """True when a short or long patch flag is present. `--stat` alone is not one."""
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"-p", "--patch", "-u"}:
            return True
        if word.startswith("-") and not word.startswith("--") and "p" in word[1:]:
            return True
    return False


def _stash_shows_patch(args: Sequence[str]) -> bool:
    action = ""
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            if name in {"-m", "--message", "--pathspec-from-file"} and not eq:
                index += 2
                continue
            index += 1
            continue
        action = _plain(word)
        break
    if not action:
        action = "push"
    return action == "show" and _patch_requested(args)


def runs_configured_external_diff(words: Sequence[str]) -> bool:
    """True when git will run `diff.external`.

    `git diff` does. `log`, `whatchanged`, and `stash show` do only with
    `--ext-diff` and a patch. `show` and `format-patch` do with `--ext-diff`.
    Without that flag they keep the internal diff. `diff.<name>.command` is
    a separate path and was proved only for `git diff`.
    """
    sub = _git_subcommand(words)
    if sub == "diff":
        return True
    args = _git_args(words)
    if not _ext_diff_on(args):
        return False
    if sub in {"show", "format-patch"}:
        return True
    if sub in {"log", "whatchanged"}:
        return _patch_requested(args)
    if sub == "stash":
        return _stash_shows_patch(args)
    return False


def _archive_format(args: Sequence[str]) -> str:
    """The archive format whose compressor git will run, or empty when none runs.

    Plain `tar` and `--list` do not. `--remote` builds the archive elsewhere.
    `--format` wins over the `-o` suffix. `tar.gz` and `tgz` are different keys.
    """
    if _flag_present(args, frozenset({"--list", "-l"})):
        return ""
    fmt = ""
    output = ""
    remote = False
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name == "--remote":
            remote = True
        if name == "--format":
            fmt = value if eq else (args[index + 1] if index + 1 < len(args) else "")
        elif name in {"-o", "--output"}:
            output = value if eq else (args[index + 1] if index + 1 < len(args) else "")
        takes = name in {
            "--prefix", "--add-file", "--add-virtual-file", "--output", "-o",
            "--remote", "--exec", "--mtime", "--format",
        } and not eq
        index += 2 if takes and index + 1 < len(args) else 1
    if remote or _flag_present(args, frozenset({"--list", "-l"})):
        return ""
    if fmt:
        return fmt.strip().lower()
    lower = output.strip().lower()
    if lower.endswith(".tar.gz"):
        return "tar.gz"
    if lower.endswith(".tgz"):
        return "tgz"
    if lower.endswith(".zip"):
        return "zip"
    return ""


def _archive_command(words: Sequence[str], config: Dict[str, str]) -> str:
    """The shell `git archive` pipes a compressed archive through.

    An empty value keeps git's built-in compressor, which is not a configured command.
    """
    if _git_subcommand(words) != "archive":
        return ""
    fmt = _archive_format(_git_args(words))
    key = {
        "tar.gz": "tar.tar.gz.command",
        "tgz": "tar.tgz.command",
        "zip": "tar.zip.command",
    }.get(fmt, "")
    if not key:
        return ""
    return config.get(key, "").strip()


def _signature_display(args: Sequence[str], config: Dict[str, str]) -> bool:
    """Whether log/show will ask gpg to check a signature. The last flag wins."""
    show = _git_bool(config.get("log.showsignature", ""))
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name == "--show-signature":
            show = True
        elif name == "--no-show-signature":
            show = False
    return show


def _git_will_verify(words: Sequence[str], config: Dict[str, str]) -> bool:
    """True when this command calls the openpgp verification program.

    `verify-commit`, `verify-tag`, and `tag -v` ask for that. `log` and `show`
    do when `--show-signature` or `log.showSignature` is on. An unsigned object
    makes git exit before gpg, but this does not read the object.
    """
    sub = _git_subcommand(words)
    args = _git_args(words)
    if sub in {"verify-commit", "verify-tag"}:
        return True
    if sub == "tag" and _flag_present(args, frozenset({"-v", "--verify"})):
        return True
    if sub in {"log", "show"}:
        return _signature_display(args, config)
    return False


def _verify_program(words: Sequence[str], config: Dict[str, str]) -> str:
    """`gpg.program` for verification. Empty means the default gpg binary.

    `gpg.format=ssh` does not switch this: an openpgp signature still uses
    `gpg.program`, which was the program a forged signature actually started.
    """
    if not _git_will_verify(words, config):
        return ""
    return config.get("gpg.program", "").strip()


def _mergetool_cmd(words: Sequence[str], config: Dict[str, str]) -> str:
    """The shell `git mergetool` runs once the prompt is off.

    Unlike difftool, an unset `mergetool.prompt` does not ask, so the command
    runs. `--prompt` on a non-tty returns before the tool starts. `--tool`
    replaces `merge.tool`. A guessed tool (no name configured) is not this cmd.
    """
    if _git_subcommand(words) != "mergetool":
        return ""
    raw = config.get("mergetool.prompt", "").strip().lower()
    prompt = raw in {"true", "yes", "on", "1"}
    tool = ""
    gui = False
    args = _git_args(words)
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name in {"--tool-help"}:
            return ""
        if name in {"-y", "--no-prompt"}:
            prompt = False
        elif name == "--prompt":
            prompt = True
        elif name in {"-g", "--gui"}:
            gui = True
        elif name == "--no-gui":
            gui = False
        elif name in {"--tool", "-t"} or (
            word.startswith("-t") and not word.startswith("--") and word != "-t"
        ):
            if name == "--tool" and eq:
                tool = value
            elif word.startswith("-t") and word != "-t" and not word.startswith("--"):
                tool = word[2:]
            elif index + 1 < len(args):
                tool = args[index + 1]
                index += 1
            else:
                tool = ""
        index += 1
    if prompt or gui:
        return ""
    chosen = _plain(tool).strip() or config.get("merge.tool", "").strip()
    if not chosen:
        return ""
    return config.get(f"mergetool.{chosen.lower()}.cmd", "").strip()


def _askpass_program(
    words: Sequence[str],
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> str:
    """The program `git credential fill` asks. `approve` and `reject` do not ask.

    `GIT_ASKPASS` replaces `core.askPass`. An empty environment value leaves
    the config in place.
    """
    if _git_subcommand(words) != "credential":
        return ""
    action = ""
    for word in _git_args(words):
        if word == "--":
            break
        if word.startswith("-"):
            continue
        action = _plain(word)
        break
    if action != "fill":
        return ""
    chosen = _env_override("GIT_ASKPASS", assignments, parent_env)
    if chosen is not None and chosen.strip():
        return chosen.strip()
    return config.get("core.askpass", "").strip()


def _browser_command(words: Sequence[str], config: Dict[str, str]) -> str:
    """`browser.<tool>.cmd` when `git web--browse` is pointed at a custom tool.

    A built-in name such as `firefox` runs that browser, not the cmd. With no
    name, web--browse searches a built-in list and does not eval a cmd.
    """
    if _git_subcommand(words) != "web--browse":
        return ""
    browser = ""
    conf_key = ""
    args = _git_args(words)
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name in {"-b", "--browser", "-t", "--tool"}:
            if eq:
                browser = value
            elif index + 1 < len(args):
                browser = args[index + 1]
                index += 1
        elif name in {"-c", "--config"}:
            if eq:
                conf_key = value
            elif index + 1 < len(args):
                conf_key = args[index + 1]
                index += 1
        index += 1
    chosen = _plain(browser).strip()
    if not chosen and conf_key:
        chosen = config.get(conf_key.strip().lower(), "").strip()
    if not chosen:
        chosen = config.get("web.browser", "").strip()
    if not chosen or chosen.lower() in _KNOWN_BROWSERS:
        return ""
    return config.get(f"browser.{chosen.lower()}.cmd", "").strip()


# These viewers run `man.<tool>.path`. Any other name runs `man.<tool>.cmd`.
_MAN_PATH_VIEWERS = frozenset({"man", "woman", "konqueror"})


def _help_opens_man(words: Sequence[str], config: Dict[str, str]) -> bool:
    """True when `git help <topic>` will open the man viewer.

    No topic, `-a`, `-g`, and `-h` do not. `-w` and `-i` select web and info.
    The last of those flags wins over `help.format`. A missing topic still
    does not open a viewer.
    """
    if _git_subcommand(words) != "help":
        return False
    fmt = (config.get("help.format") or "man").strip().lower()
    if fmt not in {"man", "info", "web"}:
        fmt = "man"
    topic = False
    args = _git_args(words)
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            topic = topic or any(args[index + 1 :])
            break
        name, _eq, _value = word.partition("=")
        if name in {"-a", "--all", "-g", "--guides", "-h", "--help"}:
            return False
        if name in {"-m", "--man"}:
            fmt = "man"
        elif name in {"-i", "--info"}:
            fmt = "info"
        elif name in {"-w", "--web"}:
            fmt = "web"
        elif not word.startswith("-"):
            topic = True
        index += 1
    return topic and fmt == "man"


def _help_viewer_tool(config: Dict[str, str]) -> str:
    viewer = (config.get("man.viewer") or "man").strip()
    return viewer.split()[-1].lower() if viewer else "man"


def _help_man_command(words: Sequence[str], config: Dict[str, str]) -> str:
    """`man.<tool>.cmd` when a custom viewer is selected.

    `man`, `woman`, and `konqueror` do not run `.cmd`, including the default
    viewer when `man.viewer` is unset. A custom `.cmd` without `man.viewer`
    does not run either.
    """
    if not _help_opens_man(words, config):
        return ""
    tool = _help_viewer_tool(config)
    if tool in _MAN_PATH_VIEWERS:
        return ""
    return config.get(f"man.{tool}.cmd", "").strip()


def _help_man_path(words: Sequence[str], config: Dict[str, str]) -> str:
    """`man.<tool>.path` for `man`, `woman`, or `konqueror`.

    The default viewer is `man`, so `man.man.path` runs when `man.viewer` is
    unset. A custom viewer's `.path` does not run.
    """
    if not _help_opens_man(words, config):
        return ""
    tool = _help_viewer_tool(config)
    if tool not in _MAN_PATH_VIEWERS:
        return ""
    return config.get(f"man.{tool}.path", "").strip()


def _bugreport_editor(
    words: Sequence[str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> str:
    """The editor `git bugreport` starts. Not `core.editor` and not `VISUAL`.

    `GIT_EDITOR` wins, and an empty value does not fall through to `EDITOR`.
    `bugreport -h` exits before either one.
    """
    if _git_subcommand(words) != "bugreport":
        return ""
    if _flag_present(_git_args(words), frozenset({"-h", "--help"})):
        return ""
    git_editor = _env_override("GIT_EDITOR", assignments, parent_env)
    if git_editor is not None:
        return git_editor.strip()
    editor = _env_override("EDITOR", assignments, parent_env)
    if editor is not None and editor.strip():
        return editor.strip()
    return ""


def _worktree_add_checks_out(args: Sequence[str]) -> bool:
    """`git worktree add` checks out unless `--no-checkout` is the last word."""
    action = ""
    checkout = True
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if name in {"-b", "-B", "--reason"} and not eq:
            index += 2
            continue
        if word.startswith("-") and word != "-":
            if name == "--no-checkout":
                checkout = False
            elif name == "--checkout":
                checkout = True
            index += 1
            continue
        if not action:
            action = _plain(word)
        index += 1
    return action == "add" and checkout


def _git_positionals(args: Sequence[str], value_flags: frozenset) -> List[str]:
    found: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            found.extend(_plain(item) for item in args[index + 1 :])
            break
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            if name in value_flags and not eq:
                index += 2
                continue
            index += 1
            continue
        found.append(_plain(word))
        index += 1
    return found


_BRANCH_DELETE = frozenset({"-d", "-D", "--delete"})
_BRANCH_MOVE = frozenset({"-m", "-M", "--move", "--rename"})
_BRANCH_LIST = frozenset({
    "-l", "--list", "-a", "-r", "-v", "--verbose", "--all", "--remotes", "--show-current",
})
_BRANCH_UPSTREAM = frozenset({"--set-upstream-to", "-u", "--unset-upstream"})
_TAG_DELETE = frozenset({"-d", "--delete"})
_TAG_SKIP = frozenset({"-l", "--list", "-n", "-v", "--verify"})
_NOTES_VALUES = frozenset({
    "-m", "--message", "-F", "--file", "--ref", "-c", "--reuse-message",
    "-C", "--reedit-message", "--separator",
})
_STASH_VALUES = frozenset({"-m", "--message", "--pathspec-from-file"})


def _branch_updates_ref(args: Sequence[str]) -> bool:
    """True when this `git branch` writes a ref.

    Delete and rename do. `git branch name` creates one. Listing and
    `--set-upstream-to` do not. Options that were not proved stay out.
    """
    if _flag_present(args, _BRANCH_DELETE) or _flag_present(args, _BRANCH_MOVE):
        return True
    if _flag_present(args, _BRANCH_LIST) or _flag_present(args, _BRANCH_UPSTREAM):
        return False
    if any(word != "--" and word.startswith("-") and word != "-" for word in args):
        return False
    return bool(_git_positionals(args, frozenset()))


def _tag_updates_ref(args: Sequence[str]) -> bool:
    """True when this `git tag` writes a ref. `-l` and `-v` do not."""
    if _flag_present(args, _TAG_DELETE):
        return True
    if _flag_present(args, _TAG_SKIP):
        return False
    return bool(_git_positionals(args, frozenset({"-m", "--message", "-F", "--file", "-u", "--local-user"})))


def _notes_verb(args: Sequence[str]) -> str:
    found = _git_positionals(args, _NOTES_VALUES)
    return found[0] if found else ""


def _stash_verb(args: Sequence[str]) -> str:
    """The stash subcommand. A bare `git stash` is `push`."""
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            rest = args[index + 1 :]
            return _plain(rest[0]) if rest else "push"
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            if name in _STASH_VALUES and not eq:
                index += 2
                continue
            index += 1
            continue
        return _plain(word)
    return "push"


def _bisect_checks_out(args: Sequence[str]) -> bool:
    """`reset` checks out. Every `start` is treated as a checkout too.

    The first bare `git bisect start` only writes the bisect refs. Starting
    again while a bisect is already running checks out and refreshes the
    worktree, including `post-checkout` and `post-index-change`. The guard
    cannot see that state. `log` does not check out.
    """
    found = _git_positionals(args, frozenset({"-b", "--bad", "--good", "--term-old", "--term-new"}))
    if not found:
        return False
    return found[0] in {"reset", "start"}


def _hook_run_name(args: Sequence[str]) -> str:
    """The hook named by `git hook run`, after its own flags."""
    if not args or _plain(args[0]) != "run":
        return ""
    index = 1
    while index < len(args):
        word = args[index]
        if word == "--":
            return _plain(args[index + 1]) if index + 1 < len(args) else ""
        if word == "--ignore-missing":
            index += 1
            continue
        if word.startswith("--to-stdin="):
            index += 1
            continue
        if word == "--to-stdin":
            index += 2
            continue
        if word.startswith("-") and word != "-":
            index += 1
            continue
        return _plain(word)
    return ""


def _runs_reference_transaction(sub: str, args: Sequence[str]) -> bool:
    """True when this command was proved to run `reference-transaction`.

    `commit` does, including `--dry-run` on gits that skip the hook: the
    rule stays. `fetch -n` is `--no-tags`, not a dry run. `fetch` and
    `pull` commit a ref transaction even with `--dry-run` on Git 2.56, so
    the hook is checked; Git 2.43 skipped it. `push --dry-run` still does
    not. `checkout` and
    `switch` update HEAD. Git 2.43 skipped the hook for an existing
    branch; a newer git runs it, so both commands are checked.
    `stash apply` and `merge --quit` write or delete `AUTO_MERGE` on
    Git 2.56 and therefore run the hook; Git 2.43 did not. `cherry-pick
    -n` likewise runs the hook on Git 2.56 and not on 2.43. The hook is
    checked either way. `gc --auto` does not. `merge --abort` with no
    merge in progress exits before any ref update.
    """
    if sub in {"commit", "update-ref", "reset"}:
        return True
    if sub == "gc":
        return not _flag_present(args, frozenset({"--auto"}))
    if sub == "pack-refs":
        return not _flag_present(args, frozenset({"--dry-run"}))
    if sub == "push":
        return not _flag_present(args, frozenset({"-n", "--dry-run"}))
    if sub in {"fetch", "pull"}:
        # Git 2.56 commits a ref transaction even when --dry-run writes
        # nothing, and the hook runs. Git 2.43 did not.
        return True
    if sub == "merge":
        # `--quit` deletes AUTO_MERGE. Git 2.56 does that through a ref
        # transaction even when the ref is absent; Git 2.43 only unlinked a
        # file. `--abort` with no merge dies before any update.
        return not _flag_present(args, frozenset({"--abort"}))
    if sub == "rebase":
        return not _flag_present(args, frozenset({"--abort", "--quit", "--edit-todo"}))
    if sub == "branch":
        return _branch_updates_ref(args)
    if sub == "tag":
        return _tag_updates_ref(args)
    if sub in {"checkout", "switch"}:
        # Switching HEAD is a reference update. Git 2.43 did not run this
        # hook for an existing branch; a newer git does. The hook is checked
        # either way.
        return True
    if sub == "notes":
        # `remove`, `copy`, and `merge` write a notes ref. `prune` and `show` do not.
        return _notes_verb(args) in {"add", "append", "remove", "copy", "merge"}
    if sub == "stash":
        # `branch` checks a stash out. `store` and `clear` write the stash ref.
        # `list` and `show` do not.
        return _stash_verb(args) in {"push", "pop", "drop", "apply", "branch", "store", "clear"}
    if sub == "bisect":
        # `start` writes the bisect refs even when it does not check out.
        # A second bare `start` also refreshes the worktree. `reset` writes
        # the refs too. `log` does not.
        return _bisect_verb(args) in {"start", "reset"}
    if sub == "fast-import":
        return True
    if sub == "worktree":
        # `add` updates HEAD in the new worktree even with `--no-checkout`.
        # `list`, `move`, and `remove` were not proved to.
        return _worktree_action(args) == "add"
    if sub == "maintenance":
        return _maintenance_updates_refs(args)
    if sub == "cherry-pick":
        # `-n` / `--no-commit` does not move a branch, but Git 2.56 still
        # runs this hook. Git 2.43 did not. The hook is checked either way.
        # `--abort` and `--quit` were proved not to.
        return not _flag_present(args, frozenset({"--abort", "--quit"}))
    if sub == "revert":
        # `-n` still runs the hook. `--abort` does not.
        return not _flag_present(args, frozenset({"--abort", "--quit"}))
    if sub == "am":
        return not _flag_present(args, frozenset({"--abort", "--quit"}))
    if sub == "replace":
        return _replace_updates(args)
    return False


def source_hook_names(
    words: Sequence[str], config: Optional[Dict[str, str]] = None
) -> List[str]:
    """Hook files in this repository that this git command can execute.

    `post-index-change` runs when the index is written. `pull` runs
    `post-merge` even with `--rebase` or `pull.rebase`. `cherry-pick -n` and
    `revert -n` do not create the commit those hooks follow. `commit --amend`
    also runs `post-rewrite`. `reference-transaction` runs for the ref
    updates listed in `_runs_reference_transaction`, not for a read-only
    `status` or `log`. `bisect reset` runs `post-checkout`. A later bare
    `bisect start` does too, so every `start` is checked.
    `git hook run <name>` runs that one hook. `config` is consulted for
    `pull.rebase`; the command line wins over that key.
    `gc --auto` runs `pre-auto-gc` once there are enough loose objects.
    A full `gc` does not. The guard does not count objects.
    """
    sub = _git_subcommand(words)
    if not sub:
        return []
    args = _git_args(words)
    seen = config or {}
    names = list(_SOURCE_HOOKS.get(sub, ()))
    if sub == "commit" and _flag_present(args, frozenset({"--amend"})):
        names.append("post-rewrite")
    if _runs_reference_transaction(sub, args):
        names.append("reference-transaction")
    if _writes_index_hook(sub, args):
        names.append("post-index-change")
    if sub == "worktree" and _worktree_add_checks_out(args):
        names.append("post-checkout")
    if sub == "stash" and _stash_verb(args) == "branch":
        names.append("post-checkout")
    if sub == "pull":
        names.append("post-merge")
        if _prepares_commit_message(sub, args, seen):
            names.append("prepare-commit-msg")
        if _pull_rebases(args, seen) and not _flag_present(args, frozenset({"--dry-run"})):
            # A rebase pull replays commits and runs `post-commit`. A
            # fast-forward pull does not. `--dry-run` does not replay.
            names.append("post-commit")
        if _pull_merges(args, seen):
            names.extend(["pre-merge-commit", "commit-msg"])
    if sub == "bisect" and _bisect_checks_out(args):
        names.append("post-checkout")
    if sub == "gc" and _flag_present(args, frozenset({"--auto"})):
        names.append("pre-auto-gc")
    if sub == "hook":
        hook_name = _hook_run_name(args)
        if hook_name:
            names.append(hook_name)
    suppressed = _commit_is_suppressed(args) or _flag_present(args, frozenset({"--abort", "--quit"}))
    if sub == "cherry-pick" and not suppressed:
        names.append("post-commit")
    if sub == "cherry-pick" and _prepares_commit_message(sub, args, seen):
        names.append("prepare-commit-msg")
    if sub == "revert" and not suppressed:
        names.extend(["prepare-commit-msg", "post-commit"])
    if sub == "merge" and _prepares_commit_message(sub, args, seen):
        names.append("prepare-commit-msg")
    if sub == "rebase" and _rebase_replays(args):
        names.extend(["prepare-commit-msg", "post-commit"])
    found: List[str] = []
    for name in names:
        if name not in found:
            found.append(name)
    return found


def _stopped(args: Sequence[str]) -> bool:
    return _flag_present(args, frozenset({"--abort", "--quit"}))


def _rebase_replays(args: Sequence[str]) -> bool:
    """A rebase that replays commits. `--abort`, `--quit`, and `--edit-todo` do not."""
    return not _stopped(args) and not _flag_present(args, frozenset({"--edit-todo"}))


def _pull_rebases(args: Sequence[str], config: Dict[str, str]) -> bool:
    """True when this pull rebases. `--rebase` / `--no-rebase` beat `pull.rebase`."""
    choice: Optional[bool] = None
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name == "--rebase":
            choice = True
        elif name == "--no-rebase":
            choice = False
    if choice is not None:
        return choice
    raw = config.get("pull.rebase", "").strip().lower()
    return raw in {"merges", "interactive", "true", "yes", "on", "1"}


def _pull_merges(args: Sequence[str], config: Dict[str, str]) -> bool:
    """A pull that can create a merge commit, not a fast-forward, rebase, or dry run."""
    if _flag_present(args, frozenset({"--dry-run", "--ff-only"})):
        return False
    return not _pull_rebases(args, config)


def _prepares_commit_message(sub: str, args: Sequence[str], config: Dict[str, str]) -> bool:
    """True when this command opens `prepare-commit-msg`.

    A fast-forward and `--no-commit` do not. `cherry-pick -n` does not.
    `pull --rebase` does, and so does a merge pull. `--ff-only` and
    `--dry-run` do not.
    """
    if _stopped(args) or _flag_present(args, frozenset({"--edit-todo"})):
        return False
    if sub == "merge":
        return not _flag_present(args, frozenset({"--ff-only", "--no-commit"}))
    if sub == "cherry-pick":
        return not _commit_is_suppressed(args)
    if sub == "rebase":
        return True
    if sub == "pull":
        if _flag_present(args, frozenset({"--dry-run", "--ff-only"})):
            return False
        return True
    return False


def _writes_index_hook(sub: str, args: Sequence[str]) -> bool:
    """True when this command was proved to run `post-index-change`.

    `apply` does so only with `--index` or `--cached`. `stash list` does not.
    `pull` does, including `--dry-run`: a dry run still refreshed the index.
    `--abort` and `--quit` do not.
    """
    if sub in _INDEX_HOOK_COMMANDS:
        return True
    if sub == "merge":
        return not _stopped(args)
    if sub in {"cherry-pick", "revert", "am"}:
        return not _stopped(args)
    if sub == "rebase":
        return _rebase_replays(args)
    if sub == "stash":
        # `branch` rewrites the index. `store` and `clear` only move the
        # stash ref. `list` does not write the index either.
        return _stash_verb(args) in {"push", "pop", "apply", "branch"}
    if sub == "apply":
        return _flag_present(args, frozenset({"--index", "--cached"}))
    if sub == "pull":
        return True
    if sub == "sparse-checkout":
        return _sparse_checkout_verb(args) in _SPARSE_REFRESH
    if sub == "worktree":
        return _worktree_writes_index(args)
    if sub == "bisect":
        return _bisect_checks_out(args)
    if sub == "read-tree":
        return not _read_tree_dry_run(args)
    return False


def _replace_updates(args: Sequence[str]) -> bool:
    """True when `git replace` writes a ref. A bare list does not."""
    if _flag_present(args, frozenset({"-d", "--delete"})):
        return True
    if _flag_present(args, frozenset({"-l", "--list"})):
        return False
    # `-f` is `--force` and does not take a value. `--format` is the list format.
    positionals = _git_positionals(args, frozenset({"--format"}))
    return len(positionals) >= 1


def _runs_fsmonitor(
    words: Sequence[str], config: Optional[Dict[str, str]] = None
) -> bool:
    """True when this command was proved to run `core.fsmonitor`.

    `switch -c` at the current commit does not. A start-point does, and so
    does switching to an existing branch. Bare `switch --detach` does not;
    `switch --detach <start>` does. `pull --dry-run` does not.
    `apply` does only with `--index` or `--cached`. `sparse-checkout init`,
    `set`, `add`, `reapply`, and `disable` do. `list` does not. `log` and
    `show` do not. `gc --auto` does not. `read-tree -n` does not.
    `clean` does when it is allowed to delete or print (`-f`, `-n`, `-i`),
    or when `clean.requireForce` is false. A bare `git clean` and `clean -h`
    do not. `difftool` does, including a clean tree and `--cached`, but not
    `--tool-help` or two revisions. `mergetool` does unless it is help.
    """
    sub = _git_subcommand(words)
    if sub in _GIT_FS_COMMANDS:
        return True
    args = _git_args(words)
    if sub == "clean":
        return _clean_runs_fsmonitor(args, config or {})
    if sub == "difftool":
        return _difftool_runs_fsmonitor(args)
    if sub == "mergetool":
        return _mergetool_runs_fsmonitor(args)
    if sub == "switch":
        return _switch_runs_fsmonitor(args)
    if sub in {"cherry-pick", "revert", "am", "diff-tree"}:
        return True
    if sub == "pull":
        return not _flag_present(args, frozenset({"--dry-run"}))
    if sub == "apply":
        return _flag_present(args, frozenset({"--index", "--cached"}))
    if sub == "sparse-checkout":
        return _sparse_checkout_verb(args) in _SPARSE_REFRESH
    if sub == "gc":
        return not _flag_present(args, frozenset({"--auto"}))
    if sub == "worktree":
        return _worktree_runs_fsmonitor(args)
    if sub == "bisect":
        return _bisect_checks_out(args)
    if sub == "read-tree":
        return _read_tree_runs_fsmonitor(args)
    if sub == "maintenance":
        return _maintenance_runs_gc(args)
    return False


_CLEAN_ACT = frozenset("fni")
_DIFFTOOL_VALUES = frozenset({"--tool", "-t", "--extcmd", "-x"})
_REVISION_MARK = re.compile(r"~|\^|\.\.")


def _clean_runs_fsmonitor(args: Sequence[str], config: Dict[str, str]) -> bool:
    """True when `git clean` refreshes the worktree.

    `-f`, `-n`, and `-i` do, including inside a cluster such as `-fd`.
    `--dry-run`, `--force`, and `--interactive` do too. A bare `git clean`
    does only when `clean.requireForce` is false. `-h` and `--help` do not.
    """
    if _flag_present(args, frozenset({"-h", "--help"})):
        return False
    acted = False
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if name in {"-n", "--dry-run", "-f", "--force", "-i", "--interactive"}:
            acted = True
        elif word.startswith("-") and not word.startswith("--") and word != "-":
            cluster = word[1:]
            cursor = 0
            while cursor < len(cluster):
                flag = cluster[cursor]
                if flag in _CLEAN_ACT:
                    acted = True
                    cursor += 1
                    continue
                if flag == "e":
                    break
                cursor += 1
        if name == "-e" and not eq:
            index += 2
            continue
        index += 1
    if acted:
        return True
    required = config.get("clean.requireforce", "")
    return required.strip().lower() in {"false", "no", "off", "0"}


def _revision_token(word: str) -> bool:
    """A commit-ish written in the command, not a path.

    `HEAD` and `HEAD~1` are one revision and still refresh. `HEAD~1..HEAD`
    and `HEAD...HEAD~1` do not. `a.txt` and `dir/b.txt` are paths.
    """
    if word in {"HEAD", "@"} or word.startswith(("HEAD", "@{")):
        return True
    if re.fullmatch(r"[0-9a-fA-F]{4,64}", word):
        return True
    if word.startswith("refs/"):
        return True
    return _REVISION_MARK.search(word) is not None


def _difftool_runs_fsmonitor(args: Sequence[str]) -> bool:
    """`git difftool` refreshes unless it only compares two revisions or is help.

    `--cached` still refreshes. `--tool-help`, `-h`, and `--help` do not.
    One revision such as `HEAD~1` still refreshes. A `..` or `...` range does not.
    """
    if _flag_present(args, frozenset({"-h", "--help", "--tool-help"})):
        return False
    revisions = 0
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            if name in _DIFFTOOL_VALUES and not eq:
                index += 2
                continue
            index += 1
            continue
        if ".." in word:
            # `HEAD~1..HEAD` is one word and does not refresh.
            revisions += 2
        elif _revision_token(word):
            revisions += 1
        index += 1
    return revisions < 2


def _mergetool_runs_fsmonitor(args: Sequence[str]) -> bool:
    """`git mergetool` refreshes even when no merge is in progress.

    `-h`, `--help`, and `--tool-help` do not.
    """
    return not _flag_present(args, frozenset({"-h", "--help", "--tool-help"}))


_SWITCH_CREATE = frozenset({"-c", "--create", "-C", "--force-create"})


def _switch_runs_fsmonitor(args: Sequence[str]) -> bool:
    """`switch -c name` stays put and does not refresh. A start-point does.

    Bare `switch --detach` updates HEAD and does not run fsmonitor.
    `switch --detach <start>` does.
    """
    detached = _flag_present(args, frozenset({"--detach", "-d"}))
    creating = False
    extras = 0
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            extras += len(args) - index - 1
            break
        name, eq, _value = word.partition("=")
        if name in _SWITCH_CREATE:
            creating = True
            if eq or (word.startswith("-c") and word not in {"-c", "-C"} and not word.startswith("--")):
                index += 1
                continue
            index += 2
            continue
        if word.startswith("-") and word != "-":
            index += 1
            continue
        extras += 1
        index += 1
    if detached and extras < 1:
        return False
    if not creating:
        return True
    return extras >= 1


# These rewrite the index or refresh the worktree. `list` does not.
# `--cone` and `--sparse-index` are flags, not values, so they must not
# swallow the verb in `sparse-checkout --cone set`.
_SPARSE_REFRESH = frozenset({"init", "set", "add", "reapply", "disable"})
_READ_TREE_DRY = frozenset({"-n", "--dry-run"})
_WORKTREE_VALUE = frozenset({"-b", "-B", "--reason"})


def _sparse_checkout_verb(args: Sequence[str]) -> str:
    found = _git_positionals(args, frozenset())
    return found[0] if found else ""


def _worktree_action(args: Sequence[str]) -> str:
    """The worktree subcommand. Flags that take a value are not the action."""
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            rest = args[index + 1 :]
            return _plain(rest[0]) if rest else ""
        name, eq, _value = word.partition("=")
        if name in _WORKTREE_VALUE and not eq:
            index += 2
            continue
        if word.startswith("-") and word != "-":
            index += 1
            continue
        return _plain(word)
    return ""


def _worktree_runs_fsmonitor(args: Sequence[str]) -> bool:
    """`add` refreshes when it checks out. `move` and `remove` do too.

    `add --no-checkout` and `list` do not.
    """
    action = _worktree_action(args)
    if action == "add":
        return _worktree_add_checks_out(args)
    return action in {"move", "remove"}


def _worktree_writes_index(args: Sequence[str]) -> bool:
    """`add` writes the index when it checks out. `remove` does too.

    `move` refreshed the worktree and did not run `post-index-change`.
    """
    action = _worktree_action(args)
    if action == "add":
        return _worktree_add_checks_out(args)
    return action == "remove"


def _bisect_verb(args: Sequence[str]) -> str:
    found = _git_positionals(args, frozenset({"-b", "--bad", "--good", "--term-old", "--term-new"}))
    return found[0] if found else ""


def _read_tree_dry_run(args: Sequence[str]) -> bool:
    return _flag_present(args, _READ_TREE_DRY)


def _read_tree_runs_fsmonitor(args: Sequence[str]) -> bool:
    """`-m` and a checkout (`--reset -u`, `--prefix -u`) refresh.

    A bare `read-tree HEAD`, `--empty`, and `-n` do not. `-u` alone is
    rejected by git before it refreshes.
    """
    if _read_tree_dry_run(args):
        return False
    if _flag_present(args, frozenset({"-m", "--merge"})):
        return True
    return _flag_present(args, frozenset({"-u"})) and _flag_present(
        args, frozenset({"--reset", "--prefix"})
    )


def _maintenance_tasks(args: Sequence[str]) -> Optional[set]:
    """Tasks named by `maintenance run`. `{"*"}` is the default set.

    None when this is not `maintenance run`.
    """
    if not args or _plain(args[0]) != "run":
        return None
    tasks: List[str] = []
    index = 1
    while index < len(args):
        word = args[index]
        name, eq, value = word.partition("=")
        if name == "--task":
            chosen = value if eq else (args[index + 1] if index + 1 < len(args) else "")
            if not eq:
                index += 1
            if chosen.strip():
                tasks.append(_plain(chosen).strip().lower())
        index += 1
    if not tasks:
        return {"*"}
    return set(tasks)


def _maintenance_runs_gc(args: Sequence[str]) -> bool:
    """The default `maintenance run` and `--task=gc` refresh the worktree.

    `--task=pack-refs` updates refs and does not run fsmonitor. A named
    task other than `gc` does not either.
    """
    tasks = _maintenance_tasks(args)
    if tasks is None:
        return False
    return "*" in tasks or "gc" in tasks


def _maintenance_updates_refs(args: Sequence[str]) -> bool:
    """Default `maintenance run`, `--task=gc`, and `--task=pack-refs` write refs.

    `--task=loose-objects`, `incremental-repack`, `commit-graph`, and
    `prefetch` were proved not to.
    """
    tasks = _maintenance_tasks(args)
    if tasks is None:
        return False
    if "*" in tasks:
        return True
    return bool(tasks & {"gc", "pack-refs"})


def _set_head_queries(args: Sequence[str]) -> bool:
    """`set-head -a` / `--auto` asks the remote. `-d` and a named branch do not."""
    if _flag_present(args, frozenset({"-d", "--delete"})):
        return False
    return _flag_present(args, frozenset({"-a", "--auto"}))


def _submodule_update_commands(words: Sequence[str], config: Dict[str, str]) -> List[str]:
    """Shell commands `submodule.<name>.update` runs for `git submodule update`.

    The value has to start with `!`. `--checkout`, `--rebase`, and `--merge`
    replace that command. `--remote` still runs it after the fetch. A
    submodule that is already at the recorded commit does not run it; the
    guard does not compare the two commits.
    """
    if _git_subcommand(words) != "submodule":
        return []
    args = _git_args(words)
    if _git_positionals(args, frozenset({"--reference", "--depth", "--jobs", "-j"}))[:1] != ["update"]:
        return []
    if _flag_present(args, frozenset({"--checkout", "--rebase", "--merge"})):
        return []
    found: List[str] = []
    for key, value in config.items():
        if not (key.startswith("submodule.") and key.endswith(".update")):
            continue
        text = value.strip()
        if not text.startswith("!"):
            continue
        body = text[1:].strip()
        if body:
            found.append(body)
    return found


def _gpg_sign_requested(args: Sequence[str]) -> Optional[bool]:
    """The last explicit sign flag, or None when the command did not say.

    `commit --no-gpg-sign -S` signs. `commit -S --no-gpg-sign` does not.
    """
    choice: Optional[bool] = None
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"-S", "--gpg-sign"} or (
            word.startswith("-S") and not word.startswith("--") and word != "-S"
        ):
            choice = True
        elif name == "--no-gpg-sign":
            choice = False
    return choice


def _commit_is_suppressed(args: Sequence[str]) -> bool:
    """True when `-n` / `--no-commit` is the last word on creating a commit.

    `cherry-pick -n -S` does not sign. `cherry-pick -n --commit` does, when
    signing was otherwise requested. `--commit` turns `-n` back off.
    """
    suppressed = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"-n", "--no-commit"}:
            suppressed = True
        elif name == "--commit":
            suppressed = False
    return suppressed


def _signs_from_commit_config(args: Sequence[str], config: Dict[str, str]) -> bool:
    choice = _gpg_sign_requested(args)
    if choice is not None:
        return choice
    return _git_bool(config.get("commit.gpgsign", ""))


_REBASE_NO_SIGN = frozenset({
    "--abort", "--quit", "--edit-todo", "--show-current-patch",
})


def _git_will_sign(words: Sequence[str], config: Dict[str, str]) -> bool:
    """True when this command invokes the configured signing program.

    `commit -S`, `commit.gpgsign`, and `tag -s` were proved. The same program
    runs for `cherry-pick`, `revert`, a merge that can create a commit,
    `rebase` while it is replaying, and `am`. `--no-commit` does not sign.
    `--ff-only` does not either. A fast-forward without `--ff-only` also
    stays unsigned, but that depends on ancestry this check does not compute,
    so a sign request is still reported unless `--ff-only` is set.
    `rebase --abort`, `--quit`, and `--edit-todo` do not sign.
    """
    sub = _git_subcommand(words)
    args = _git_args(words)
    if sub == "commit":
        return _signs_from_commit_config(args, config)
    if sub == "tag":
        return _flag_present(args, frozenset({"-s", "--sign", "-u", "--local-user"}))
    if sub in {"cherry-pick", "revert"}:
        if _flag_present(args, frozenset({"--abort", "--quit"})) or _commit_is_suppressed(args):
            return False
        return _signs_from_commit_config(args, config)
    if sub == "merge":
        if _flag_present(args, frozenset({"--abort", "--quit", "--ff-only"})):
            return False
        return _signs_from_commit_config(args, config)
    if sub == "rebase":
        if _flag_present(args, _REBASE_NO_SIGN):
            return False
        return _signs_from_commit_config(args, config)
    if sub == "am":
        if _flag_present(args, frozenset({"--abort", "--quit"})):
            return False
        return _signs_from_commit_config(args, config)
    return False


def _signing_program(words: Sequence[str], config: Dict[str, str]) -> str:
    """The program named for this signature format. An empty value is the default tool.

    `gpg.format=x509` runs `gpg.x509.program`, not `gpg.program`.
    `gpg.format=ssh` runs `gpg.ssh.program`. Anything else runs `gpg.program`.
    """
    if not _git_will_sign(words, config):
        return ""
    fmt = config.get("gpg.format", "").strip().lower()
    if fmt == "ssh":
        return config.get("gpg.ssh.program", "").strip()
    if fmt == "x509":
        return config.get("gpg.x509.program", "").strip()
    return config.get("gpg.program", "").strip()


def _interpret_trailers_ignores_config(args: Sequence[str]) -> bool:
    """`--parse` and `--only-input` skip trailer commands. The last flag wins."""
    skip = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"--parse", "--only-input"}:
            skip = True
        elif name == "--no-only-input":
            skip = False
    return skip


def _trailer_token(raw: str) -> str:
    text = _plain(raw).strip()
    for sep in (":", "="):
        at = text.find(sep)
        if at >= 0:
            text = text[:at]
            break
    return text.strip()


def _trailer_tokens(args: Sequence[str]) -> List[str]:
    found: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name != "--trailer":
            index += 1
            continue
        if eq:
            raw = value
        elif index + 1 < len(args):
            raw = args[index + 1]
            index += 1
        else:
            raw = ""
        token = _trailer_token(raw)
        if token:
            found.append(token)
        index += 1
    return found


def _trailer_commands(words: Sequence[str], config: Dict[str, str]) -> List[str]:
    """Shell strings `commit --trailer` and `interpret-trailers --trailer` run.

    `.cmd` replaces `.command`. An empty `.cmd` runs nothing. A token that is
    not named on the command line does not run, and `--only-input` / `--parse`
    do not either.
    """
    sub = _git_subcommand(words)
    if sub not in {"commit", "interpret-trailers"}:
        return []
    args = _git_args(words)
    if sub == "interpret-trailers" and _interpret_trailers_ignores_config(args):
        return []
    found: List[str] = []
    for token in _trailer_tokens(args):
        cmd_key = f"trailer.{token.lower()}.cmd"
        if cmd_key in config:
            body = config[cmd_key].strip()
        else:
            body = config.get(f"trailer.{token.lower()}.command", "").strip()
        if body:
            found.append(body)
    return found


def _resolved_ssh_command(
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> str:
    """The local ssh program. `GIT_SSH_COMMAND` wins, even when it is empty.

    An empty `GIT_SSH_COMMAND` does not fall through to `core.sshCommand` or
    `GIT_SSH`. `GIT_SSH` is a single program, used only when the command
    variable is unset. `core.sshCommand` is the shell string in between.
    """
    override = _env_override("GIT_SSH_COMMAND", assignments, parent_env)
    if override is not None:
        return override.strip()
    configured = config.get("core.sshcommand", "").strip()
    if configured:
        return configured
    program = _env_override("GIT_SSH", assignments, parent_env)
    if program is not None:
        return program.strip()
    return ""


def _remote_uses_ssh(words: Sequence[str], config: Dict[str, str]) -> bool:
    """True when `git remote update` / `show` / `prune` will exec ssh.

    A path or `file://` remote does not. `show -n` does not query. `prune -n`
    still contacts the remote. A bare `git remote` and `git remote show`
    with no name do not. `set-head -a` / `--auto` does. A named branch and
    `set-head -d` do not.
    """
    if _git_subcommand(words) != "remote":
        return False
    args = _git_args(words)
    action = ""
    names: List[str] = []
    seen = False
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            rest = list(args[index + 1 :])
            if not seen and rest:
                action = rest[0]
                names.extend(rest[1:])
            else:
                names.extend(rest)
            break
        if word.startswith("-") and word != "-":
            index += 1
            continue
        if not seen:
            action = _plain(word)
            seen = True
        else:
            names.append(_plain(word))
        index += 1
    if action == "show" and _flag_present(args, frozenset({"-n"})):
        return False
    if action == "set-head" and names and _set_head_queries(args):
        # `--auto` / `-a` asks that one remote. A named branch and `-d` do not.
        chosen = [names[0]]
    elif action == "update":
        chosen = names or [
            key.split(".")[1]
            for key, value in config.items()
            if key.startswith("remote.") and key.endswith(".url") and value.strip()
        ]
    elif action in {"show", "prune"} and names:
        chosen = names
    else:
        return False
    for name in chosen:
        url = config.get(f"remote.{name.lower()}.url", "").strip()
        if url and _ssh_transport(url):
            return True
    return False


def _maintenance_prefetches(words: Sequence[str], config: Dict[str, str]) -> bool:
    """`git maintenance run --task=prefetch` fetches an ssh remote.

    A bare `git maintenance run` does not prefetch unless that task is named.
    A path or `file://` remote does not exec ssh.
    """
    if _git_subcommand(words) != "maintenance":
        return False
    args = _git_args(words)
    if not args or args[0] != "run":
        return False
    prefetch = False
    index = 1
    while index < len(args):
        word = args[index]
        name, eq, value = word.partition("=")
        if name == "--task":
            task = value if eq else (args[index + 1] if index + 1 < len(args) else "")
            if not eq:
                index += 1
            if task == "prefetch":
                prefetch = True
        index += 1
    if not prefetch:
        return False
    return any(
        _ssh_transport(value)
        for key, value in config.items()
        if key.startswith("remote.") and key.endswith(".url") and value.strip()
    )


def _archive_uses_ssh(words: Sequence[str]) -> bool:
    """`git archive --remote` talks ssh only for an ssh URL.

    A path, `file://`, and a missing `--remote` were proved not to run
    `GIT_SSH_COMMAND`. `ssh://` and `git@host:path` do.
    """
    if _git_subcommand(words) != "archive":
        return False
    remote = ""
    args = _git_args(words)
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name == "--remote":
            remote = value if eq else (args[index + 1] if index + 1 < len(args) else "")
            break
        index += 1
    return _ssh_transport(remote)


def _ssh_transport(url: str) -> bool:
    text = url.strip()
    if not text:
        return False
    lower = text.lower()
    if lower.startswith("ssh://") or lower.startswith("git+ssh://"):
        return True
    if "://" in text:
        return False
    return _scp_style(text)


def _scp_style(token: str) -> bool:
    """`git@host:path` and `github.com:user/repo`. A refspec has no dot or `@`."""
    if not token or "://" in token or ":" not in token:
        return False
    left = token.split(":", 1)[0]
    return "@" in left or "." in left


def _local_transport(url: str) -> bool:
    """A path or `file://` URL. Git execs upload-pack / receive-pack locally."""
    text = url.strip()
    if not text:
        return False
    if text.lower().startswith("file://"):
        return True
    if "://" in text or _scp_style(text):
        return False
    return True


def _git_proxy_program(
    words: Sequence[str],
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
    default_remote: str,
) -> str:
    """The program `git://` starts on this machine.

    `GIT_PROXY_COMMAND` replaces `core.gitProxy`, and an empty value disables
    it. `command for domain` runs only when the host ends with that domain.
    A value with a space is not executed: git uses it as one program name.
    https, ssh, and a local path do not start it.
    """
    if _git_subcommand(words) not in _GIT_PROXY_COMMANDS:
        return ""
    host = _git_protocol_host(words, config, default_remote)
    if not host:
        return ""
    raw = _env_override("GIT_PROXY_COMMAND", assignments, parent_env)
    if raw is None:
        raw = config.get("core.gitproxy", "")
    return _proxy_program(raw.strip(), host)


def _git_protocol_host(words: Sequence[str], config: Dict[str, str], default_remote: str) -> str:
    args = _git_args(words)
    for word in args:
        if word == "--":
            break
        host = _host_of_git_url(word)
        if host:
            return host
    name, explicit, _override = _repository_and_override(args, _git_subcommand(words))
    if explicit:
        return _host_of_git_url(explicit)
    remote = name or default_remote or "origin"
    return _host_of_git_url(config.get(f"remote.{remote.lower()}.url", ""))


def _host_of_git_url(url: str) -> str:
    text = url.strip()
    if not text.lower().startswith("git://"):
        return ""
    rest = text[6:].split("/", 1)[0]
    if "@" in rest:
        rest = rest.split("@", 1)[1]
    if rest.startswith("[") and "]" in rest:
        return rest[1 : rest.index("]")]
    host, sep, port = rest.rpartition(":")
    if sep and port.isdigit():
        return host
    return rest


def _proxy_program(raw: str, host: str) -> str:
    if not raw or not host:
        return ""
    program, marker, domain = raw.partition(" for ")
    program = program.strip()
    if not program or any(char.isspace() for char in program):
        return ""
    if marker and not host.endswith(domain.strip()):
        return ""
    return program


def _ssh_default_key_command(words: Sequence[str], config: Dict[str, str]) -> str:
    """`gpg.ssh.defaultKeyCommand` when an ssh signature has no signing key.

    An empty `user.signingkey` still counts as set and was proved not to run
    the command. OpenPGP and a commit that does not sign do not run it.
    """
    if not _git_will_sign(words, config):
        return ""
    if config.get("gpg.format", "").strip().lower() != "ssh":
        return ""
    if "user.signingkey" in config:
        return ""
    return config.get("gpg.ssh.defaultkeycommand", "").strip()


def _interactive_diff_filter(words: Sequence[str], config: Dict[str, str]) -> str:
    """The shell `git add -p` and `git commit -p` run when color is forced on.

    `color.ui=always` was proved to run it on a non-tty. `true`, `auto`, and
    `never` did not, and `color.interactive` did not change that. `add -i`,
    `reset -p`, `checkout -p`, and `restore -p` did not run it. `add file`
    does not either.
    """
    if config.get("color.ui", "").strip().lower() != "always":
        return ""
    if not _patch_edit(words):
        return ""
    return config.get("interactive.difffilter", "").strip()


def _patch_edit(words: Sequence[str]) -> bool:
    sub = _git_subcommand(words)
    if sub not in {"add", "commit"}:
        return False
    # `commit -m` takes the rest of a short cluster. `add` has no such letter.
    value_shorts = "mFcC" if sub == "commit" else ""
    for word in _git_args(words):
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"-p", "--patch"}:
            return True
        if word.startswith("-") and not word.startswith("--") and word != "-":
            for char in word[1:]:
                if char == "p":
                    return True
                if char in value_shorts:
                    break
    return False


def _grep_pager(words: Sequence[str]) -> str:
    """The shell `git grep -O` runs when a match is shown.

    The pager is the text attached to `-O` or after `=`. A separate argument
    was proved not to run. `--no-open-files-in-pager` clears an earlier one.
    An empty pager is the default viewer, which is not a configured command.
    """
    if _git_subcommand(words) != "grep":
        return ""
    chosen = ""
    for word in _git_args(words):
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name == "--open-files-in-pager":
            chosen = value if eq else ""
            continue
        if name == "--no-open-files-in-pager":
            chosen = ""
            continue
        if word.startswith("--") or not word.startswith("-") or word == "-":
            continue
        body = word[1:]
        index = 0
        while index < len(body):
            char = body[index]
            if char == "O":
                chosen = body[index + 1 :]
                break
            # These short options consume the rest of the cluster.
            if char in {"e", "f", "A", "B", "C"}:
                break
            index += 1
    text = _plain(chosen).strip() if chosen else ""
    return text


def _remote_helper_command(words: Sequence[str], config: Dict[str, str], default_remote: str) -> str:
    """The shell a local fetch or push runs instead of upload-pack / receive-pack.

    `remote.<name>.uploadpack` runs for `fetch`, `pull`, and `ls-remote` when
    that remote is a path or `file://`. `receivepack` runs for `push`, including
    `--dry-run`. An ssh URL does not run either program on this machine.
    `git fetch ../other` does not use `origin`'s program. `--upload-pack` and
    `--receive-pack` replace the configured value.
    """
    sub = _git_subcommand(words)
    if sub not in _LOCAL_HELPER_COMMANDS:
        return ""
    name, explicit, override = _repository_and_override(_git_args(words), sub)
    if explicit and override is None:
        return ""
    remote = name or default_remote or "origin"
    url = explicit or config.get(f"remote.{remote.lower()}.url", "").strip()
    if not _local_transport(url):
        return ""
    if override is not None:
        return override.strip()
    kind = "receivepack" if sub == "push" else "uploadpack"
    return config.get(f"remote.{remote.lower()}.{kind}", "").strip()


_FETCH_VALUES = frozenset({
    "--depth", "--deepen", "--shallow-since", "--shallow-exclude", "--jobs", "-j",
    "--filter", "--negotiation-tip", "--refmap", "--server-option", "-o",
    "--upload-pack", "--submodule-prefix",
})
_PULL_VALUES = _FETCH_VALUES | frozenset({
    "--strategy", "-s", "--strategy-option", "-X", "--gpg-sign", "-S",
})
_LS_REMOTE_VALUES = frozenset({
    "--upload-pack", "--sort", "--server-option", "-o",
})
_PUSH_VALUES = frozenset({
    "--repo", "--receive-pack", "--exec", "--push-option", "-o",
    "--recurse-submodules",
})
_PACK_FLAGS = frozenset({"--upload-pack", "--receive-pack", "--exec"})


def _repository_and_override(args: Sequence[str], sub: str) -> Tuple[str, str, Optional[str]]:
    """Remote name, an explicit URL, and a pack-program override.

    None for the override means the flag was absent, so config still applies.
    An explicit URL is a path, `file://`, or an ssh/http URL, not a remote name.
    """
    values = {
        "fetch": _FETCH_VALUES,
        "pull": _PULL_VALUES,
        "ls-remote": _LS_REMOTE_VALUES,
        "push": _PUSH_VALUES,
    }.get(sub, frozenset())
    override: Optional[str] = None
    forced = ""
    positional: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            positional.extend(args[index + 1 :])
            break
        name, eq, value = word.partition("=")
        if name in _PACK_FLAGS or name == "--repo":
            if eq:
                taken = value
                index += 1
            elif index + 1 < len(args):
                taken = args[index + 1]
                index += 2
            else:
                taken = ""
                index += 1
            if name == "--repo":
                forced = taken
            else:
                # `--upload-pack='chmod 777 /'` keeps the quotes in one word.
                override = _plain(taken)
            continue
        if word.startswith("-") and word != "-":
            index += 2 if name in values and not eq and index + 1 < len(args) else 1
            continue
        positional.append(word)
        index += 1
    token = forced or (positional[0] if positional else "")
    if not token:
        return "", "", override
    if _explicit_repository(token):
        return "", token, override
    return token, "", override


_EXT_COMMANDS = frozenset({"fetch", "pull", "push", "ls-remote", "clone"})
_CLONE_VALUES = frozenset({
    "--template", "--reference", "--reference-if-able", "--origin", "-o",
    "--branch", "-b", "--upload-pack", "-u", "--depth", "--shallow-since",
    "--shallow-exclude", "--separate-git-dir", "--config", "-c",
    "--jobs", "-j", "--filter", "--server-option",
})


def _ext_command(
    words: Sequence[str],
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
    default_remote: str,
) -> str:
    """The shell `ext::` runs on this machine, after insteadOf rewriting.

    Without `protocol.ext.allow` / `protocol.allow` of `always` or `user`,
    or `GIT_ALLOW_PROTOCOL` listing `ext`, git refuses the transport and the
    command does not run. An empty `GIT_ALLOW_PROTOCOL` allows nothing, even
    when config says `always`. `pushInsteadOf` is used only for `push`, and
    only when its prefix matches; otherwise `insteadOf` still applies. The
    longest matching prefix wins.
    """
    sub = _git_subcommand(words)
    if sub not in _EXT_COMMANDS or not _ext_allowed(config, assignments, parent_env):
        return ""
    url = _transport_url(words, config, default_remote, sub)
    if not url:
        return ""
    rewritten = _rewrite_instead_of(url, config, push=(sub == "push"))
    if len(rewritten) < 5 or rewritten[:5].lower() != "ext::":
        return ""
    return rewritten[5:].strip()


def _ext_allowed(
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> bool:
    raw = _env_override("GIT_ALLOW_PROTOCOL", assignments, parent_env)
    if raw is not None:
        allowed = {part.strip().lower() for part in raw.split(":") if part.strip()}
        return "ext" in allowed
    specific = config.get("protocol.ext.allow", "").strip().lower()
    if specific in {"always", "user"}:
        return True
    if specific:
        return False
    return config.get("protocol.allow", "").strip().lower() in {"always", "user"}


def _transport_url(
    words: Sequence[str],
    config: Dict[str, str],
    default_remote: str,
    sub: str,
) -> str:
    args = _git_args(words)
    if sub == "clone":
        positionals = _option_positionals(args, _CLONE_VALUES)
        return positionals[0] if positionals else ""
    values = {
        "fetch": _FETCH_VALUES,
        "pull": _PULL_VALUES,
        "ls-remote": _LS_REMOTE_VALUES,
        "push": _PUSH_VALUES,
    }.get(sub, frozenset())
    positionals = _option_positionals(args, values)
    if positionals and positionals[0].lower().startswith("ext::"):
        return positionals[0]
    name, explicit, _override = _repository_and_override(args, sub)
    if explicit:
        return explicit
    remote = name or default_remote or "origin"
    return config.get(f"remote.{remote.lower()}.url", "").strip()


def _option_positionals(args: Sequence[str], value_flags: frozenset) -> List[str]:
    found: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            found.extend(args[index + 1 :])
            break
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            index += 2 if name in value_flags and not eq and index + 1 < len(args) else 1
            continue
        found.append(word)
        index += 1
    return found


def _rewrite_instead_of(url: str, config: Dict[str, str], *, push: bool) -> str:
    text = url.strip()
    if not text:
        return ""

    def pairs(kind: str) -> List[Tuple[str, str]]:
        suffix = "." + kind
        found: List[Tuple[str, str]] = []
        for key, value in config.items():
            if not key.startswith("url.") or not key.endswith(suffix):
                continue
            base = key[len("url.") : -len(suffix)]
            prefix = value.strip()
            if base and prefix:
                found.append((prefix, base))
        return found

    matched = []
    if push:
        matched = [
            item for item in pairs("pushinsteadof") if text.lower().startswith(item[0].lower())
        ]
    if not matched:
        matched = [
            item for item in pairs("insteadof") if text.lower().startswith(item[0].lower())
        ]
    if not matched:
        return text
    prefix, base = max(matched, key=lambda item: len(item[0]))
    return base + text[len(prefix) :]


def _explicit_repository(token: str) -> bool:
    text = token.strip()
    if not text:
        return False
    if "://" in text or _scp_style(text):
        return True
    return text.startswith(("/", ".", "~")) or "/" in text or text in {".", ".."}


def _triggered_git_commands(
    config: Dict[str, str],
    words: Sequence[str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
    default_remote: str = "",
) -> List[str]:
    sub = _git_subcommand(words)
    if not sub:
        return []
    found: List[str] = []
    monitor = config.get("core.fsmonitor", "")
    if monitor and _runs_fsmonitor(words, config):
        found.append(monitor)
    ssh = _resolved_ssh_command(config, assignments, parent_env)
    if ssh and (
        sub in _GIT_SSH_COMMANDS
        or _archive_uses_ssh(words)
        or _remote_uses_ssh(words, config)
        or _maintenance_prefetches(words, config)
    ):
        found.append(ssh)
    proxy = _git_proxy_program(words, config, assignments, parent_env, default_remote)
    if proxy:
        found.append(proxy)
    helper = _remote_helper_command(words, config, default_remote)
    if helper:
        found.append(helper)
    pager = _grep_pager(words)
    if pager:
        found.append(pager)
    diff_filter = _interactive_diff_filter(words, config)
    if diff_filter:
        found.append(diff_filter)
    if sub == "commit" and _commit_uses_editor(words):
        editor = _resolved_editor(config, assignments, parent_env)
        if editor:
            found.append(editor)
    if _add_uses_editor(words):
        editor = _add_editor(config, assignments, parent_env)
        if editor:
            found.append(editor)
    if _tag_uses_editor(words) or _notes_uses_editor(words):
        editor = _resolved_editor(config, assignments, parent_env)
        if editor:
            found.append(editor)
    if _rebase_is_interactive(words):
        editor = _resolved_sequence_editor(config, assignments, parent_env)
        if editor:
            found.append(editor)
    if runs_configured_external_diff(words):
        external = _git_external_diff(config, assignments, parent_env)
        if external:
            found.append(external)
    edits = (
        _config_uses_editor(words)
        or _merge_uses_editor(words)
        or _cherry_pick_uses_editor(words)
        or _revert_uses_editor(words)
    )
    if edits:
        editor = _resolved_editor(config, assignments, parent_env)
        if editor:
            found.append(editor)
    found.extend(_filter_branch_commands(words))
    found.extend(_rebase_execs(words))
    bisect = _bisect_run(words)
    if bisect:
        found.append(bisect)
    difftool = _difftool_extcmd(words, config)
    if difftool:
        found.append(difftool)
    signing = _signing_program(words, config)
    if signing:
        found.append(signing)
    default_key = _ssh_default_key_command(words, config)
    if default_key:
        found.append(default_key)
    found.extend(_trailer_commands(words, config))
    verify = _verify_program(words, config)
    if verify:
        found.append(verify)
    archive = _archive_command(words, config)
    if archive:
        found.append(archive)
    mergetool = _mergetool_cmd(words, config)
    if mergetool:
        found.append(mergetool)
    askpass = _askpass_program(words, config, assignments, parent_env)
    if askpass:
        found.append(askpass)
    browser = _browser_command(words, config)
    if browser:
        found.append(browser)
    if sub not in _GIT_BUILTINS:
        alias = config.get(f"alias.{sub}", "")
        if alias.lstrip().startswith("!"):
            body = alias.lstrip()[1:].strip()
            if body:
                found.append(body)
    ext = _ext_command(words, config, assignments, parent_env, default_remote)
    if ext:
        found.append(ext)
    found.extend(_submodule_update_commands(words, config))
    help_cmd = _help_man_command(words, config)
    if help_cmd:
        found.append(help_cmd)
    editor = _bugreport_editor(words, assignments, parent_env)
    if editor:
        found.append(editor)
    return found


def _git_external_diff(
    config: Dict[str, str],
    assignments: Sequence[str],
    parent_env: Dict[str, str],
) -> str:
    """The diff program git will exec. `GIT_EXTERNAL_DIFF` replaces the config.

    An empty environment value disables the config entry. `git status` does
    not call this program; only `git diff` was proved to.
    """
    chosen: Optional[str] = None
    for name, value in _assignment_pairs(assignments):
        if name == "GIT_EXTERNAL_DIFF":
            chosen = value
    if chosen is None and "GIT_EXTERNAL_DIFF" in parent_env:
        chosen = parent_env["GIT_EXTERNAL_DIFF"]
    if chosen is None:
        chosen = config.get("diff.external", "")
    return chosen.strip()


def _credential_shells(words: Sequence[str], file_helpers: List[str]) -> List[str]:
    """Shell helpers `git credential` runs. A name without `!` is not a shell.

    Git tries every helper. An empty value clears the ones collected so far,
    which is how `-c credential.helper=` drops the on-disk list.
    """
    if _git_subcommand(words) != "credential":
        return []
    helpers = list(file_helpers)
    for value in _repeated_config(words, "credential.helper"):
        if value == "":
            helpers = []
        else:
            helpers.append(value)
    found: List[str] = []
    for helper in helpers:
        text = helper.lstrip()
        if text.startswith("!"):
            body = text[1:].strip()
            if body:
                found.append(body)
    return found


def _repeated_config(words: Sequence[str], key: str) -> List[str]:
    """Every `-c key=value` in order. A repeated key is not collapsed."""
    found: List[str] = []
    index = 1
    wanted = key.strip().lower()
    while index < len(words):
        word = words[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name in {"--version", "--help", "-h"}:
            break
        if word.startswith("-"):
            index += 1
            if name in {"-c", "--config-env"} and not eq and index < len(words):
                if name == "-c":
                    pair = _config_pair(words[index])
                    if pair is not None and pair[0] == wanted:
                        found.append(pair[1])
                index += 1
                continue
            if name == "-c" and eq:
                pair = _config_pair(word)
                if pair is not None and pair[0] == wanted:
                    found.append(pair[1])
            elif name in _GIT_GLOBAL_VALUES and not eq and index < len(words):
                index += 1
            continue
        break
    return found


_ADD_VALUE = frozenset({"--chmod", "--pathspec-from-file"})


def _add_uses_editor(words: Sequence[str]) -> bool:
    """`git add -e` / `--edit` opens the editor. The last of `--no-edit` wins.

    The editor runs even when the patch is empty; git aborts afterwards.
    No short option of `git add` takes a value, so `e` in a cluster is `--edit`.
    """
    if _git_subcommand(words) != "add":
        return False
    enabled = False
    args = _git_args(words)
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if name == "--edit":
            enabled = True
        elif name == "--no-edit":
            enabled = False
        elif word.startswith("-") and not word.startswith("--") and word != "-":
            if "e" in word[1:]:
                enabled = True
        elif name in _ADD_VALUE and not eq:
            index += 2
            continue
        index += 1
    return enabled


def _commit_uses_editor(words: Sequence[str]) -> bool:
    if _git_subcommand(words) != "commit":
        return False
    has_message = False
    forces_edit = False
    index = 0
    args = _git_args(words)
    message_flags = {"-m", "--message", "-F", "--file", "-C", "--reuse-message"}
    while index < len(args):
        word = args[index]
        name, eq, _value = word.partition("=")
        if word == "--":
            break
        if name in {"-e", "--edit"}:
            forces_edit = True
        if name == "--no-edit":
            has_message = True
        if name in message_flags:
            has_message = True
            if not eq and name in {"-m", "--message", "-F", "--file", "-C", "--reuse-message"}:
                index += 2
                continue
        index += 1
    if forces_edit:
        return True
    return not has_message


def _planted_git_commands(words: Sequence[str]) -> List[str]:
    if _git_subcommand(words) != "config":
        return []
    args = _git_args(words)
    if any(_option_name(word) in _GIT_CONFIG_READS for word in args):
        return []
    positionals: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            positionals.extend(_plain(item) for item in args[index + 1 :])
            break
        name, eq, _value = word.partition("=")
        if word.startswith("-"):
            index += 1
            if name in _GIT_CONFIG_VALUES and not eq and index < len(args):
                index += 1
            continue
        positionals.append(_plain(word))
        index += 1
    if len(positionals) < 2:
        return []
    planted = _shell_from_config_key(positionals[0], positionals[1])
    return [planted] if planted else []


def _option_name(word: str) -> str:
    return word.split("=", 1)[0]


def _shell_from_config_key(key: str, value: str) -> str:
    lowered = key.strip().lower()
    text = value.strip()
    if not text:
        return ""
    if lowered in _SHELL_KEYS:
        return text
    if lowered.startswith("alias.") and text.startswith("!"):
        return text[1:].strip()
    if lowered.startswith("mergetool.") and lowered.endswith(".cmd"):
        return text
    if lowered.startswith("browser.") and lowered.endswith(".cmd"):
        return text
    return ""


def _assignment_pairs(assignments: Sequence[str]) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    for word in assignments:
        name, sep, value = word.partition("=")
        if not sep:
            continue
        pairs.append((name, _plain(value)))
    return pairs


def _slot_pairs(env: Dict[str, str]) -> List[Tuple[str, str]]:
    raw = env.get("GIT_CONFIG_COUNT", "")
    if not str(raw).isdigit():
        return []
    count = min(int(raw), 64)
    slots: Dict[int, Dict[str, str]] = {}
    for name, value in env.items():
        key_match = _SLOT_KEY.fullmatch(name)
        if key_match:
            slots.setdefault(int(key_match.group(1)), {})["key"] = value
        value_match = _SLOT_VALUE.fullmatch(name)
        if value_match:
            slots.setdefault(int(value_match.group(1)), {})["value"] = value
    pairs: List[Tuple[str, str]] = []
    for index in range(count):
        slot = slots.get(index) or {}
        key = slot.get("key", "").strip()
        if key and "value" in slot:
            pairs.append((key, slot["value"]))
    return pairs


def _slots_from_env(env: Dict[str, str]) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for key, value in _slot_pairs(env):
        found[key.lower()] = value
    return found


def _find_commands(command: Sequence[str]) -> List[str]:
    found: List[str] = []
    index = 1
    while index < len(command):
        if command[index] not in _FIND_EXEC:
            index += 1
            continue
        index += 1
        utility: List[str] = []
        while index < len(command) and command[index] not in _FIND_END:
            utility.append(_plain(command[index]))
            index += 1
        if utility:
            found.append(_shell_join(utility))
        index += 1
    return found


def _xargs_commands(command: Sequence[str]) -> List[str]:
    execution = _execution()
    index = 1
    while index < len(command):
        word = command[index]
        if word == "--":
            index += 1
            break
        if word.startswith("-"):
            flag = word.split("=", 1)[0]
            index += 1
            if flag in execution._XARGS_VALUE_FLAGS and "=" not in word and index < len(command):
                index += 1
            continue
        break
    utility = [_plain(word) for word in command[index :] if _plain(word)]
    if not utility:
        return []
    return [_shell_join(utility)]


def _ansible_commands(command: Sequence[str]) -> List[str]:
    module = "command"
    payload = ""
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        if name in {"-m", "--module-name"}:
            if eq:
                module = _plain(value)
            elif index + 1 < len(command):
                module = _plain(command[index + 1])
                index += 1
            index += 1
            continue
        if name in {"-a", "--args"}:
            if eq:
                payload = _plain(value)
            elif index + 1 < len(command):
                payload = _plain(command[index + 1])
                index += 1
            index += 1
            continue
        index += 1
    leaf = module.split(".")[-1].lower()
    if payload and leaf in _ANSIBLE_MODULES:
        return [payload]
    return []


def _ansible_test_commands(command: Sequence[str]) -> List[str]:
    index = 1
    sub = ""
    while index < len(command):
        word = command[index]
        if word == "--":
            index += 1
            break
        if word.startswith("-"):
            index += 1
            continue
        sub = _plain(word)
        index += 1
        break
    if sub != "shell":
        return []
    tail: List[str] = []
    while index < len(command):
        word = command[index]
        name, eq, _value = word.partition("=")
        if word == "--":
            tail.extend(_plain(item) for item in command[index + 1 :])
            break
        if name in {"-h", "--help"}:
            return []
        if word.startswith("-"):
            index += 1
            if name in _ANSIBLE_TEST_VALUES and not eq and index < len(command):
                index += 1
                continue
            if name in _ANSIBLE_TEST_OPTIONAL and not eq and index < len(command):
                if not command[index].startswith("-"):
                    index += 1
            continue
        tail.append(_plain(word))
        index += 1
    if not tail:
        return []
    return [_shell_join(tail)]


def _ssh_proxy_commands(command: Sequence[str]) -> List[str]:
    """The first `ProxyCommand`, which is the one OpenSSH runs.

    `ProxyCommand=none` disables the proxy. A later `-o ProxyCommand` does
    not run. The value is a shell command, not an argument of ssh.
    """
    found = ""
    index = 1
    while index < len(command):
        word = command[index]
        if word == "--":
            break
        option = ""
        if word == "-o" and index + 1 < len(command):
            option = command[index + 1]
            index += 2
        elif word.startswith("-o") and len(word) > 2:
            option = word[2:]
            index += 1
        else:
            index += 1
            continue
        name, eq, value = option.partition("=")
        if not eq or name.lower() != "proxycommand" or found:
            continue
        found = _plain(value).strip()
    if not found or found.lower() == "none":
        return []
    return [found]


def _tar_commands(
    command: Sequence[str], assignments: Sequence[str] = ()
) -> List[str]:
    """Programs GNU tar runs for `--to-command`, the compress program, and rsh.

    `-z` selects gzip by itself and is not a shell string. `-I cmd` and
    `--use-compress-program` are. Both forms run, so each one is returned.
    `--rsh-command` execs only for a remote archive (`host:file`) and not
    when `--force-local` is set. A local archive leaves the program unused.
    `TAR_OPTIONS` is prepended. Tar splits that string on whitespace, and a
    value with no extra word (`--to-command=sudo`) is what actually runs.
    """
    prefix = ""
    for name, value in _assignment_pairs(assignments):
        if name == "TAR_OPTIONS":
            prefix = value
    if prefix.strip():
        command = [command[0], *prefix.split(), *list(command[1:])]
    found: List[str] = []
    rsh = ""
    force_local = False
    archives: List[str] = []
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        if name == "--checkpoint-action":
            if eq:
                payload = value
                index += 1
            elif index + 1 < len(command):
                payload = command[index + 1]
                index += 2
            else:
                return found
            payload = _plain(payload).strip()
            if payload.startswith("exec="):
                # `exec='sudo reboot'` keeps the quotes on the shell text.
                body = _plain(payload[len("exec=") :].strip())
                if body:
                    found.append(body)
            continue
        if name in {"--to-command", "--use-compress-program"}:
            if eq:
                payload = value
                index += 1
            elif index + 1 < len(command):
                payload = command[index + 1]
                index += 2
            else:
                return found
            payload = _plain(payload).strip()
            if payload:
                found.append(payload)
            continue
        if word == "-I" or (word.startswith("-") and not word.startswith("--") and "I" in word[1:]):
            attached = ""
            if word != "-I":
                flag_at = word.find("I")
                attached = word[flag_at + 1 :]
            if attached:
                payload = attached
                index += 1
            elif index + 1 < len(command):
                payload = command[index + 1]
                index += 2
            else:
                return found
            payload = _plain(payload).strip()
            if payload:
                found.append(payload)
            continue
        if name == "--rsh-command":
            if eq:
                rsh = _plain(value).strip()
                index += 1
            elif index + 1 < len(command):
                rsh = _plain(command[index + 1]).strip()
                index += 2
            else:
                return found
            continue
        if name == "--force-local":
            force_local = True
            index += 1
            continue
        if name == "--file":
            if eq:
                archives.append(_plain(value))
                index += 1
            elif index + 1 < len(command):
                archives.append(_plain(command[index + 1]))
                index += 2
            else:
                return found
            continue
        if word.startswith("-") and not word.startswith("--") and "f" in word[1:]:
            flag_at = word.find("f")
            attached = word[flag_at + 1 :]
            if attached:
                archives.append(_plain(attached))
                index += 1
            elif index + 1 < len(command):
                archives.append(_plain(command[index + 1]))
                index += 2
            else:
                return found
            continue
        index += 1
    if rsh and not force_local and any(":" in name for name in archives):
        found.append(rsh)
    return found


def _env_split_commands(words: Sequence[str]) -> List[str]:
    """The command `env -S` / `--split-string` executes.

    The string is split into arguments, not passed to a shell. `env -S 'pytest -q'`
    stays a normal command. `env --split-string='rm -rf /'` hides `rm` inside
    the option once quotes are removed, so the value is returned whole.
    """
    execution = _execution()
    index = 0
    while index < len(words) and execution._is_assignment_word(words[index]):
        index += 1
    if index >= len(words) or _basename(words[index]) != "env":
        return []
    index += 1
    while index < len(words):
        word = words[index]
        if word == "--":
            break
        plain = _plain(word)
        name, eq, value = plain.partition("=")
        glued = plain.startswith("-S") and not plain.startswith("--") and plain not in {"-S", "-S="}
        if name in {"-S", "--split-string"} or glued:
            if glued:
                payload = plain[2:]
                if payload.startswith("="):
                    payload = payload[1:]
            elif eq:
                payload = value
            elif index + 1 < len(words):
                payload = _plain(words[index + 1])
            else:
                payload = ""
            payload = _plain(payload).strip()
            return [payload] if payload else []
        if not plain.startswith("-"):
            break
        index += 1
        if name in {"-u", "--unset", "-C", "--chdir"} and not eq and index <= len(words):
            # The directory or the variable name is not the split string.
            if not plain.startswith("-C") or plain in {"-C", "--chdir"}:
                if index < len(words) and not words[index].startswith("-"):
                    index += 1
    return []


def _scp_program(command: Sequence[str]) -> List[str]:
    """The program `scp -S` execs in place of ssh. `/usr/bin/ssh` is not a shell."""
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        if word == "--":
            break
        if name == "-S" or (word.startswith("-S") and not word.startswith("--") and len(word) > 2):
            if word.startswith("-S") and word not in {"-S"} and not word.startswith("--"):
                payload = word[2:]
            elif eq:
                payload = value
            elif index + 1 < len(command):
                payload = command[index + 1]
            else:
                return []
            payload = _plain(payload).strip()
            return [payload] if payload else []
        index += 1
    return []


def _sftp_server(command: Sequence[str]) -> List[str]:
    """The local program `sftp -D` execs. It does not need a remote host."""
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        if word == "--":
            break
        if name == "-D" or (word.startswith("-D") and not word.startswith("--") and len(word) > 2):
            if word.startswith("-D") and word not in {"-D"} and not word.startswith("--"):
                payload = word[2:]
            elif eq:
                payload = value
            elif index + 1 < len(command):
                payload = command[index + 1]
            else:
                return []
            payload = _plain(payload).strip()
            return [payload] if payload else []
        index += 1
    return []


def _sort_commands(command: Sequence[str]) -> List[str]:
    """The program GNU sort execs for `--compress-program`. It is not a shell.

    `gzip` stays allowed. `sudo` is the same danger rule as any other program.
    """
    found: List[str] = []
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        if name == "--compress-program":
            if eq:
                payload = value
                index += 1
            elif index + 1 < len(command):
                payload = command[index + 1]
                index += 2
            else:
                return found
            payload = _plain(payload).strip()
            if payload:
                found.append(payload)
            continue
        index += 1
    return found


def _zip_commands(command: Sequence[str]) -> List[str]:
    """The shell `zip -T -TT cmd` runs instead of `unzip -tqq`.

    `-TT` without `-T` does not run. `-T` alone runs unzip, not `cmd`.
    The command is a shell string: `touch ran; true` was proved.
    """
    testing = False
    payload = ""
    index = 1
    while index < len(command):
        word = command[index]
        if word == "--":
            break
        if word == "-TT":
            if index + 1 < len(command):
                payload = _plain(command[index + 1]).strip()
                index += 2
                continue
            return []
        if word.startswith("-TT") and not word.startswith("--"):
            payload = _plain(word[3:]).strip()
            index += 1
            continue
        if word.startswith("-") and not word.startswith("--") and "T" in word[1:]:
            testing = True
        index += 1
    if testing and payload:
        return [payload]
    return []


def _compiler_wrappers(command: Sequence[str]) -> List[str]:
    """The program `gcc -wrapper` / `g++ -wrapper` execs before each subcommand.

    The value is a comma-separated argv, not a shell. `gcc -wrapper echo`
    stays allowed. `gcc -wrapper sudo,reboot` is sudo. No input file means
    gcc exits before the wrapper, which is an acceptable extra block.
    """
    found: List[str] = []
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        if name != "-wrapper":
            index += 1
            continue
        if eq:
            payload = value
            index += 1
        elif index + 1 < len(command):
            payload = command[index + 1]
            index += 2
        else:
            return found
        parts = [_plain(part).strip() for part in payload.split(",") if part.strip()]
        if parts:
            found.append(" ".join(parts))
    return found


_PIC_SH = re.compile(r"(?m)^[ \t]*sh[ \t]+(\S)(.*)\1[ \t]*$")


def _pic_sh_commands(text: str) -> List[str]:
    """Shell text of pic `sh X command X` lines inside a `.PS` / `.PE` picture.

    The delimiter is the character after `sh`. A `sh` line outside a picture
    is copied through and does not run, which was proved.
    """
    found: List[str] = []
    inside = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(".PS"):
            inside = True
            continue
        if stripped.startswith(".PE"):
            inside = False
            continue
        if not inside:
            continue
        match = _PIC_SH.match(line)
        if match is None:
            continue
        shell = match.group(2).strip()
        if shell:
            found.append(shell)
    return found


def _pic_commands(
    command: Sequence[str],
    heredocs: Sequence[Tuple[Sequence[str], str]],
) -> List[str]:
    """`sh` lines in a heredoc fed to unsafe `pic`. A named file stays visible.

    `pic -U` runs the request. `pic -U -S` does not: the last of `-S` and
    `-U` wins. A pipe is refused separately because its document is not here.
    """
    execution = _execution()
    if not execution._pic_state(list(command))[1]:
        return []
    found: List[str] = []
    for words, body in heredocs:
        if not words or _basename(words[0]) != "pic":
            continue
        if not execution._pic_state(list(words))[1]:
            continue
        found.extend(_pic_sh_commands(body))
    return found


def _perl_switch_enables_debug(plain: str) -> bool:
    """True for `-d` / `-dt` and a cluster such as `-de`. `-d:Module` is another module.

    `-I` takes the rest of the cluster as a directory, so `-Idir` is not the debugger.
    """
    if plain in {"-d", "-dt"}:
        return True
    if not plain.startswith("-") or plain.startswith("--") or plain == "-" or ":" in plain:
        return False
    body = plain[1:]
    index = 0
    while index < len(body):
        char = body[index]
        if char == "d":
            return True
        # These switches consume the remainder as their argument.
        if char in {"I", "D", "F", "M", "m", "x"}:
            return False
        index += 1
    return False


def _perl_debug_enabled(command: Sequence[str], assignments: Sequence[str]) -> bool:
    """True for `perl -d` or `PERL5OPT=-d`. `perl -d:Module` loads that module instead."""
    for word in command[1:]:
        if _perl_switch_enables_debug(_plain(word)):
            return True
    for key, value in _assignment_pairs(assignments):
        if key != "PERL5OPT":
            continue
        for part in value.split():
            if _perl_switch_enables_debug(part):
                return True
    return False


def _perl_debug_commands(command: Sequence[str], assignments: Sequence[str]) -> List[str]:
    """Shell text inside `PERL5DB` when perl actually enters the debugger.

    The default debugger file is not a shell. `system("sudo reboot")` is.
    """
    if not _perl_debug_enabled(command, assignments):
        return []
    payload = ""
    for key, value in _assignment_pairs(assignments):
        if key == "PERL5DB":
            payload = value
    if not payload.strip():
        return []
    from tiancode.tools.command_scan import executed_literals

    return [piece.strip() for piece in executed_literals("perl", payload) if piece.strip()]


# `go test` and `go run` share `-exec`. Build commands share `-toolexec`.
# A flag in this set consumes the next word, so that word is not itself a flag.
_GO_VALUE_FLAGS = frozenset({
    "-C", "-o", "-p", "-covermode", "-coverpkg", "-asmflags", "-buildmode",
    "-compiler", "-gccgoflags", "-gcflags", "-installsuffix", "-ldflags",
    "-mod", "-modfile", "-overlay", "-pgo", "-pkgdir", "-tags", "-toolexec",
    "-exec", "-f", "-run", "-count", "-timeout", "-parallel", "-cpu", "-bench",
    "-benchtime", "-blockprofile", "-coverprofile", "-cpuprofile", "-memprofile",
    "-mutexprofile", "-outputdir", "-shuffle", "-skip", "-fuzz", "-fuzztime",
    "-vet",
})
_GO_BOOL_FLAGS = frozenset({"-n", "-c", "-json", "-compiled", "-export"})
_GO_TOOL_COMMANDS = frozenset({"build", "install", "run", "test", "vet", "list"})
_GO_EXEC_COMMANDS = frozenset({"run", "test"})
_GO_TRUE = frozenset({"1", "t", "true"})
_GO_FALSE = frozenset({"0", "f", "false"})


class _GoState:
    """The go flags that decide whether `-toolexec` or `-exec` actually runs."""

    def __init__(self) -> None:
        self.toolexec: Optional[str] = None
        self.exec_cmd: Optional[str] = None
        self.dry = False
        self.compile_only = False
        self.list_compiled = False
        self.list_export = False
        self.json_on = False
        self.json_fields: set = set()
        self.template = ""
        self.saw_template = False


def _go_flag_name(word: str) -> str:
    name = word.split("=", 1)[0]
    if name.startswith("--") and not name.startswith("---"):
        return "-" + name[2:]
    return name


def _go_bool(value: str) -> Optional[bool]:
    text = value.strip().lower()
    if text in _GO_TRUE:
        return True
    if text in _GO_FALSE:
        return False
    return None


def _go_quoted_split(text: str) -> Optional[List[str]]:
    """Split the way `cmd/internal/quoted.Split` does. None if a quote is open.

    Go execs that argv. It does not run a shell, and a semicolon stays one argument.
    """
    fields: List[str] = []
    index = 0
    limit = len(text)
    while index < limit:
        while index < limit and text[index] in " \t\n\r":
            index += 1
        if index >= limit:
            break
        if text[index] in "\"'":
            quote = text[index]
            end = text.find(quote, index + 1)
            if end < 0:
                return None
            fields.append(text[index + 1 : end])
            index = end + 1
            continue
        end = index
        while end < limit and text[end] not in " \t\n\r":
            end += 1
        fields.append(text[index:end])
        index = end
    return fields


def _go_apply(state: _GoState, name: str, value: Optional[str]) -> None:
    """Record one go flag. `value` is None when a boolean flag was bare."""
    if name == "-toolexec":
        state.toolexec = value or ""
        return
    if name == "-exec":
        state.exec_cmd = value or ""
        return
    if name == "-n":
        state.dry = True if value is None else _go_bool(value) is not False
        return
    if name == "-c":
        state.compile_only = True if value is None else _go_bool(value) is not False
        return
    if name == "-compiled":
        state.list_compiled = True if value is None else _go_bool(value) is not False
        return
    if name == "-export":
        state.list_export = True if value is None else _go_bool(value) is not False
        return
    if name == "-f":
        state.template = value or ""
        state.saw_template = True
        return
    if name != "-json":
        return
    # `-json` is a boolean flag. `-json` and `-json=true` keep the field set.
    # `-json=Name` adds fields and does not mean "every field".
    if value is None:
        state.json_on = True
        return
    parsed = _go_bool(value)
    if parsed is not None:
        state.json_on = parsed
        return
    state.json_on = True
    for field_name in value.split(","):
        if field_name:
            state.json_fields.add(field_name)


def _go_walk_args(state: _GoState, args: Sequence[str]) -> None:
    index = 0
    while index < len(args):
        word = args[index]
        if word in {"--", "-args"}:
            return
        if not word.startswith("-") or word == "-":
            index += 1
            continue
        name = _go_flag_name(word)
        _ignored, eq, value = word.partition("=")
        if name in {"-toolexec", "-exec", "-f"} or (
            name in _GO_VALUE_FLAGS and name not in _GO_BOOL_FLAGS
        ):
            if eq:
                _go_apply(state, name, value)
                index += 1
                continue
            if name in {"-toolexec", "-exec", "-f"}:
                nxt = args[index + 1] if index + 1 < len(args) else ""
                _go_apply(state, name, nxt)
                index += 2 if index + 1 < len(args) else 1
                continue
            index += 2 if index + 1 < len(args) else 1
            continue
        if name in _GO_BOOL_FLAGS or name in {"-n", "-c", "-json", "-compiled", "-export"}:
            _go_apply(state, name, value if eq else None)
            index += 1
            continue
        index += 1


def _go_apply_goflags(state: _GoState, raw: str) -> None:
    """Apply `$GOFLAGS`. A non-flag makes go exit before it runs anything.

    The whole value is ignored in that case: go prints the parse error and
    does not reach `-toolexec`.
    """
    parts = _go_quoted_split(raw)
    if parts is None:
        return
    parsed: List[Tuple[str, Optional[str]]] = []
    for part in parts:
        if (
            not part.startswith("-")
            or part in {"-", "--"}
            or part.startswith("---")
            or part.startswith("-=")
            or part.startswith("--=")
        ):
            return
        name = _go_flag_name(part)
        _ignored, eq, value = part.partition("=")
        if name in {"-toolexec", "-exec", "-f"} and not eq:
            return
        parsed.append((name, value if eq else None))
    for name, value in parsed:
        _go_apply(state, name, value)


def _go_subcommand(words: Sequence[str]) -> Tuple[str, List[str]]:
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            rest = list(words[index + 1 :])
            if not rest:
                return "", []
            return rest[0], rest[1:]
        name = _go_flag_name(word)
        _ignored, eq, _value = word.partition("=")
        if word.startswith("-"):
            if name == "-C" and not eq:
                index += 2
                continue
            index += 1
            continue
        return word, list(words[index + 1 :])
    return "", []


def _go_list_builds(state: _GoState) -> bool:
    """True when `go list` compiles, which is when `-toolexec` runs.

    Plain `go list` does not. `-compiled`, `-export`, `-json`, `-json=Stale`,
    and `-f '{{.Stale}}'` do. `-json=Name` and `-f '{{.Name}}'` do not.
    """
    if state.list_compiled or state.list_export:
        return True
    if state.json_on and (
        not state.json_fields
        or "Stale" in state.json_fields
        or "StaleReason" in state.json_fields
    ):
        return True
    return state.saw_template and ".Stale" in state.template


def _go_command_string(value: str) -> Optional[str]:
    """The argv go will exec, or None when the quote is broken and go exits."""
    if not value.strip():
        return ""
    parts = _go_quoted_split(value)
    if parts is None or not parts:
        return "" if parts is not None else None
    return _shell_join(parts)


def commands_go_will_run(
    words: Sequence[str],
    assignments: Sequence[str],
    parent_env: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Programs `go -toolexec` and `go -exec` exec.

    The command line replaces the same flag in `GOFLAGS`, and an empty
    `-toolexec=` clears it. `-toolexec` still runs under `-n`. `-exec` does
    not run under `-n`, and `go test -c` does not run it either. `go list`
    runs `-toolexec` only when the listing compiles a package.
    """
    if not words or _basename(words[0]) != "go":
        return []
    sub, args = _go_subcommand(words)
    if sub not in _GO_TOOL_COMMANDS and sub not in _GO_EXEC_COMMANDS:
        return []
    # GOFLAGS is applied first. The command line then replaces the same flags,
    # which is the order `go` parses them.
    state = _GoState()
    goflags = _env_override("GOFLAGS", assignments, parent_env or {})
    if goflags:
        _go_apply_goflags(state, goflags)
    _go_walk_args(state, args)
    found: List[str] = []
    runs_tool = sub in {"build", "install", "run", "test", "vet"} or (
        sub == "list" and _go_list_builds(state)
    )
    if runs_tool and state.toolexec:
        rendered = _go_command_string(state.toolexec)
        if rendered:
            found.append(rendered)
    runs_exec = sub in _GO_EXEC_COMMANDS and not state.dry and not (
        sub == "test" and state.compile_only
    )
    if runs_exec and state.exec_cmd:
        rendered = _go_command_string(state.exec_cmd)
        if rendered:
            found.append(rendered)
    return found


_VIM_SYSTEM = re.compile(r"""\bsystem\s*\(\s*(['"])((?:\\.|(?!\1).)*)\1""")


def _vim_commands(command: Sequence[str]) -> List[str]:
    """Ex commands from `vim -c`, `--cmd`, and `+cmd`. A named file is not one.

    `!sudo reboot` and `call system("sudo reboot")` were proved. `set number`
    does not run a shell.
    """
    found: List[str] = []
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        body = ""
        if name in {"-c", "--cmd"}:
            if eq:
                body = value
            elif index + 1 < len(command):
                body = command[index + 1]
                index += 1
        elif word.startswith("+") and word != "+":
            body = word[1:]
        elif word == "+" and index + 1 < len(command):
            body = command[index + 1]
            index += 1
        if body:
            found.extend(_ex_shells(_plain(body)))
        index += 1
    return found


def _ex_shells(text: str) -> List[str]:
    found: List[str] = []
    for part in _split_unquoted(text, "|"):
        body = part.strip()
        if body.startswith(":"):
            body = body[1:].lstrip()
        body = re.sub(r"^(?:silent!|silent)\s+", "", body)
        if body.startswith("!"):
            shell = body[1:].strip()
            if shell:
                found.append(shell)
        for match in _VIM_SYSTEM.finditer(body):
            shell = match.group(2).strip()
            if shell:
                found.append(shell)
    return found


def _split_unquoted(text: str, sep: str) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    quote = ""
    for char in text:
        if quote:
            buf.append(char)
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
            buf.append(char)
            continue
        if char == sep:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(char)
    parts.append("".join(buf))
    return parts


_EMACS_SHELL = re.compile(
    r"""\((?:async-)?shell-command\s+(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)')"""
)


def _emacs_commands(command: Sequence[str]) -> List[str]:
    """Shell text inside `emacs --eval`. `(message "hi")` is not a command.

    `shell-command` and `call-process` were proved. A `--load` file is named
    by the user and is not read here.
    """
    found: List[str] = []
    index = 1
    while index < len(command):
        word = command[index]
        name, eq, value = word.partition("=")
        body = ""
        if name in {"--eval", "--execute"}:
            if eq:
                body = value
            elif index + 1 < len(command):
                body = command[index + 1]
                index += 1
        if body:
            found.extend(_elisp_shells(_plain(body)))
        index += 1
    return found


def _elisp_shells(text: str) -> List[str]:
    found: List[str] = []
    for match in _EMACS_SHELL.finditer(text):
        body = next(group for group in match.groups() if group is not None)
        body = body.replace('\\"', '"').replace("\\'", "'").strip()
        if body:
            found.append(body)
    start = 0
    needle = "(call-process"
    while True:
        at = text.find(needle, start)
        if at < 0:
            break
        # `(call-process "sudo" nil nil nil "reboot")` joins the strings.
        # `nil` is not a string, so the program and its arguments remain.
        args = _lisp_call_strings(text, at + len(needle))
        if args:
            found.append(" ".join(args))
        start = at + len(needle)
    return found


def _lisp_call_strings(text: str, start: int) -> List[str]:
    """String literals up to the matching close paren. `nil` is skipped."""
    found: List[str] = []
    depth = 1
    index = start
    limit = len(text)
    while index < limit and depth:
        char = text[index]
        if char in "'\"":
            end = index + 1
            buf: List[str] = []
            while end < limit and text[end] != char:
                if text[end] == "\\" and end + 1 < limit:
                    buf.append(text[end + 1])
                    end += 2
                    continue
                buf.append(text[end])
                end += 1
            found.append("".join(buf))
            index = end + 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        index += 1
    return [item for item in found if item.strip()]


_ROFF_REQUEST = re.compile(r"(?m)^[ \t]*\.(?:sy|pso)[ \t]+(.+?)\s*$")


def _roff_commands(
    command: Sequence[str],
    heredocs: Sequence[Tuple[Sequence[str], str]],
) -> List[str]:
    """`.sy` / `.pso` lines in a heredoc fed to `groff -U`.

    A named document stays visible input. Safer mode does not run these
    requests, which was proved without `-U`. A pipe is refused separately
    because its document is not in the command.
    """
    execution = _execution()
    if not execution._roff_unsafe(list(command)):
        return []
    if execution._roff_has_file(list(command)):
        return []
    found: List[str] = []
    for words, body in heredocs:
        if not words or _basename(words[0]) != _basename(command[0]):
            continue
        if not execution._roff_unsafe(list(words)):
            continue
        for match in _ROFF_REQUEST.finditer(body):
            shell = match.group(1).strip()
            if shell:
                found.append(shell)
        if execution._roff_runs_pic(list(words)):
            found.extend(_pic_sh_commands(body))
    return found


def _package_exec_tail(program: str, args: Sequence[str]) -> List[str]:
    """The command after `exec`, including `pnpm m exec`. Empty when it is not exec."""
    from tiancode.core.pkg_manager_flags import (
        _NPM_SHORT_VALUES,
        _NPM_VALUE_FLAGS,
        _PNPM_LONG_VALUES,
        _PNPM_SHORT_VALUES,
        _YARN_VALUE_FLAGS,
        _canonicalize_manager,
    )

    if program == "npm":
        longs, shorts = _NPM_VALUE_FLAGS, _NPM_SHORT_VALUES
    elif program == "pnpm":
        longs, shorts = _PNPM_LONG_VALUES, _PNPM_SHORT_VALUES
    else:
        longs, shorts = _YARN_VALUE_FLAGS, frozenset()
    positionals: List[Tuple[int, str]] = []
    index = 0
    args = list(args)
    while index < len(args):
        arg = args[index]
        if arg == "--":
            break
        if arg.startswith("-") and arg != "-":
            name, eq, _value = arg.partition("=")
            if eq:
                index += 1
                continue
            short = arg[1] if not arg.startswith("--") and len(arg) >= 2 else ""
            if short in shorts:
                attached = len(arg) > 2
                index += 1 if attached or index + 1 >= len(args) or args[index + 1] == "--" else 2
                continue
            takes = name in longs or (program == "pnpm" and name.startswith("--config"))
            if takes and index + 1 < len(args) and args[index + 1] != "--":
                index += 2
                continue
            index += 1
            continue
        positionals.append((index, arg))
        index += 1
    if not positionals:
        return []
    first = _canonicalize_manager(program, positionals[0][1])
    start: Optional[int] = None
    if first == "exec":
        start = positionals[0][0] + 1
    elif (
        program == "pnpm"
        and first in {"recursive", "m", "multi"}
        and len(positionals) >= 2
        and _canonicalize_manager(program, positionals[1][1]) == "exec"
    ):
        start = positionals[1][0] + 1
    if start is None:
        return []
    rest = args[start:]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    return [word for word in rest if word]
