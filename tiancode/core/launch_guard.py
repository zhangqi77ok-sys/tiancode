"""Refuse a build tool when a file it would run hides a dangerous command.

`git status` and `cmake -E echo` stay allowed. The checks below read the
file the tool would execute: a git config or hook, a `//go:generate` line,
a Go environment file's `GOFLAGS`, a CMake `execute_process` (including a
toolchain or project include), a Cargo `rustc-wrapper` or `runner`
(including `RUSTC_WRAPPER`), a `PERL5OPT` module under a relative `-I`, a
`PERL5DB` string, a Python `sitecustomize` on `PYTHONPATH`, a
`CTestTestfile.cmake` `add_test`, a `ctest -S` / `ctest --script`
dashboard script's `execute_process` (including an `include()` of
another file in the workspace), a `cmake -P` or configure `include()` /
`add_subdirectory()` of `execute_process`, `cmake_language(CALL)` and a
configure-time `cmake_language(DEFER CALL)`, a `CTestCustom.cmake`
`CTEST_CUSTOM_PRE_TEST` / `CTEST_CUSTOM_POST_TEST`, an ssh config `Match exec` or
`ProxyCommand`, a `gcc`/`g++`/`clang` program selected by `-B`,
`COMPILER_PATH`, `@file`, `CCC_OVERRIDE_OPTIONS`, `clang --config`,
`-fuse-ld=`, or `--ld-path=` (and `cc` / `c++` when that name is a symlink
to one of those drivers), an npm/pnpm/yarn `script-shell`, an Ansible
playbook task (`command` / `shell` / `raw` / `script`, including
`local_action` and `action`) or executable inventory script, a CMake
`CMAKE_PROJECT_<NAME>_INCLUDE` file, and a Cargo linker from `RUSTFLAGS`,
`build.rustflags`, or `target.'cfg(all())'`. Global git config, a non-shell
alias, and Cargo's `rustc` / `rustdoc` programs are read the same way.
`TAR_OPTIONS`, a cgo `CC`/`CXX`, `CARGO_TARGET_<triple>_RUNNER`, a
CMake `--build` custom command, and a C compiler or linker launcher in
the CMake cache are read the same way. Configuring a C or C++
project also runs `CC` / `CXX` or `CMAKE_<LANG>_COMPILER`, and
`cmake --build` runs the compiler recorded in the cache when that
language is compiled. `git help <topic>` runs `man.<tool>.cmd` or
`man.man.path`, and `git bugreport` runs `GIT_EDITOR` or else `EDITOR`.
`cargo build` / `check` / `test` / `run` / `doc` / `rustc` run `build.rs`.
npm and pnpm apply `.npmrc` `node-options` when a script actually starts
`node`. `gcc -specs` `*linker` runs when gcc is linking. A symlink is not followed.
This is not a language parser, and it does not start the tool to ask it.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


_MAX_TEXT = 512_000
_MAX_INCLUDES = 8
_MAX_GO_FILES = 500
_GENERATE = re.compile(r"^[ \t]*//go:generate[ \t]+(.+?)\s*$")
_SECTION = re.compile(r"^\s*\[([A-Za-z0-9.-]+)(?:\s+\"([^\"]*)\")?\]\s*$")
_CMAKE_SKIP = frozenset({
    "-E", "--build", "--install", "--open", "--find-package", "--help", "-help",
    "--version", "-version", "--system-information", "--list-presets",
})
_CMAKE_VALUES = frozenset({
    "-P", "-C", "-S", "-B", "-G", "-A", "-T", "-D", "--toolchain",
    "--install-prefix", "--preset",
})
_CMAKE_END = frozenset({
    "COMMAND", "WORKING_DIRECTORY", "TIMEOUT", "RESULT_VARIABLE", "RESULTS_VARIABLE",
    "OUTPUT_VARIABLE", "ERROR_VARIABLE", "INPUT_FILE", "OUTPUT_FILE", "ERROR_FILE",
    "OUTPUT_QUIET", "ERROR_QUIET", "COMMAND_ECHO", "OUTPUT_STRIP_TRAILING_WHITESPACE",
    "ERROR_STRIP_TRAILING_WHITESPACE", "ENCODING", "ECHO_OUTPUT_VARIABLE",
    "ECHO_ERROR_VARIABLE", "COMMAND_ERROR_IS_FATAL",
})
_CARGO_WRAPPER = frozenset({
    "build", "check", "test", "run", "bench", "install", "rustc", "clippy", "fix", "doc",
})
_CARGO_RUNNER = frozenset({"run", "test", "bench"})
# These subcommands link. `check`, `clippy`, `doc`, and `fix` do not, so a
# configured linker must not be refused for them.
_CARGO_LINK = frozenset({"build", "test", "run", "bench", "install", "rustc"})
# `build.rustc` runs for these. `cargo rustc` and `clippy` compiled without it.
_CARGO_RUSTC = frozenset({"build", "check", "test", "run", "rustc"})
# The workspace wrapper also wraps the rustc `cargo doc` invokes.
_CARGO_WORKSPACE = frozenset({"build", "check", "test", "run", "doc", "rustc"})
# These run `build.rs` or `[package] build`. `metadata`, `clean`, and `fmt` do not.
# `clippy` was not proved on a fresh tree, so it is not in this set.
_CARGO_BUILD_SCRIPT = frozenset({"build", "check", "test", "run", "doc", "rustc"})
_CARGO_VALUES = frozenset({
    "--config", "--manifest-path", "--target-dir", "--color", "-Z", "--message-format",
    "--target", "--features", "--profile", "-j", "--jobs", "--out-dir", "--artifact-dir",
    "--lockfile-path", "--ignore-rust-version", "--timings", "--explain",
})
_GO_VALUES = frozenset({"-C", "-modfile", "-overlay", "-run"})
_INSPECTED = frozenset({"git", "go", "cmake", "cargo", "perl", "prove", "ctest"})
_EXPORTED_ENV = frozenset({
    "GIT_EXTERNAL_DIFF", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "EDITOR",
    "GIT_ASKPASS", "PERL5DB", "PERL5OPT", "PYTHONPATH",
    "RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WRAPPER", "GOFLAGS", "GOENV",
    "COMPILER_PATH", "CCC_OVERRIDE_OPTIONS", "npm_config_script_shell",
    "ANSIBLE_INVENTORY", "ANSIBLE_CONFIG", "GIT_ALLOW_PROTOCOL",
    "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS",
    "RUSTC", "CARGO_BUILD_RUSTC", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
    "RUSTDOC", "CARGO_BUILD_RUSTDOC",
    "HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM",
    "TAR_OPTIONS", "CC", "CXX", "CGO_ENABLED",
    "GIT_CONFIG_SYSTEM", "GIT_DIR", "GIT_WORK_TREE",
})
_WRAPPER_VALUE = re.compile(
    r"build\.rustc-wrapper\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|(\S+))",
    re.IGNORECASE,
)
_RUNNER_VALUE = re.compile(
    r"(?:^|\.)runner\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|(\S+))",
    re.IGNORECASE,
)
_PERL_SUB = re.compile(r"\bsub\b\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*)?\{")


def launch_block_reason(command: str, work_dir: Path) -> Optional[str]:
    """Why this command must not start, or None when no on-disk launcher is unsafe."""
    from tiancode.tools.execution import (
        _directory_inside,
        _peel_prefixes,
        _quote_aware_segments,
        _shell_words,
        _split_words,
        _unquote_shell_word,
        get_sanitized_env,
    )

    root = work_dir.resolve()
    cwd: Optional[Path] = root
    parent = get_sanitized_env()
    # `export GIT_EDITOR=...; git commit` is one shell. The export is not a
    # prefix of the git segment, but the child still inherits it.
    exported: Dict[str, str] = {}
    for segment in _quote_aware_segments(command):
        peeled = _peel_prefixes(_split_words(segment.strip()))
        if peeled is None:
            continue
        assignments, words = peeled
        words = _shell_words(words)
        if not words:
            continue
        program = Path(_unquote_shell_word(words[0])).name.lower()
        plain = [_unquote_shell_word(word) for word in words]
        if program == "cd" or program.startswith("cd"):
            if program != "cd":
                cwd = None
                continue
            target = plain[1] if len(plain) > 1 else ""
            nxt = None if cwd is None else _directory_inside(cwd, target, root)
            cwd = nxt
            continue
        if program == "export":
            for word in plain[1:]:
                name, sep, value = word.partition("=")
                if sep and (
                    name in _EXPORTED_ENV
                    or (name.startswith("CARGO_TARGET_") and name.endswith("_RUNNER"))
                ):
                    exported[name] = value.strip("'\"")
            continue
        parent_here = dict(parent)
        parent_here.update(exported)
        if cwd is None and program in {"ssh", "scp", "sftp"}:
            reason = _ssh_reason(plain, root, root)
            if reason:
                return reason
            continue
        if cwd is None and program in _INSPECTED:
            return "命令在越出工作区的目录中运行，已拒绝执行"
        if cwd is None:
            continue
        reason = _reason_for(program, plain, assignments, cwd, root, parent_here)
        if reason:
            return reason
    return None


def _reason_for(
    program: str,
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    if program == "git":
        return _git_reason(words, assignments, cwd, root, parent)
    if program == "go":
        return _go_reason(words, assignments, cwd, root, parent)
    if program == "prove":
        # prove starts perl, so PERL5OPT and PERL5DB apply. prove's own
        # letters are not perl switches.
        return _perl_reason(["perl"], assignments, cwd, root, parent)
    if program == "cmake":
        return _cmake_reason(words, assignments, cwd, root, parent)
    if program == "cpack":
        return _cpack_reason(words, cwd, root)
    if program == "cargo":
        return _cargo_reason(words, cwd, root, assignments, parent)
    kind = _resolved_compiler_kind(program, parent)
    if kind:
        return _compiler_launch_reason(kind, words, assignments, cwd, root, parent)
    if program == "perl":
        return _perl_reason(words, assignments, cwd, root, parent)
    if program in {"python", "python2", "python3"} or program.startswith("python3."):
        return _python_reason(words, assignments, cwd, root, parent)
    if program == "ctest":
        return _ctest_reason(words, cwd, root)
    if program in {"ssh", "scp", "sftp"}:
        return _ssh_reason(words, cwd, root)
    if program in {"npm", "pnpm", "yarn"}:
        reason = _script_shell_reason(program, words, assignments, cwd, root, parent)
        if reason:
            return reason
        if program in {"npm", "pnpm"}:
            return _node_options_reason(program, words, cwd, root)
        return None
    if program in {"ansible", "ansible-playbook", "ansible-inventory"}:
        return _ansible_reason(program, words, assignments, cwd, root, parent)
    if program == "tar":
        return _tar_options_reason(words, assignments, parent)
    return None


def _tar_options_reason(
    words: Sequence[str], assignments: Sequence[str], parent: Dict[str, str]
) -> Optional[str]:
    """Refuse `TAR_OPTIONS` from the parent or an earlier `export`.

    A prefix on the tar command is handled with the other concealed commands.
    Tar splits the value on whitespace and runs `--to-command`, `-I`, and
    `--checkpoint-action=exec` from it.
    """
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import _env_override, _tar_commands

    chosen = _env_override("TAR_OPTIONS", assignments, parent)
    if not chosen or not chosen.strip():
        return None
    for extra in _tar_commands(words, [f"TAR_OPTIONS={chosen}"]):
        if is_dangerous_command(extra):
            return "tar 的 TAR_OPTIONS 会执行高危命令，已拒绝执行"
    return None


def _git_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import (
        _expand_git_alias,
        _git_subcommand,
        _help_man_path,
        commands_git_will_run,
        effective_git_config,
    )

    sub = _git_subcommand(words)
    work, git_dir, locate_error = _locate_git(words, assignments, parent, cwd, root)
    if locate_error and sub and sub not in {"version", "help"}:
        return locate_error
    if locate_error:
        work, git_dir = cwd, None
    loaded, helpers, include_error = _git_layered_config(git_dir, assignments, parent)
    if include_error and sub and sub not in {"version", "help"}:
        return include_error
    include_errors: List[str] = []

    def loader(raw: str) -> Tuple[Dict[str, str], Optional[str]]:
        return _include_config(Path(raw), git_dir)

    def matches(condition: str) -> bool:
        if git_dir is None:
            return False
        return _includeif_matches(
            condition, git_dir, _checked_out_branch(git_dir), work
        )

    config = effective_git_config(
        words,
        assignments,
        loaded,
        parent,
        include_loader=loader,
        includeif_matches=matches,
        include_errors=include_errors,
    )
    if include_errors and sub and sub not in {"version", "help"}:
        return include_errors[0]
    expanded, expand_error = _expand_git_alias(list(words), config)
    if expand_error and sub and sub not in {"version", "help"}:
        return expand_error
    use = expanded
    default_remote = _upstream_remote(loaded, work) or "origin"
    for extra in commands_git_will_run(
        use,
        assignments,
        file_config=loaded,
        parent_env=parent,
        credential_helpers=helpers,
        default_remote=default_remote,
        include_loader=loader,
        includeif_matches=matches,
        include_errors=include_errors,
    ):
        if is_dangerous_command(extra):
            return "git 的配置会执行高危命令，已拒绝执行"
    man_path = _help_man_path(use, config)
    if man_path:
        reason = _program_text_reason(man_path, cwd, root, "git help 的 man 程序")
        if reason:
            return reason
    if include_errors and sub and sub not in {"version", "help"}:
        return include_errors[0]
    ambient, _ambient_helpers, ambient_error = _git_layered_config(None, assignments, parent)
    if ambient_error and sub and sub not in {"version", "help"}:
        return ambient_error
    packed = _pack_hook_reason(use, config, ambient or {}, work)
    if packed:
        return packed
    foreach = _submodule_foreach_reason(use, work, root)
    if foreach:
        return foreach
    attribute = _git_attribute_reason(use, assignments, loaded, parent, work, root)
    if attribute:
        return attribute
    cloned = _clone_filter_reason(use, assignments, parent, work, root)
    if cloned:
        return cloned
    template = _clone_template_reason(use, assignments, loaded, parent, work, root)
    if template:
        return template
    received = _push_receive_reason(use, assignments, loaded, parent, work, root)
    if received:
        return received
    alternate = _alternate_refs_reason(use, assignments, loaded, parent, work, root)
    if alternate:
        return alternate
    return _hook_reason(use, work, root, loaded, assignments, parent, git_dir=git_dir)


_SHA = re.compile(r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$")
_ALT_MESSAGE = "git 的备用引用命令会执行高危命令，已拒绝执行"
_PUSH_SEND_FLAGS = frozenset({"--all", "--mirror", "--tags", "--follow-tags"})
_PUSH_DELETE_FLAGS = frozenset({"--delete", "-d"})
_ALT_FETCH = frozenset({"fetch", "pull", "fetch-pack"})
_ATTR_DRIVER = re.compile(r"(?:^|\s)(filter|diff|merge)=([A-Za-z0-9_.-]+)")
_MAX_ATTR_FILES = 32


def _git_attribute_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    file_config: Dict[str, str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Optional[str]:
    """Block a clean, smudge, textconv, or merge-driver command when an attribute selects it.

    Without a matching attribute the command does not run, which was proved
    for `filter.clean`. `git status` does run `clean`, and so does `git stash`
    (the default push). `stash list` does not. `checkout`, `restore`,
    `switch`, `merge`, `rebase`, `cherry-pick`, `revert`, `pull`, and `am`
    run `smudge`. `stash pop`, `stash apply`, and `stash branch` do too.
    `worktree add` checks out unless `--no-checkout` is set. `checkout-index`
    does when it is given a path, `-a`, or `--stdin`.     `diff`, `show`, and
    `log -p` run `textconv`. `whatchanged -p` does too, including when a newer
    git only accepts it with `--i-still-use-this`. `whatchanged` without
    a patch and `format-patch` do not. `diff-index`, `diff-tree`, and
    `diff-files` run it only with both `-p` and `--textconv`. `blame` and
    `annotate` run it unless `--no-textconv`. `grep --textconv` runs it;
    plain `grep` does not.
    `cat-file --textconv` runs it. `cat-file --filters` runs `smudge`.
    `cat-file -p`, `--batch`, and passing both conversion flags do not.
    `diff.<name>.command` runs for `git diff`.
    `merge.<name>.driver` runs for `git merge`, `cherry-pick`, `rebase`,
    `merge-tree` (including the older three-tree form), `am -3`,
    `apply --3way`/`-3`, and `stash apply`/`pop`. `checkout -m` / `--merge`
    and `checkout --conflict=merge` run it, and so do `switch -m` / `--merge`
    and `restore --merge` / `--conflict=merge`. A plain checkout or switch
    does not. A patch that applies without the three-way fallback does not
    run the driver; the guard still refuses when three-way is left on, the
    same way `am -3` does.
    A worktree `git diff` runs `clean`;
    `--cached` and a two-commit diff do not. `hash-object` runs `clean`
    for a path unless `--no-filters`. `read-tree --reset -u` and
    `--prefix -u`, and `sparse-checkout set`, run `smudge`.
    A non-empty `filter.<name>.process` replaces `clean` and `smudge`.
    Git 2.56 starts that process for `git status` when a filtered file is
    dirty. Git 2.43 does not, but the guard does not depend on the installed
    version, so a dangerous process is refused for `status` as well.
    """
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import (
        _git_args,
        _git_subcommand,
        _patch_requested,
        effective_git_config,
    )

    config = effective_git_config(words, assignments, file_config, parent)
    sub = _git_subcommand(words)
    if not sub:
        return None
    wanted: List[Tuple[str, str, str]] = []
    args = _git_args(words)
    stash_action = _stash_action(args) if sub == "stash" else ""
    diff_worktree = sub == "diff" and _diff_reads_worktree(args, cwd)
    hash_clean = sub == "hash-object" and _hash_object_filters(args)
    clean = (
        sub in {"add", "status", "commit"}
        or stash_action in {"push", "save"}
        or diff_worktree
        or hash_clean
    )
    smudge = sub in {
        "checkout", "restore", "switch", "merge", "rebase", "cherry-pick", "revert", "pull", "am",
    } or stash_action in {"pop", "apply", "branch"}
    if sub == "worktree" and _worktree_checks_out(args):
        smudge = True
    if sub == "checkout-index" and _checkout_index_writes(args):
        smudge = True
    if sub == "read-tree" and _read_tree_writes(args):
        smudge = True
    if sub == "sparse-checkout" and _sparse_checkout_writes(args):
        smudge = True
    show_patch = sub in {"diff", "show"} or (
        sub in {"log", "whatchanged"} and _log_shows_patch(args)
    )
    textconv = show_patch or _blame_uses_textconv(sub, args) or _grep_uses_textconv(sub, args)
    if (
        sub in {"diff-index", "diff-tree", "diff-files"}
        and _patch_requested(args)
        and _explicit_textconv(args)
    ):
        textconv = True
    cat_mode = _cat_file_conversion(args) if sub == "cat-file" else ""
    if cat_mode == "smudge":
        smudge = True
    elif cat_mode == "textconv":
        textconv = True
    # `diff.<name>.command` was proved for `git diff` only. `log --ext-diff`
    # runs `diff.external` and does not run the attribute command.
    external = sub == "diff"
    merge_driver = sub in {"merge", "cherry-pick", "rebase", "merge-tree"} or stash_action in {"apply", "pop"}
    if sub in {"am", "apply"} and _am_three_way(args):
        merge_driver = True
    if _recreates_merge(sub, args):
        merge_driver = True
    # `status` still runs `clean`. A process filter replaces that clean command.
    # Git 2.56 also starts that process for `git status` when a filtered file is dirty.
    # `hash-object` starts the same process when one is configured.
    runs_process = smudge or clean
    for key, value in config.items():
        text = value.strip()
        if not text or not is_dangerous_command(text):
            continue
        if clean and key.startswith("filter.") and key.endswith(".clean"):
            name = key[len("filter.") : -len(".clean")]
            if name and not _filter_process(config, name):
                wanted.append(("filter", name, text))
        elif smudge and key.startswith("filter.") and key.endswith(".smudge"):
            name = key[len("filter.") : -len(".smudge")]
            if name and not _filter_process(config, name):
                wanted.append(("filter", name, text))
        elif runs_process and key.startswith("filter.") and key.endswith(".process"):
            name = key[len("filter.") : -len(".process")]
            if name:
                wanted.append(("filter", name, text))
        elif textconv and key.startswith("diff.") and key.endswith(".textconv"):
            name = key[len("diff.") : -len(".textconv")]
            if name:
                wanted.append(("diff", name, text))
        elif external and key.startswith("diff.") and key.endswith(".command"):
            name = key[len("diff.") : -len(".command")]
            if name and name != "external":
                wanted.append(("diff", name, text))
        elif merge_driver and key.startswith("merge.") and key.endswith(".driver"):
            name = key[len("merge.") : -len(".driver")]
            if name:
                wanted.append(("merge", name, text))
    if not wanted:
        return None
    paths, error = _attribute_files(cwd, root)
    if error:
        return error
    selected = _attribute_drivers(paths)
    if isinstance(selected, str):
        return selected
    for kind, name, _text in wanted:
        if (kind, name) in selected:
            return "git 的属性过滤器会执行高危命令，已拒绝执行"
    return None


def _conflict_style_merge(args: Sequence[str]) -> bool:
    """True when `--conflict=merge` is present. `--conflict=diff3` is not that."""
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            return False
        name, eq, value = word.partition("=")
        if name == "--conflict":
            style = value if eq else (args[index + 1] if index + 1 < len(args) else "")
            if style == "merge":
                return True
        index += 1
    return False


def _recreates_merge(sub: str, args: Sequence[str]) -> bool:
    """True when this command was proved to run a merge driver outside `git merge`.

    `checkout -m` / `--merge` and `switch -m` / `--merge` merge local changes.
    `checkout --conflict=merge` and `restore --merge` / `--conflict=merge`
    rebuild a conflict. A plain checkout, switch, or restore does not.
    """
    from tiancode.tools.hidden_exec import _flag_present

    if sub in {"checkout", "switch"} and _flag_present(args, frozenset({"-m", "--merge"})):
        return True
    if sub == "restore" and _flag_present(args, frozenset({"--merge"})):
        return True
    return sub in {"checkout", "restore"} and _conflict_style_merge(args)


def _log_shows_patch(args: Sequence[str]) -> bool:
    for word in args:
        if word == "--":
            return False
        name = word.split("=", 1)[0]
        if name in {"-p", "--patch", "-u"}:
            return True
        if word.startswith("-") and not word.startswith("--") and "p" in word[1:]:
            return True
    return False


def _blame_uses_textconv(sub: str, args: Sequence[str]) -> bool:
    """`git blame` and `git annotate` run textconv unless `--no-textconv` wins."""
    if sub not in {"blame", "annotate"}:
        return False
    disabled = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name == "--textconv":
            disabled = False
        elif name == "--no-textconv":
            disabled = True
    return not disabled


def _explicit_textconv(args: Sequence[str]) -> bool:
    """The last of `--textconv` / `--no-textconv`. Default is off for plumbing."""
    enabled = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name == "--textconv":
            enabled = True
        elif name == "--no-textconv":
            enabled = False
    return enabled


def _cat_file_conversion(args: Sequence[str]) -> str:
    """`smudge` for `--filters`, `textconv` for `--textconv`, else nothing.

    `--batch` does not run either. Passing both flags is an error and runs
    neither. `-p` and a bare blob do not convert.
    """
    filters = False
    textconv = False
    batch = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"--batch", "--batch-check"}:
            batch = True
        elif name == "--filters":
            filters = True
        elif name == "--no-filters":
            filters = False
        elif name == "--textconv":
            textconv = True
        elif name == "--no-textconv":
            textconv = False
    if batch or (filters and textconv):
        return ""
    if filters:
        return "smudge"
    if textconv:
        return "textconv"
    return ""


def _grep_uses_textconv(sub: str, args: Sequence[str]) -> bool:
    """Plain `git grep` does not run textconv. `--textconv` does. The last flag wins."""
    if sub != "grep":
        return False
    enabled = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name == "--textconv":
            enabled = True
        elif name == "--no-textconv":
            enabled = False
    return enabled


def _hash_object_filters(args: Sequence[str]) -> bool:
    """`git hash-object` applies clean for a path. `--stdin` alone does not.

    A file operand is a path. `--path` is too. The last of `--no-filters` and
    `--filters` wins, and `--no-filters` stores the bytes as they are.
    """
    enabled = True
    has_path = False
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            has_path = has_path or index + 1 < len(args)
            break
        name, eq, _value = word.partition("=")
        if name == "--no-filters":
            enabled = False
        elif name == "--filters":
            enabled = True
        elif name == "--path":
            has_path = True
            if not eq:
                index += 1
        elif name in {"-t"} and not eq:
            index += 1
        elif word.startswith("-"):
            index += 1
            continue
        else:
            has_path = True
        index += 1
    return enabled and has_path


def _am_three_way(args: Sequence[str]) -> bool:
    """`git am` and `git apply` run a merge driver when three-way is left on.

    `-3` / `--3way` turn it on. `--no-3way` turns it off. The last one wins.
    A plain `am` or `apply` does not.
    """
    enabled = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"-3", "--3way"}:
            enabled = True
        elif name == "--no-3way":
            enabled = False
    return enabled


_DIFF_VALUE_FLAGS = frozenset({
    "-U", "--unified", "-l", "--stat-width", "--stat-name-width", "--stat-graph-width",
    "--stat-count", "--src-prefix", "--dst-prefix", "--line-prefix", "--inter-hunk-context",
    "--output-indicator-new", "--output-indicator-old", "--output-indicator-context",
    "-I", "--ignore-matching-lines", "--diff-algorithm", "--anchored", "--word-diff-regex",
    "--color-moved-ws", "--ws-error-highlight", "-S", "-G", "-O", "--output",
    "--color", "--word-diff", "--submodule", "--ignore-submodules", "--abbrev",
    "--diff-filter", "--relative", "--dirstat", "--dirstat-by-file",
})


def _diff_reads_worktree(args: Sequence[str], cwd: Path) -> bool:
    """True when `git diff` compares the worktree and therefore runs clean.

    `--cached` and `--staged` do not. Two revision arguments do not. A path
    that exists in the worktree is not a revision, so `git diff a.txt b.txt`
    still reads the worktree.
    """
    revisions = 0
    cached = False
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            if name in {"--cached", "--staged"}:
                cached = True
            if name in _DIFF_VALUE_FLAGS and not eq:
                index += 2
                continue
            index += 1
            continue
        if _looks_like_revision(word, cwd):
            revisions += 1
        index += 1
    if cached:
        return False
    return revisions < 2


def _looks_like_revision(token: str, cwd: Path) -> bool:
    if token in {"HEAD", "@"} or token.startswith(("HEAD", "@{")):
        return True
    if re.fullmatch(r"[0-9a-fA-F]{4,64}", token):
        return True
    if any(mark in token for mark in ("~", "^", ":")) or ".." in token:
        return True
    path = cwd / token
    if path.exists():
        return False
    return "/" in token


def _read_tree_writes(args: Sequence[str]) -> bool:
    """`read-tree --reset -u` and `--prefix -u` check files out.

    `-m -u` and a bare `read-tree HEAD` do not run smudge. `-i` and `-n`
    turn the checkout back off.
    """
    update = False
    resetting = False
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"--reset"} or name.startswith("--prefix"):
            resetting = True
        if name in {"-n", "--dry-run", "-i"}:
            update = False
        elif name == "-u":
            update = True
    return update and resetting


def _sparse_checkout_writes(args: Sequence[str]) -> bool:
    """`sparse-checkout set` checks files out. `init`, `list`, and `disable` did not."""
    for word in args:
        if word == "--":
            break
        if word.startswith("-"):
            continue
        return word == "set"
    return False


def _filter_process(config: Dict[str, str], name: str) -> str:
    """The long-running process command, when one is configured for this filter."""
    return config.get(f"filter.{name}.process", "").strip()


def _worktree_checks_out(args: Sequence[str]) -> bool:
    """`git worktree add` populates the new tree unless `--no-checkout` wins.

    `worktree list` does not. `-n` is not a worktree flag.
    """
    from tiancode.tools.hidden_exec import _worktree_add_checks_out

    return _worktree_add_checks_out(args)


def _checkout_index_writes(args: Sequence[str]) -> bool:
    """True when `checkout-index` is asked to write a file.

    With no path, `-a`, or `--stdin` it does not. A later `--no-all` or
    `--no-stdin` turns that request back off.
    """
    all_files = False
    from_stdin = False
    paths = False
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            paths = paths or any(args[index + 1 :])
            break
        name, eq, _value = word.partition("=")
        if name in {"--prefix", "--stage"} and not eq:
            index += 2
            continue
        if word.startswith("-") and word != "-":
            if name in {"-a", "--all"} or (
                not word.startswith("--") and "a" in word[1:]
            ):
                all_files = True
            elif name == "--no-all":
                all_files = False
            elif name == "--stdin":
                from_stdin = True
            elif name == "--no-stdin":
                from_stdin = False
            index += 1
            continue
        paths = True
        index += 1
    return all_files or from_stdin or paths


_CLONE_TAKES_VALUE = frozenset({
    "--template", "--reference", "--reference-if-able",
    "--origin", "-o", "--branch", "-b", "--upload-pack", "-u",
    "--depth", "--shallow-since", "--shallow-exclude",
    "--jobs", "-j", "--separate-git-dir",
    "--config", "-c", "--server-option", "--filter", "--bundle-uri",
})


def _clone_checkout_and_config(
    args: Sequence[str],
) -> Tuple[bool, List[Tuple[str, str]], List[str]]:
    """Whether clone checks out, the `clone -c` pairs, and the positionals.

    `--bare` and `--mirror` never check out, even after `--checkout`.
    `-n` / `--no-checkout` and `--checkout` use the last one. `clone -c`
    is not `git -c`: it is written into the new repository and used for
    the checkout, unless a `git -c` for the same key overrides it.
    """
    from tiancode.tools.hidden_exec import _config_pair

    checkout = True
    bare = False
    configs: List[Tuple[str, str]] = []
    positionals: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            positionals.extend(args[index + 1 :])
            break
        name, eq, value = word.partition("=")
        if word.startswith("-") and word != "-":
            if name in {"-n", "--no-checkout"}:
                checkout = False
            elif name == "--checkout":
                checkout = True
            elif name in {"--bare", "--mirror"}:
                bare = True
            elif name in {"--no-bare", "--no-mirror"}:
                bare = False
            if name in {"-c", "--config"}:
                raw = value if eq else (args[index + 1] if index + 1 < len(args) else "")
                pair = _config_pair(raw) if raw else None
                if pair is not None:
                    configs.append(pair)
            takes = name in _CLONE_TAKES_VALUE and not eq
            index += 2 if takes and index + 1 < len(args) else 1
            continue
        positionals.append(word)
        index += 1
    return checkout and not bare, configs, positionals


def _clone_source_path(raw: str, cwd: Path) -> Optional[Path]:
    """A local clone source. URLs and `host:path` are not read from here."""
    text = raw.strip()
    if text.startswith("file://"):
        rest = text[len("file://") :]
        if rest.startswith("localhost/"):
            rest = "/" + rest[len("localhost/") :]
        if not rest.startswith("/"):
            return None
        return Path(rest)
    if "://" in text:
        return None
    if ":" in text and not text.startswith(("/", ".")):
        return None
    path = Path(os.path.expanduser(text))
    if not path.is_absolute():
        path = cwd / path
    return path


def _clone_filter_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Optional[str]:
    """Block a smudge or process filter that `git clone` would run while checking out.

    The source repository's own config is not used, and neither is the
    current repository's config. `git -c` overrides `clone -c`. `--bare`,
    `--mirror`, and a final `--no-checkout` do not check out. A source
    outside the workspace is not read.
    """
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import _git_args, _git_subcommand, effective_git_config

    if _git_subcommand(words) != "clone":
        return None
    checkout, inline, positionals = _clone_checkout_and_config(_git_args(words))
    if not checkout or not positionals:
        return None
    source = _clone_source_path(positionals[0], cwd)
    if source is None or source.is_symlink() or not _within(root, source) or not source.is_dir():
        return None
    config: Dict[str, str] = {}
    for key, value in inline:
        config[key] = value
    config.update(effective_git_config(words, assignments, None, parent))
    paths, error = _attribute_files(source, root)
    if error:
        return error
    selected = _attribute_drivers(paths)
    if isinstance(selected, str):
        return selected
    for kind, name in selected:
        if kind != "filter":
            continue
        process = _filter_process(config, name)
        command = process or config.get(f"filter.{name}.smudge", "").strip()
        if command and is_dangerous_command(command):
            return "git 的属性过滤器会执行高危命令，已拒绝执行"
    return None


def _attribute_files(cwd: Path, root: Path) -> Tuple[List[Path], Optional[str]]:
    git_dir, dir_error = _git_dir(cwd)
    if dir_error:
        return [], dir_error
    found: List[Path] = []
    if git_dir is not None:
        info = git_dir / "info" / "attributes"
        if info.exists() or info.is_symlink():
            found.append(info)
    seen = 0
    for dirpath, dirnames, filenames in os.walk(cwd):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        if ".gitattributes" not in filenames:
            continue
        found.append(Path(dirpath) / ".gitattributes")
        seen += 1
        if seen > _MAX_ATTR_FILES:
            return [], "git 属性文件过多，无法确认过滤器，已拒绝执行"
        if not _within(root, Path(dirpath)):
            return [], "git 属性文件越出工作区，已拒绝执行"
    return found, None


def _attribute_drivers(paths: Sequence[Path]) -> set | str:
    selected: set = set()
    for path in paths:
        text, error = _read_trusted(path)
        if error == "link":
            return "git 属性文件是符号链接，已拒绝执行"
        if error:
            return "git 属性文件无法作为普通文件读取，已拒绝执行"
        if text is None:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            for match in _ATTR_DRIVER.finditer(stripped):
                selected.add((match.group(1), match.group(2)))
    return selected


_OUTSIDE_GIT = "git 目录越出工作区，已拒绝执行"
_PROC_KEY = "receive.procreceiverefs"


def _locate_git(
    words: Sequence[str],
    assignments: Sequence[str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Tuple[Path, Optional[Path], Optional[str]]:
    """Work tree and git dir after `-C`, `--git-dir`, and `GIT_DIR`.

    An explicit directory outside the workspace is refused: the hooks there
    cannot be checked. A normal `git status` with no redirect is discovered
    by walking up from the work tree, and stops at the workspace root.
    """
    from tiancode.tools.hidden_exec import _GIT_GLOBAL_VALUES, _env_override

    directory = cwd
    index = 1
    git_dir_arg: Optional[str] = None
    work_tree_arg: Optional[str] = None
    while index < len(words):
        word = words[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name in {"--version", "--help", "-h"}:
            break
        if not (word.startswith("-") and word != "-"):
            break
        index += 1

        def taken(explicit: str) -> str:
            nonlocal index
            if eq:
                return explicit
            if index >= len(words):
                return ""
            token = words[index]
            index += 1
            return token

        if name == "-C":
            path = _resolve(directory, taken(value))
            if not _within(root, path):
                return cwd, None, _OUTSIDE_GIT
            directory = path
            continue
        if name == "--git-dir":
            git_dir_arg = taken(value)
            continue
        if name == "--work-tree":
            work_tree_arg = taken(value)
            continue
        if name in _GIT_GLOBAL_VALUES and not eq and index < len(words):
            index += 1
    if git_dir_arg is None:
        git_dir_arg = _env_override("GIT_DIR", assignments, parent)
    if work_tree_arg is None:
        work_tree_arg = _env_override("GIT_WORK_TREE", assignments, parent)
    base = directory
    work = directory
    if work_tree_arg is not None and work_tree_arg.strip():
        path = _resolve(base, work_tree_arg.strip())
        if not _within(root, path):
            return cwd, None, _OUTSIDE_GIT
        work = path
    if git_dir_arg is not None and git_dir_arg.strip():
        path = _resolve(base, git_dir_arg.strip())
        if not _within(root, path):
            return cwd, None, _OUTSIDE_GIT
        if path.is_symlink():
            return cwd, None, "git 目录是符号链接，已拒绝执行"
        return work, path, None
    found, error = _discover_git_dir(work, root)
    return work, found, error


def _discover_git_dir(start: Path, root: Path) -> Tuple[Optional[Path], Optional[str]]:
    current = start
    for _ in range(32):
        try:
            if not _within(root, current):
                return None, None
        except OSError:
            return None, None
        found, error = _git_dir(current)
        if error:
            return None, error
        if found is not None:
            if not _within(root, found):
                return None, _OUTSIDE_GIT
            return found, None
        try:
            if current.resolve() == root.resolve():
                return None, None
        except OSError:
            return None, None
        parent = current.parent
        if parent == current:
            return None, None
        current = parent
    return None, None


def _git_bool_env(value: Optional[str]) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _ambient_git_files(assignments: Sequence[str], parent: Dict[str, str]) -> List[Path]:
    """System, then XDG, then `~/.gitconfig`, in the order git reads them.

    `GIT_CONFIG_NOSYSTEM` skips the system file only when it is a git boolean.
    An empty `GIT_CONFIG_GLOBAL` or `/dev/null` replaces both global files
    with nothing. An empty `HOME` does not fall back to another home.
    """
    from tiancode.tools.hidden_exec import _env_override

    files: List[Path] = []
    if not _git_bool_env(_env_override("GIT_CONFIG_NOSYSTEM", assignments, parent)):
        system = _env_override("GIT_CONFIG_SYSTEM", assignments, parent)
        if system is not None and system.strip():
            files.append(Path(system.strip()))
        else:
            files.append(Path("/etc/gitconfig"))
    global_set = _env_override("GIT_CONFIG_GLOBAL", assignments, parent)
    if global_set is not None:
        text = global_set.strip()
        if text and text != "/dev/null":
            files.append(Path(text))
        return files
    xdg = _env_override("XDG_CONFIG_HOME", assignments, parent)
    home = _env_override("HOME", assignments, parent)
    if xdg is not None and xdg.strip():
        files.append(Path(xdg.strip()) / "git" / "config")
    elif home is not None and home.strip():
        files.append(Path(home.strip()) / ".config" / "git" / "config")
    if home is not None and home.strip():
        files.append(Path(home.strip()) / ".gitconfig")
    return files


def _git_layered_config(
    git_dir: Optional[Path],
    assignments: Sequence[str],
    parent: Dict[str, str],
) -> Tuple[Dict[str, str], List[str], Optional[str]]:
    """System, global, then this repository. A later layer replaces a key.

    An empty `credential.helper` in a later file clears helpers read so far.
    `receive.procReceiveRefs` is kept as a newline-joined list.
    """
    files = _ambient_git_files(assignments, parent)
    if git_dir is not None:
        files.append(git_dir / "config")
    config: Dict[str, str] = {}
    helpers: List[str] = []
    for path in files:
        if not path.exists() and not path.is_symlink():
            continue
        loaded, got, error, cleared = _load_git_config(
            path, depth=0, seen=set(), git_dir=git_dir
        )
        if error:
            return config, helpers, error
        config, helpers = _merge_git_layer(config, helpers, loaded, got, cleared)
    return config, helpers, None


def _merge_git_layer(
    base: Dict[str, str],
    helpers: List[str],
    loaded: Dict[str, str],
    got: List[str],
    cleared: bool,
) -> Tuple[Dict[str, str], List[str]]:
    merged = dict(base)
    proc = loaded.get(_PROC_KEY)
    for key, value in loaded.items():
        if key != _PROC_KEY:
            merged[key] = value
    if proc is not None:
        if proc == "":
            merged.pop(_PROC_KEY, None)
        else:
            previous = merged.get(_PROC_KEY, "")
            merged[_PROC_KEY] = f"{previous}\n{proc}" if previous else proc
    if cleared:
        helpers = list(got)
    else:
        helpers = list(helpers) + list(got)
    return merged, helpers


def _include_config(path: Path, git_dir: Optional[Path]) -> Tuple[Dict[str, str], Optional[str]]:
    loaded, _helpers, error, _cleared = _load_git_config(
        path, depth=0, seen=set(), git_dir=git_dir
    )
    return loaded, error


def _git_dir(cwd: Path) -> Tuple[Optional[Path], Optional[str]]:
    entry = cwd / ".git"
    if entry.is_symlink():
        return None, ".git 是符号链接，已拒绝执行"
    if entry.is_dir():
        return entry, None
    if not entry.is_file():
        return None, None
    text, error = _read_trusted(entry)
    if error or text is None:
        return None, ".git 无法作为普通文件读取，已拒绝执行"
    for line in text.splitlines():
        if line.startswith("gitdir:"):
            raw = line.split(":", 1)[1].strip()
            path = Path(raw)
            if not path.is_absolute():
                path = entry.parent / path
            if path.is_symlink() or not path.is_dir():
                return None, "gitdir 指向符号链接或不存在的目录，已拒绝执行"
            return path, None
    return None, None


def _load_git_config(
    path: Path,
    *,
    depth: int,
    seen: set,
    git_dir: Optional[Path] = None,
) -> Tuple[Dict[str, str], List[str], Optional[str], bool]:
    key = str(path)
    if key in seen or depth > 4 or len(seen) >= _MAX_INCLUDES:
        return {}, [], "git include 层数过多，无法确认配置，已拒绝执行", False
    if path.is_symlink():
        return {}, [], "git 配置是符号链接，已拒绝执行", False
    text, error = _read_trusted(path)
    if error:
        return {}, [], "git 配置无法作为普通文件读取，已拒绝执行", False
    if text is None:
        return {}, [], None, False
    seen.add(key)
    config, includes, helpers, conditional, cleared = _parse_git_config(text)
    base = path.parent
    branch = _checked_out_branch(git_dir) if git_dir is not None else None
    for condition, raw in conditional:
        if git_dir is not None and _includeif_matches(condition, git_dir, branch, base):
            includes.append(raw)
    for raw in includes:
        target = Path(os.path.expanduser(raw))
        if not target.is_absolute():
            target = base / target
        if not target.exists() and not target.is_symlink():
            continue
        nested, nested_helpers, nested_error, nested_cleared = _load_git_config(
            target, depth=depth + 1, seen=seen, git_dir=git_dir
        )
        if nested_error:
            return config, helpers, nested_error, cleared
        nested_proc = nested.get(_PROC_KEY, "")
        parent_proc = config.get(_PROC_KEY) if _PROC_KEY in config else None
        merged = dict(nested)
        merged.update(config)
        if parent_proc == "":
            merged.pop(_PROC_KEY, None)
        elif parent_proc and nested_proc:
            merged[_PROC_KEY] = nested_proc + "\n" + parent_proc
        config = merged
        helpers = nested_helpers + helpers
        cleared = cleared or nested_cleared
    return config, helpers, None, cleared


def _parse_git_config(
    text: str,
) -> Tuple[Dict[str, str], List[str], List[str], List[Tuple[str, str]], bool]:
    config: Dict[str, str] = {}
    includes: List[str] = []
    helpers: List[str] = []
    conditional: List[Tuple[str, str]] = []
    cleared = False
    section = ""
    include_condition = ""
    for line in _logical_lines(text):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        header = _SECTION.match(stripped)
        if header:
            name = header.group(1).lower()
            sub = header.group(2)
            if name == "includeif":
                section = "includeif"
                include_condition = sub or ""
            else:
                section = f"{name}.{sub.lower()}" if sub else name
                include_condition = ""
            continue
        if "=" not in stripped or not section:
            continue
        key, raw_value = stripped.split("=", 1)
        key = key.strip().lower()
        value = _git_value(raw_value)
        if section == "includeif" and key == "path":
            conditional.append((include_condition, value))
            continue
        full = f"{section}.{key}"
        if section == "include" and key == "path":
            includes.append(value)
            continue
        if full == "credential.helper":
            # An empty value clears helpers already seen in this file.
            # Git runs every remaining `!` helper, not only the last one.
            if value == "":
                helpers = []
                cleared = True
            else:
                helpers.append(value)
        if full == _PROC_KEY:
            if value == "":
                config[full] = ""
            else:
                previous = config.get(full, "")
                config[full] = f"{previous}\n{value}" if previous else value
            continue
        config[full] = value
    return config, includes, helpers, conditional, cleared


def _logical_lines(text: str) -> List[str]:
    lines: List[str] = []
    pending = ""
    for line in text.splitlines():
        if pending:
            line = pending + line.lstrip()
            pending = ""
        if line.endswith("\\"):
            pending = line[:-1]
            continue
        lines.append(line)
    if pending:
        lines.append(pending)
    return lines


def _git_value(raw: str) -> str:
    text = raw.strip()
    # `"" in "'\""` is true: an empty value is not a quoted string.
    if text and text[0] in "'\"":
        quote = text[0]
        end = text.find(quote, 1)
        if end > 0:
            return text[1:end]
    for mark in (" #", " ;", "\t#", "\t;"):
        at = text.find(mark)
        if at >= 0:
            text = text[:at]
    return text.strip()


def _checked_out_branch(git_dir: Path) -> Optional[str]:
    """Branch name from `HEAD`, or None when detached or unreadable.

    `onbranch:` does not match a detached HEAD, including `onbranch:**`.
    """
    text, error = _read_trusted(git_dir / "HEAD")
    if error or not text:
        return None
    line = text.splitlines()[0].strip() if text.splitlines() else ""
    prefix = "ref: refs/heads/"
    if line.startswith(prefix) and line[len(prefix) :].strip():
        return line[len(prefix) :].strip()
    return None


def _includeif_matches(
    condition: str, git_dir: Path, branch: Optional[str], config_dir: Path
) -> bool:
    """True when this includeIf condition matches the way git 2.43 did.

    `gitdir:**`, `gitdir:.git`, `gitdir:<absolute>`, and `onbranch:main`
    matched. `gitdir:<dir>/` and `gitdir:<dir>/**` did not match the directory
    itself. `onbranch:` did not match a detached HEAD. `hasconfig:` is not
    evaluated here.
    """
    text = condition.strip()
    lowered = text.lower()
    if lowered.startswith("gitdir/i:"):
        return _gitdir_pattern_matches(text.split(":", 1)[1], git_dir, config_dir, fold=True)
    if lowered.startswith("gitdir:"):
        return _gitdir_pattern_matches(text.split(":", 1)[1], git_dir, config_dir, fold=False)
    if lowered.startswith("onbranch:"):
        if branch is None:
            return False
        return _wildmatch(text.split(":", 1)[1], branch, fold=False)
    return False


def _gitdir_pattern_matches(pattern: str, git_dir: Path, config_dir: Path, *, fold: bool) -> bool:
    prepared = pattern.strip()
    if prepared.startswith("~/"):
        prepared = str(Path.home()) + prepared[1:]
    elif prepared.startswith("./"):
        prepared = str(config_dir) + prepared[1:]
    elif not prepared.startswith("/"):
        prepared = "**/" + prepared
    if prepared.endswith("/"):
        prepared += "**"
    try:
        target = str(git_dir.resolve())
    except OSError:
        target = str(git_dir)
    return _wildmatch(prepared, target, fold=fold)


def _wildmatch(pattern: str, text: str, *, fold: bool) -> bool:
    """Git-style glob: `*` does not cross `/`, `**` does, `?` is one character."""
    if fold:
        pattern = pattern.lower()
        text = text.lower()
    memo: Dict[Tuple[int, int], bool] = {}

    def rec(index: int, cursor: int) -> bool:
        key = (index, cursor)
        if key in memo:
            return memo[key]
        if index == len(pattern):
            ok = cursor == len(text)
        elif pattern.startswith("**", index):
            ok = False
            nxt = index + 2
            end = cursor
            while True:
                if rec(nxt, end):
                    ok = True
                    break
                if end >= len(text):
                    break
                end += 1
        elif pattern[index] == "*":
            ok = False
            end = cursor
            while True:
                if rec(index + 1, end):
                    ok = True
                    break
                if end >= len(text) or text[end] == "/":
                    break
                end += 1
        elif pattern[index] == "?":
            ok = cursor < len(text) and text[cursor] != "/" and rec(index + 1, cursor + 1)
        else:
            ok = (
                cursor < len(text)
                and pattern[index] == text[cursor]
                and rec(index + 1, cursor + 1)
            )
        memo[key] = ok
        return ok

    return rec(0, 0)


def _clone_template_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    file_config: Dict[str, str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Optional[str]:
    """Block a template `post-checkout` hook that `git clone` will run.

    `git init --template` copies the hook and does not run it. `--bare` and
    `--no-checkout` do not either. A template outside the workspace is not read.
    `--template` replaces `init.templateDir`.
    """
    from tiancode.tools.hidden_exec import _git_args, _git_subcommand, effective_git_config

    if _git_subcommand(words) != "clone":
        return None
    args = _git_args(words)
    checkout, _configs, _positionals = _clone_checkout_and_config(args)
    if not checkout:
        return None
    template = ""
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name == "--template":
            template = value if eq else (args[index + 1] if index + 1 < len(args) else "")
        index += 1
    if not template:
        config = effective_git_config(words, assignments, file_config, parent)
        template = config.get("init.templatedir", "").strip()
    if not template:
        return None
    path = _resolve(cwd, template)
    if path.is_symlink():
        return "clone 模板是符号链接，已拒绝执行"
    if not _within(root, path):
        return None
    return _one_hook_reason(path / "hooks" / "post-checkout", "post-checkout")


_PUSH_VALUE_FLAGS = frozenset({"-o", "--push-option"})


def _push_remote_and_refspecs(args: Sequence[str]) -> Tuple[str, List[str]]:
    """The remote this push names, and the refspecs after it."""
    remote = ""
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            rest = list(args[index + 1 :])
            if not remote:
                remote = rest[0] if rest else ""
                return remote, rest[1:]
            return remote, rest
        name, eq, value = word.partition("=")
        if name == "--repo":
            remote = value if eq else (args[index + 1] if index + 1 < len(args) else "")
            start = index + 1 if eq else index + 2
            return remote, _positionals(args[start:], _PUSH_VALUE_FLAGS)
        if word.startswith("-") and word != "-":
            index += 2 if name in _PUSH_VALUE_FLAGS and not eq and index + 1 < len(args) else 1
            continue
        remote = word
        return remote, _positionals(args[index + 1 :], _PUSH_VALUE_FLAGS)
    return remote, []


def _push_receive_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    file_config: Dict[str, str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Optional[str]:
    """Block receive hooks in a local repository this push will update.

    `pre-push` in the source repository is handled with the other source hooks.
    A URL, a path outside the workspace, and `--dry-run` are not read.
    """
    from tiancode.tools.hidden_exec import RECEIVE_HOOKS, _git_args, _git_subcommand

    if _git_subcommand(words) != "push":
        return None
    args = _git_args(words)
    if any(word.split("=", 1)[0] in {"-n", "--dry-run"} for word in args):
        return None
    remote, refspecs = _push_remote_and_refspecs(args)
    config = _merged_git_config(words, file_config, assignments, parent)
    target = _push_local_repo(remote, config, cwd)
    if target is None:
        return None
    if target.is_symlink() or not _within(root, target):
        return None
    hooks = _receive_hooks_directory(target)
    if hooks is None:
        return None
    if hooks.is_symlink():
        return "推送目标的钩子目录是符号链接，已拒绝执行"
    if not _within(root, hooks):
        return None
    for name in RECEIVE_HOOKS:
        reason = _one_hook_reason(hooks / name, name)
        if reason:
            return reason
    return _proc_receive_reason(target, refspecs, root, assignments, parent)


def _push_local_repo(remote: str, config: Dict[str, str], cwd: Path) -> Optional[Path]:
    """The local directory a push updates, when that directory is named here.

    A configured remote name uses its URL. An existing path is the repository.
    A refspec such as `main` or `HEAD:main` uses the upstream remote, then origin.
    `host:path` and `https://` are not local repositories.
    """
    token = remote.strip()
    if _scp_like(token):
        return None
    if token and _config_remote_url(config, token):
        return _local_git_path(_config_remote_url(config, token), cwd)
    if token and "://" in token:
        return _local_git_path(token, cwd)
    if token and not _looks_like_refspec(token):
        path = _local_git_path(token, cwd)
        if path is not None and path.exists():
            return path
    name = _upstream_remote(config, cwd) or "origin"
    url = _config_remote_url(config, name)
    if not url:
        return None
    return _local_git_path(url, cwd)


def _scp_like(token: str) -> bool:
    """`git@host:path` and `github.com:user/repo` are SSH URLs, not refspecs."""
    if not token or "://" in token or ":" not in token:
        return False
    left = token.split(":", 1)[0]
    return "@" in left or "." in left


def _config_remote_url(config: Dict[str, str], name: str) -> str:
    return config.get(f"remote.{name.lower()}.url", "").strip()


def _pack_hook_reason(
    words: Sequence[str],
    config: Dict[str, str],
    ambient: Dict[str, str],
    work: Path,
) -> Optional[str]:
    """Refuse a dangerous global `uploadpack.packObjectsHook` on a local upload-pack.

    Git ignores this key in the repository being fetched. A client `git -c`
    is not the protected config either. The hook is the system and global
    files only. A plain local clone, `--local`, `--shared`, and `ls-remote`
    do not start upload-pack. `file://`, `clone --no-local`, and fetch or
    pull of a local path do. The last of `--local` and `--no-local` wins.
    """
    from tiancode.tools.execution import is_dangerous_command

    hook = ambient.get("uploadpack.packobjectshook", "").strip()
    if not hook or not is_dangerous_command(hook):
        return None
    if _serves_local_upload_pack(words, config, work):
        return "git 的包钩子会执行高危命令，已拒绝执行"
    return None


def _serves_local_upload_pack(
    words: Sequence[str], config: Dict[str, str], work: Path
) -> bool:
    from tiancode.tools.hidden_exec import (
        _flag_present,
        _git_args,
        _git_subcommand,
        _local_transport,
        _repository_and_override,
    )

    sub = _git_subcommand(words)
    args = _git_args(words)
    if sub == "clone":
        return _clone_uses_upload_pack(args)
    if sub not in {"fetch", "pull"}:
        return False
    if sub == "fetch" and _flag_present(args, frozenset({"--all"})):
        urls = [
            value.strip()
            for key, value in config.items()
            if key.startswith("remote.") and key.endswith(".url") and value.strip()
        ]
        return any(_local_transport(url) for url in urls)
    remote, explicit, _override = _repository_and_override(args, sub)
    if explicit:
        return _local_transport(explicit)
    name = remote or _upstream_remote(config, work) or "origin"
    url = _config_remote_url(config, name)
    return bool(url) and _local_transport(url)


def _clone_uses_upload_pack(args: Sequence[str]) -> bool:
    """True when clone of a local path goes through upload-pack.

    `file://` always does. A path does only with `--no-local`, and only when
    that flag is later than `--local` or `--shared`.
    """
    from tiancode.tools.hidden_exec import _local_transport

    _checkout, _configs, positionals = _clone_checkout_and_config(args)
    if not positionals:
        return False
    url = positionals[0].strip()
    if url.lower().startswith("file://"):
        return True
    if not _local_transport(url):
        return False
    mode = ""
    for word in args:
        if word == "--":
            break
        name = word.split("=", 1)[0]
        if name in {"--local", "--shared", "-l", "-s"}:
            mode = "copy"
        elif name == "--no-local":
            mode = "protocol"
    return mode == "protocol"


def _looks_like_refspec(token: str) -> bool:
    return ":" in token and "://" not in token and not token.startswith((".", "/"))


def _upstream_remote(config: Dict[str, str], cwd: Path) -> str:
    git_dir, error = _git_dir(cwd)
    if error or git_dir is None:
        return ""
    head, read_error = _read_trusted(git_dir / "HEAD")
    if read_error or not head or not head.startswith("ref: refs/heads/"):
        return ""
    branch = head.split("refs/heads/", 1)[1].strip()
    return config.get(f"branch.{branch.lower()}.remote", "").strip()


def _local_git_path(raw: str, cwd: Path) -> Optional[Path]:
    text = raw.strip()
    if not text or "://" in text and not text.startswith("file://"):
        return None
    if text.startswith("file://"):
        source = _clone_source_path(text, cwd)
        return source
    if _looks_like_refspec(text):
        return None
    return _resolve(cwd, text)


def _receive_hooks_directory(path: Path) -> Optional[Path]:
    if not path.is_dir():
        return None
    git_entry = path / ".git"
    if git_entry.is_dir() or git_entry.is_file():
        git_dir, error = _git_dir(path)
        if error or git_dir is None:
            return None
        return git_dir / "hooks"
    if (path / "HEAD").is_file() and (path / "objects").is_dir():
        return path / "hooks"
    return None


def _alternate_refs_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    file_config: Dict[str, str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Optional[str]:
    """Block `core.alternateRefsCommand` when this command would run it.

    The value is a shell command. `rev-list --alternate-refs`, `fetch`,
    `pull`, `fetch-pack`, and `remote update` run it only when
    `objects/info/alternates` names another repository. `push` and
    `receive-pack` run it on the receiving repository because the quarantine
    directory is itself an alternate, so no alternates file is required.
    A fast-forward and a new branch both run it. `--dry-run`, an
    already-up-to-date push, a delete, and `push` with no upstream do not.
    `clone` does not. The client's `-c` does not change the receiving
    repository. Shallow and grafted alternates run on Git 2.43; a newer git
    skips them, and this check does not, so the rule does not depend on the
    installed version.
    """
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import (
        _flag_present,
        _git_args,
        _git_subcommand,
        effective_git_config,
    )

    sub = _git_subcommand(words)
    if sub == "push":
        return _push_alternate_reason(words, assignments, file_config, parent, cwd, root)
    config = effective_git_config(words, assignments, file_config, parent)
    command = config.get("core.alternaterefscommand", "").strip()
    if not command or not is_dangerous_command(command):
        return None
    if sub == "receive-pack":
        return _ALT_MESSAGE
    if not _reads_user_alternates(words, config):
        return None
    git_dir, dir_error = _git_dir(cwd)
    if dir_error:
        return dir_error
    if git_dir is None:
        return None
    status = _user_alternate_status(git_dir)
    if status == "yes":
        return _ALT_MESSAGE
    if status == "symlink":
        return "objects/info/alternates 是符号链接，已拒绝执行"
    if status == "unreadable":
        return "objects/info/alternates 无法作为普通文件读取，已拒绝执行"
    return None


def _reads_user_alternates(words: Sequence[str], config: Dict[str, str]) -> bool:
    from tiancode.tools.hidden_exec import _flag_present, _git_args, _git_subcommand

    sub = _git_subcommand(words)
    if sub in _ALT_FETCH:
        return True
    if sub == "rev-list":
        return _flag_present(_git_args(words), frozenset({"--alternate-refs"}))
    if sub == "remote":
        return _remote_update_fetches(words, config)
    return False


def _remote_update_fetches(words: Sequence[str], config: Dict[str, str]) -> bool:
    """`git remote update` fetches only remotes that are actually configured."""
    from tiancode.tools.hidden_exec import _git_args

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
            action = word
            seen = True
        else:
            names.append(word)
        index += 1
    if action != "update":
        return False
    if names:
        return any(config.get(f"remote.{name.lower()}.url", "").strip() for name in names)
    return any(
        key.startswith("remote.") and key.endswith(".url") and value.strip()
        for key, value in config.items()
    )


def _push_alternate_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    file_config: Dict[str, str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import _flag_present, _git_args, effective_git_config

    args = _git_args(words)
    if any(word.split("=", 1)[0] in {"-n", "--dry-run"} for word in args):
        return None
    # A delete does not talk to receive-pack. `--all` beside it still might.
    if _flag_present(args, _PUSH_DELETE_FLAGS) and not _flag_present(args, _PUSH_SEND_FLAGS):
        return None
    source_config = effective_git_config(words, assignments, file_config, parent)
    remote, _refspecs = _push_remote_and_refspecs(args)
    target = _push_local_repo(remote, source_config, cwd)
    if target is None or target.is_symlink() or not _within(root, target):
        return None
    git_dir, dir_error = _repository_git_dir(target)
    if dir_error:
        return dir_error
    if git_dir is None:
        return None
    common = _common_git_dir(git_dir)
    loaded, _helpers, include_error, _cleared = _load_git_config(
        common / "config", depth=0, seen=set()
    )
    if include_error:
        return include_error
    command = loaded.get("core.alternaterefscommand", "").strip()
    if not command or not is_dangerous_command(command):
        return None
    source_git, source_error = _git_dir(cwd)
    if source_error or source_git is None:
        return _ALT_MESSAGE
    if _push_may_receive(args, source_git, common, source_config):
        return _ALT_MESSAGE
    return None


def _repository_git_dir(path: Path) -> Tuple[Optional[Path], Optional[str]]:
    """Git directory of a push target. A bare repository is its own git dir."""
    if path.is_symlink():
        return None, "推送目标是符号链接，已拒绝执行"
    entry = path / ".git"
    if entry.exists() or entry.is_symlink():
        return _git_dir(path)
    head = path / "HEAD"
    if head.is_symlink():
        return None, "推送目标的 HEAD 是符号链接，已拒绝执行"
    if head.is_file() and (path / "objects").is_dir():
        return path, None
    return None, None


def _push_may_receive(
    args: Sequence[str],
    source: Path,
    dest: Path,
    config: Dict[str, str],
) -> bool:
    """True when this push can hand a pack to receive-pack.

    Deletes were proved not to. An up-to-date ref was proved not to. A
    missing upstream makes `git push` fail before it talks to the remote.
    """
    from tiancode.tools.hidden_exec import _flag_present

    if _flag_present(args, _PUSH_SEND_FLAGS):
        return True
    remote, refspecs = _push_remote_and_refspecs(args)
    if not refspecs:
        return _default_push_may_receive(source, dest, config, remote)
    return any(_refspec_may_receive(spec, source, dest) for spec in refspecs)


def _configured_remote_names(config: Dict[str, str]) -> set:
    names = set()
    for key, value in config.items():
        if key.startswith("remote.") and key.endswith(".url") and value.strip():
            name = key[len("remote.") : -len(".url")]
            if name:
                names.add(name)
    return names


def _central_remote_name(config: Dict[str, str], upstream: str) -> str:
    """The remote `simple` treats as the centralized one.

    Pushing that name with no upstream errors before git connects. A path,
    or any other name, is a triangular push once some remote is configured.
    With no remotes at all, a raw path errors too.
    """
    if upstream:
        return upstream
    if "origin" in _configured_remote_names(config):
        return "origin"
    names = _configured_remote_names(config)
    if len(names) == 1:
        return next(iter(names))
    return ""


def _default_push_may_receive(
    source: Path,
    dest: Path,
    config: Dict[str, str],
    remote_arg: str,
) -> bool:
    """Whether `git push` with no refspec can update the destination.

    `nothing` never pushes. `current` pushes this branch. `simple` with no
    upstream does not push to its central remote, and does not push a raw
    path when the source has no remotes. A path is pushed as the current
    branch once any remote exists. Pushing the upstream's own name uses that
    upstream and stops when the branch names differ. `upstream` elsewhere
    may still push. Tips that differ are treated as a possible update: a
    rejected non-fast-forward was proved not to run the command, but telling
    it from a fast-forward would mean walking history.
    """
    branch = _head_branch(source)
    if not branch:
        return True
    default = config.get("push.default", "simple").strip().lower() or "simple"
    if default == "nothing":
        return False
    same = f"refs/heads/{branch}"
    if default == "current":
        return _tips_differ(source, dest, same)
    upstream = config.get(f"branch.{branch.lower()}.remote", "").strip()
    merge = config.get(f"branch.{branch.lower()}.merge", "").strip()
    has_upstream = bool(upstream and merge)
    if default not in {"simple", "upstream"}:
        return True
    if not remote_arg:
        if not has_upstream:
            return False
        return _upstream_push_may_receive(source, dest, branch, merge, default)
    central = _central_remote_name(config, upstream)
    if default == "simple" and remote_arg == central and remote_arg != upstream:
        return False
    if has_upstream and remote_arg == upstream:
        return _upstream_push_may_receive(source, dest, branch, merge, default)
    if default == "upstream":
        return True
    if not _configured_remote_names(config):
        return False
    return _tips_differ(source, dest, same)


def _upstream_push_may_receive(
    source: Path,
    dest: Path,
    branch: str,
    merge: str,
    default: str,
) -> bool:
    merge_ref = merge if merge.startswith("refs/") else f"refs/heads/{merge}"
    if default == "simple":
        tracked = merge_ref.removeprefix("refs/heads/")
        if not merge_ref.startswith("refs/heads/") or tracked != branch:
            return False
    return _tips_differ(source, dest, merge_ref)


def _tips_differ(source: Path, dest: Path, ref: str) -> bool:
    src = _ref_sha(source, "HEAD")
    dst = _ref_sha(dest, ref)
    return not (src and dst and src == dst)


def _refspec_may_receive(spec: str, source: Path, dest: Path) -> bool:
    text = spec.strip()
    if text.startswith("+"):
        text = text[1:]
    if not text:
        return True
    src, sep, dst = text.partition(":")
    if sep and not src.strip():
        return False
    src_sha, full = _resolve_pushed_ref(source, src.strip())
    if not src_sha or not full:
        return True
    target = dst.strip() if sep else full
    dest_sha = _resolve_dest_ref(dest, target)
    if not dest_sha:
        return True
    return dest_sha != src_sha


def _resolve_pushed_ref(git_dir: Path, name: str) -> Tuple[Optional[str], str]:
    if name == "HEAD":
        branch = _head_branch(git_dir)
        return _ref_sha(git_dir, "HEAD"), (f"refs/heads/{branch}" if branch else "")
    if name.startswith("refs/"):
        return _ref_sha(git_dir, name), name
    for prefix in ("refs/heads/", "refs/tags/"):
        full = prefix + name
        sha = _ref_sha(git_dir, full)
        if sha:
            return sha, full
    return None, ""


def _resolve_dest_ref(git_dir: Path, name: str) -> Optional[str]:
    if not name:
        return None
    if name.startswith("refs/"):
        return _ref_sha(git_dir, name)
    for prefix in ("refs/heads/", "refs/tags/"):
        sha = _ref_sha(git_dir, prefix + name)
        if sha:
            return sha
    return None


def _head_branch(git_dir: Path) -> str:
    text, error = _read_trusted(git_dir / "HEAD")
    if error or not text:
        return ""
    line = text.strip()
    prefix = "ref: refs/heads/"
    if line.startswith(prefix):
        return line[len(prefix) :].strip()
    return ""


def _ref_sha(git_dir: Path, ref: str) -> Optional[str]:
    return _follow_ref(git_dir, _common_git_dir(git_dir), ref, 0)


def _follow_ref(git_dir: Path, common: Path, ref: str, depth: int) -> Optional[str]:
    if depth > 8 or not ref:
        return None
    base = git_dir if ref == "HEAD" else common
    text, error = _read_trusted(base / ref)
    if error:
        return None
    if text and text.strip():
        line = text.strip().splitlines()[0].strip()
        if line.startswith("ref:"):
            return _follow_ref(git_dir, common, line.split(":", 1)[1].strip(), depth + 1)
        token = line.split()[0]
        if _SHA.fullmatch(token):
            return token.lower()
    packed, packed_error = _read_trusted(common / "packed-refs")
    if packed_error or not packed:
        return None
    for line in packed.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("^"):
            continue
        parts = stripped.split()
        if len(parts) >= 2 and parts[1] == ref and _SHA.fullmatch(parts[0]):
            return parts[0].lower()
    return None


def _common_git_dir(git_dir: Path) -> Path:
    text, error = _read_trusted(git_dir / "commondir")
    if error or not text or not text.strip():
        return git_dir
    path = Path(text.strip())
    if not path.is_absolute():
        path = git_dir / path
    try:
        resolved = path.resolve()
    except OSError:
        return git_dir
    return resolved if resolved.is_dir() else git_dir


def _user_alternate_status(git_dir: Path) -> str:
    """`yes` when an alternates line is another repository git will ask.

    Relative paths are relative to the objects directory. A quoted line is
    one path. The repository's own objects directory does not count, and a
    path must end in `objects` with a sibling `refs` directory.
    """
    common = _common_git_dir(git_dir)
    objects = common / "objects"
    alt = objects / "info" / "alternates"
    if alt.is_symlink():
        return "symlink"
    text, error = _read_trusted(alt)
    if error == "link":
        return "symlink"
    if error:
        return "unreadable"
    if not text:
        return "no"
    try:
        own = objects.resolve()
    except OSError:
        own = objects
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            raw = raw[1:-1]
        path = Path(raw)
        if not path.is_absolute():
            path = objects / path
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if not resolved.is_dir() or resolved.name != "objects":
            continue
        if resolved == own:
            continue
        if (resolved.parent / "refs").is_dir():
            return "yes"
    return "no"


def _merged_git_config(
    words: Sequence[str],
    file_config: Dict[str, str],
    assignments: Sequence[str],
    parent: Dict[str, str],
) -> Dict[str, str]:
    from tiancode.tools.hidden_exec import _inline_git_config, _slots_from_env

    env = dict(parent)
    for word in assignments:
        name, sep, value = word.partition("=")
        if sep and name.startswith("GIT_CONFIG_"):
            env[name] = value.strip("'\"")
    config = dict(file_config)
    config.update(_slots_from_env(env))
    config.update(_inline_git_config(words))
    return config


def _one_hook_reason(path: Path, name: str) -> Optional[str]:
    """Why this one hook file must not run, or None when it is absent or safe."""
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink():
        return f"git 钩子 {name} 是符号链接，已拒绝执行"
    from tiancode.core.path_safety import is_shared_hardlink

    if is_shared_hardlink(path):
        return f"git 钩子 {name} 是硬链接，已拒绝执行"
    if not _executable(path):
        return None
    text, read_error = _read_trusted(path)
    if read_error or text is None:
        return f"git 钩子 {name} 无法作为普通文件读取，已拒绝执行"
    if _text_runs_danger(text):
        return f"git 钩子 {name} 含高危命令，已拒绝执行"
    return None


def _push_destinations(refspecs: Sequence[str]) -> List[str]:
    """Destination refs a push would update. A bare branch is `refs/heads/`."""
    found: List[str] = []
    for spec in refspecs:
        token = spec[1:] if spec.startswith("+") else spec
        if ":" in token:
            dest = token.split(":", 1)[1]
        elif token.startswith("refs/"):
            dest = token
        elif token and token != "HEAD" and "://" not in token:
            dest = f"refs/heads/{token}"
        else:
            continue
        if dest:
            found.append(dest)
    return found


def _proc_receive_reason(
    target: Path,
    refspecs: Sequence[str],
    root: Path,
    assignments: Sequence[str],
    parent: Dict[str, str],
) -> Optional[str]:
    """`proc-receive` runs only when a pushed dest ref matches the prefix.

    The prefix is configured on the receiving repository. A push of
    `HEAD:main` does not match `refs/for/`. No refspec does not run it.
    """
    if not refspecs:
        return None
    git_dir, dir_error = _repository_git_dir(target)
    if dir_error:
        return dir_error
    loaded, _helpers, error = _git_layered_config(git_dir, assignments, parent)
    if error:
        return error
    prefixes = [item.strip() for item in loaded.get(_PROC_KEY, "").splitlines() if item.strip()]
    if not prefixes:
        return None
    destinations = _push_destinations(refspecs)
    if not any(dest.startswith(prefix) for dest in destinations for prefix in prefixes):
        return None
    hooks = _receive_hooks_directory(target)
    if hooks is None or hooks.is_symlink() or not _within(root, hooks):
        return None
    return _one_hook_reason(hooks / "proc-receive", "proc-receive")


def _hook_reason(
    words: Sequence[str],
    cwd: Path,
    root: Path,
    file_config: Dict[str, str],
    assignments: Sequence[str],
    parent: Dict[str, str],
    git_dir: Optional[Path] = None,
) -> Optional[str]:
    from tiancode.tools.hidden_exec import source_hook_names

    config = _merged_git_config(words, file_config, assignments, parent)
    names = source_hook_names(words, config)
    if not names:
        return None
    directory, error = _hooks_directory(
        config.get("core.hookspath", ""), cwd, root, git_dir=git_dir
    )
    if error:
        return error
    if directory is None:
        return None
    for name in names:
        reason = _one_hook_reason(directory / name, name)
        if reason:
            return reason
    return None


def _hooks_directory(
    hooks_path: str,
    cwd: Path,
    root: Path,
    git_dir: Optional[Path] = None,
) -> Tuple[Optional[Path], Optional[str]]:
    if git_dir is None:
        git_dir, dir_error = _git_dir(cwd)
        if not hooks_path and dir_error:
            return None, dir_error
    if not hooks_path:
        if git_dir is None:
            return None, None
        return git_dir / "hooks", None
    path = Path(os.path.expanduser(hooks_path))
    if not path.is_absolute():
        path = cwd / path
    if path.is_symlink():
        return None, "core.hooksPath 是符号链接，已拒绝执行"
    if not _within(root, path):
        return None, "core.hooksPath 越出工作区，已拒绝执行"
    return path, None


_STASH_VALUE = frozenset({"-m", "--message", "--pathspec-from-file"})
_SUBMODULE_PATH = re.compile(r"^\s*path\s*=\s*(.+?)\s*$")


def _stash_action(args: Sequence[str]) -> str:
    """The stash subcommand. A bare `git stash` is `push`, which runs clean."""
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            rest = args[index + 1 :]
            return rest[0] if rest else "push"
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            if name in _STASH_VALUE and not eq:
                index += 2
                continue
            index += 1
            continue
        return word
    return "push"


def _submodule_foreach_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """The shell `git submodule foreach` runs in each checked-out submodule.

    With no checked-out submodule the command does not run. A deinitialized
    path listed in `.gitmodules` does not count.
    """
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import _git_args, _git_subcommand, _plain

    if _git_subcommand(words) != "submodule":
        return None
    args = [_plain(word) for word in _git_args(words)]
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            return None
        if word == "foreach":
            index += 1
            break
        if word.startswith("-"):
            index += 1
            continue
        return None
    else:
        return None
    while index < len(args) and args[index].split("=", 1)[0] in {"--recursive", "--quiet", "-q"}:
        index += 1
    command = " ".join(args[index:]).strip()
    if not command or not is_dangerous_command(command):
        return None
    modules = cwd / ".gitmodules"
    if modules.is_symlink():
        return "git 子模块配置是符号链接，已拒绝执行"
    if not modules.is_file():
        return None
    text, error = _read_trusted(modules)
    if error or text is None:
        return "git 子模块配置无法作为普通文件读取，已拒绝执行"
    for line in text.splitlines():
        match = _SUBMODULE_PATH.match(line)
        if match is None:
            continue
        raw = match.group(1).strip().strip('"').strip("'")
        if not raw:
            continue
        path = _resolve(cwd, raw)
        if path.is_symlink() or not _within(root, path):
            return "git 子模块路径越出工作区或是符号链接，已拒绝执行"
        git_entry = path / ".git"
        if git_entry.exists() or git_entry.is_symlink():
            return "git submodule foreach 会执行高危命令，已拒绝执行"
    return None


def _goenv_path(
    assignments: Sequence[str], cwd: Path, parent: Dict[str, str]
) -> Tuple[Optional[Path], Optional[str]]:
    """The Go env file, or `(None, None)` when go will not read one.

    `GOENV=off` skips the file. The default path is `$XDG_CONFIG_HOME/go/env`
    or `$HOME/.config/go/env`, using the command's own `HOME`.
    """
    from tiancode.tools.hidden_exec import _env_override

    location = _env_override("GOENV", assignments, parent)
    if location == "off":
        return None, None
    if location:
        return _resolve(cwd, location), None
    xdg = _env_override("XDG_CONFIG_HOME", assignments, parent)
    if xdg:
        return _resolve(cwd, xdg) / "go" / "env", None
    home = _env_override("HOME", assignments, parent)
    if not home:
        return None, None
    home_path = Path(home)
    if not home_path.is_absolute():
        home_path = cwd / home_path
    return home_path / ".config" / "go" / "env", None


def _goenv_table(
    assignments: Sequence[str], cwd: Path, parent: Dict[str, str]
) -> Tuple[Dict[str, str], Optional[str]]:
    """Keys in the Go env file. An unreadable file is refused."""
    path, error = _goenv_path(assignments, cwd, parent)
    if error or path is None:
        return {}, error
    text, read_error = _read_trusted(path)
    if read_error == "link":
        return {}, "Go 环境文件是符号链接，已拒绝执行"
    if read_error:
        return {}, "Go 环境文件无法作为普通文件读取，已拒绝执行"
    found: Dict[str, str] = {}
    if not text:
        return found, None
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key:
            found[key] = value
    return found, None


def _goenv_goflags(
    assignments: Sequence[str],
    cwd: Path,
    parent: Dict[str, str],
) -> Tuple[Dict[str, str], List[str], Optional[str]]:
    """Parent env and assignments after the Go env file supplies `GOFLAGS`.

    A non-empty `GOFLAGS` in the command or the parent replaces the file.
    An empty one does not: go treats it as unset and still reads the file.
    `go version` never reaches this function.
    """
    from tiancode.tools.hidden_exec import _env_override

    merged = dict(parent)
    kept = list(assignments)
    supplied = _env_override("GOFLAGS", assignments, parent)
    if supplied:
        return merged, kept, None
    table, error = _goenv_table(assignments, cwd, parent)
    if error:
        return merged, kept, error
    flags = table.get("GOFLAGS", "")
    if not flags:
        return merged, kept, None
    # An empty assignment would hide the file from `commands_go_will_run`.
    kept = [item for item in kept if not item.startswith("GOFLAGS=")]
    merged.pop("GOFLAGS", None)
    merged["GOFLAGS"] = flags
    return merged, kept, None


def _go_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import (
        _GO_EXEC_COMMANDS,
        _GO_TOOL_COMMANDS,
        _go_subcommand,
        commands_go_will_run,
    )

    sub, _go_args = _go_subcommand(words)
    if sub in _GO_TOOL_COMMANDS or sub in _GO_EXEC_COMMANDS:
        merged, file_assignments, error = _goenv_goflags(assignments, cwd, parent)
        if error:
            return error
        parent = merged
        assignments = file_assignments
    for extra in commands_go_will_run(words, assignments, parent):
        if is_dangerous_command(extra):
            return "go 会执行高危命令，已拒绝执行"

    sub, args, base = _go_invocation(words, cwd, root)
    if sub in {"build", "install", "run", "test"}:
        if base is None:
            return "go 的目录越出工作区，已拒绝执行"
        reason = _cgo_reason(args, assignments, base, root, parent)
        if reason:
            return reason
    if sub != "generate":
        return None
    if base is None:
        return "go generate 的目录越出工作区，已拒绝执行"
    if any(word in {"-n", "--dry-run"} for word in args):
        return None
    pattern = _flag_value(args, {"-run"})
    matcher = None
    if pattern:
        try:
            matcher = re.compile(pattern)
        except re.error:
            return "go generate 的 -run 无法确认，已拒绝执行"
    files, error = _go_files(args, base, root)
    if error:
        return error
    for path in files:
        text, read_error = _read_trusted(path)
        if read_error:
            return f"go:generate 文件无法安全读取，已拒绝执行"
        if text is None:
            continue
        for line in text.splitlines():
            match = _GENERATE.match(line)
            if match is None:
                continue
            body = match.group(1).strip()
            if matcher is not None and matcher.search(body) is None:
                continue
            if is_dangerous_command(body):
                return "go:generate 含高危命令，已拒绝执行"
    return None


def _go_invocation(
    words: Sequence[str], cwd: Path, root: Path
) -> Tuple[str, List[str], Optional[Path]]:
    index = 1
    base: Optional[Path] = cwd
    while index < len(words):
        word = words[index]
        name, eq, _value = word.partition("=")
        if word == "--":
            rest = list(words[index + 1 :])
            if not rest:
                return "", [], base
            return rest[0], rest[1:], base
        if word.startswith("-"):
            if name in {"-C"} and not eq:
                if index + 1 >= len(words):
                    return "", [], None
                target = _resolve(cwd, words[index + 1])
                if target.is_symlink() or not _within(root, target):
                    base = None
                else:
                    base = target
                index += 2
                continue
            if name in _GO_VALUES and not eq:
                index += 2
                continue
            index += 1
            continue
        return word, list(words[index + 1 :]), base
    return "", [], base


def _go_files(args: Sequence[str], cwd: Path, root: Path) -> Tuple[List[Path], Optional[str]]:
    positionals = _positionals(args, {"-run"})
    if not positionals:
        positionals = ["."]
    found: List[Path] = []
    for raw in positionals:
        if raw.startswith("-"):
            continue
        recursive = raw.endswith("...")
        stem = raw[:-3].rstrip("/") if recursive else raw
        if stem in {"", "."}:
            base = cwd
        else:
            base = _resolve(cwd, stem)
        if base.is_symlink() or (base.exists() and not _within(root, base)):
            return [], "go generate 的路径越出工作区或是符号链接，已拒绝执行"
        if raw.endswith(".go") and not recursive:
            if not _within(root, base):
                return [], "go generate 的路径越出工作区，已拒绝执行"
            found.append(base)
            continue
        walker = base.rglob("*.go") if recursive else base.glob("*.go")
        if not base.exists():
            continue
        for path in walker:
            if any(part in {"vendor", ".git"} for part in path.parts):
                continue
            if path.is_symlink():
                return [], "go:generate 文件是符号链接，已拒绝执行"
            if not _within(root, path):
                return [], "go generate 的路径越出工作区，已拒绝执行"
            found.append(path)
            if len(found) > _MAX_GO_FILES:
                return [], "go:generate 文件过多，无法确认每一条指令，已拒绝执行"
    return found, None


_CXX_SUFFIXES = (".cpp", ".cc")


def _cgo_reason(
    args: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    """Refuse `CC` / `CXX` when this package uses cgo.

    `import "C"` in a non-test file of a package named on the command runs
    `CC`. A `.cpp` or `.cc` file next to it also runs `CXX`. `CGO_ENABLED=0`
    does not. `go build -n` still probes the compiler, so `CC` is checked
    there too. Imported packages are not walked, and a `_test.go` file is
    not enough: cgo there does not run.
    """
    from tiancode.tools.hidden_exec import _env_override

    table, error = _goenv_table(assignments, cwd, parent)
    if error:
        return error
    enabled = _env_override("CGO_ENABLED", assignments, parent)
    if enabled is None:
        enabled = table.get("CGO_ENABLED")
    # Go only treats `0` and `1` as the switch. `false` still compiles.
    if enabled is not None and enabled.strip() == "0":
        return None
    directories, dir_error = _cgo_directories(args, cwd, root)
    if dir_error:
        return dir_error
    needs_cc = False
    needs_cxx = False
    for directory in directories:
        if not _directory_imports_c(directory, root):
            continue
        needs_cc = True
        if _directory_has_cxx(directory):
            needs_cxx = True
    if not needs_cc:
        return None
    cc = _go_tool_value("CC", assignments, parent, table)
    cxx = _go_tool_value("CXX", assignments, parent, table)
    if cc:
        reason = _program_text_reason(cc, cwd, root, "go 的 CC ")
        if reason:
            return reason
    if needs_cxx and cxx:
        return _program_text_reason(cxx, cwd, root, "go 的 CXX ")
    return None


def _go_tool_value(
    name: str, assignments: Sequence[str], parent: Dict[str, str], table: Dict[str, str]
) -> str:
    from tiancode.tools.hidden_exec import _env_override

    chosen = _env_override(name, assignments, parent)
    if chosen is not None:
        return chosen.strip()
    return table.get(name, "").strip()


def _cgo_directories(
    args: Sequence[str], cwd: Path, root: Path
) -> Tuple[List[Path], Optional[str]]:
    from tiancode.tools.hidden_exec import _GO_VALUE_FLAGS, _go_flag_name

    positionals: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word in {"--", "-args"}:
            break
        if word.startswith("-") and word != "-":
            name = _go_flag_name(word)
            _ignored, eq, _value = word.partition("=")
            if name in _GO_VALUE_FLAGS and not eq:
                index += 2
                continue
            index += 1
            continue
        positionals.append(word)
        index += 1
    if not positionals:
        positionals = ["."]
    found: List[Path] = []
    for raw in positionals:
        if raw.endswith(".go"):
            path = _resolve(cwd, raw)
            if path.is_symlink() or not _within(root, path):
                return [], "go 的源文件越出工作区或是符号链接，已拒绝执行"
            if path.parent not in found:
                found.append(path.parent)
            continue
        recursive = raw.endswith("...")
        stem = raw[:-3].rstrip("/") if recursive else raw
        base = cwd if stem in {"", "."} else _resolve(cwd, stem)
        if base.is_symlink() or not _within(root, base):
            return [], "go 的目录越出工作区或是符号链接，已拒绝执行"
        if not recursive:
            found.append(base)
            continue
        walked = _walk_go_packages(base, root)
        if walked is None:
            return [], "go 的包太多，无法确认 cgo，已拒绝执行"
        found.extend(walked)
    return found, None


def _walk_go_packages(base: Path, root: Path) -> Optional[List[Path]]:
    found: List[Path] = []
    if not base.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [
            name
            for name in dirnames
            if name not in {".git", "vendor", "testdata"} and not name.startswith(".")
        ]
        current = Path(dirpath)
        if current.is_symlink() or not _within(root, current):
            dirnames[:] = []
            continue
        if any(name.endswith(".go") for name in filenames):
            found.append(current)
            if len(found) > 64:
                return None
    return found


def _directory_imports_c(directory: Path, root: Path) -> bool:
    if not directory.is_dir():
        return False
    try:
        names = list(directory.iterdir())
    except OSError:
        return False
    for path in names:
        if path.suffix != ".go" or path.name.endswith("_test.go"):
            continue
        if path.is_symlink() or not _within(root, path):
            continue
        text, error = _read_trusted(path)
        if error or not text:
            continue
        if _go_imports_c(text):
            return True
    return False


def _go_imports_c(text: str) -> bool:
    """True when a non-ignored Go file imports the pseudo-package `C`."""
    in_import = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("//go:build ignore") or stripped.startswith("// +build ignore"):
            return False
        code = stripped.split("//", 1)[0].strip()
        if not code:
            continue
        if code.startswith("import ") and '"C"' in code and "(" not in code:
            return True
        if code.startswith("import ("):
            in_import = True
            continue
        if in_import:
            if code.startswith(")"):
                in_import = False
                continue
            token = code.split()[0].rstrip(",")
            if token in {'"C"', '."C"'}:
                return True
    return False


def _directory_has_cxx(directory: Path) -> bool:
    try:
        names = list(directory.iterdir())
    except OSError:
        return False
    return any(path.suffix in _CXX_SUFFIXES and path.is_file() for path in names)


def _cmake_defers(words: Sequence[str]) -> bool:
    """Configure runs `cmake_language(DEFER)`. `cmake -P` does not."""
    return not any(word.split("=", 1)[0] == "-P" for word in words[1:])


def _cmake_live_source(text: str) -> str:
    """Makefile text with `if(FALSE)` / `if(0)` / `if(OFF)` branches removed.

    Their `else()` stays. Any other condition stays, including `if(NOT FALSE)`.
    """
    cleaned = _strip_cmake_comments(text)
    frames: List[Tuple[bool, str]] = []
    out: List[str] = []
    index = 0
    limit = len(cleaned)

    def dead() -> bool:
        for then_dead, phase in frames:
            if phase == "then" and then_dead:
                return True
            if phase == "else" and not then_dead:
                return True
        return False

    def skip_space(cursor: int) -> int:
        while cursor < limit and cleaned[cursor].isspace():
            cursor += 1
        return cursor

    while index < limit:
        start = skip_space(index)
        if start >= limit:
            if not dead():
                out.append(cleaned[index:])
            break
        match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", cleaned[start:])
        word = match.group(0).lower() if match else ""
        if word not in {"if", "else", "endif"}:
            if not dead():
                out.append(cleaned[index])
            index += 1
            continue
        after = start + len(word)
        nxt = skip_space(after)
        if nxt >= limit or cleaned[nxt] != "(":
            if not dead():
                out.append(cleaned[index])
            index += 1
            continue
        body = _balanced(cleaned, nxt + 1)
        if body is None:
            if not dead():
                out.append(cleaned[index:])
            break
        end = nxt + 1 + len(body) + 1
        if not dead():
            out.append(cleaned[index:start])
        if word == "if":
            cond = " ".join(body.strip().lower().split())
            frames.append((cond in _CMAKE_DEAD, "then"))
        elif word == "else" and frames:
            then_dead, _phase = frames[-1]
            frames[-1] = (then_dead, "else")
        elif word == "endif" and frames:
            frames.pop()
        index = end
    return "".join(out)


_CMAKE_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_cmake_vars(text: str, values: Dict[str, str]) -> str:
    """Replace `${NAME}` when this file set NAME to text with no further `$`."""

    def repl(match: re.Match[str]) -> str:
        value = values.get(match.group(1))
        if value is None or "$" in value:
            return match.group(0)
        return value

    current = text
    for _ in range(4):
        nxt = _CMAKE_VAR.sub(repl, current)
        if nxt == current:
            return current
        current = nxt
    return current


def _commands_from_tokens(tokens: Sequence[str]) -> List[List[str]]:
    lists: List[List[str]] = []
    index = 0
    while index < len(tokens):
        if tokens[index].upper() != "COMMAND":
            index += 1
            continue
        index += 1
        argv: List[str] = []
        while index < len(tokens) and tokens[index].upper() not in _CMAKE_END:
            argv.append(tokens[index])
            index += 1
        if argv:
            lists.append(argv)
    return lists


def _cmake_argv_reason(argv: Sequence[str], values: Dict[str, str]) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command

    rendered = " ".join(_expand_cmake_vars(_cmake_expand(part), values) for part in argv)
    if rendered.strip() and is_dangerous_command(rendered):
        return "CMake execute_process 含高危命令，已拒绝执行"
    return None


def _cmake_language_action(body: str) -> Optional[tuple]:
    """`('call', argvs)`, `('defer', id, argvs)`, or `('cancel', ids)`.

    Only `execute_process` is a command. Other `cmake_language` forms are ignored.
    """
    tokens = _cmake_tokens(body)
    if not tokens:
        return None
    if tokens[0].upper() == "CALL" and len(tokens) > 1 and tokens[1].lower() == "execute_process":
        return ("call", _commands_from_tokens(tokens[2:]))
    if tokens[0].upper() != "DEFER":
        return None
    index = 1
    ident = ""
    while index < len(tokens):
        word = tokens[index].upper()
        if word == "ID" and index + 1 < len(tokens):
            ident = tokens[index + 1]
            index += 2
            continue
        if word == "DIRECTORY" and index + 1 < len(tokens):
            index += 2
            continue
        if word == "GET_CALL":
            return None
        if word == "CANCEL_CALL":
            return ("cancel", tokens[index + 1 :])
        if word == "CALL" and index + 1 < len(tokens) and tokens[index + 1].lower() == "execute_process":
            return ("defer", ident, _commands_from_tokens(tokens[index + 2 :]))
        index += 1
    return None


def _cmake_set_value(args: Sequence[str], values: Dict[str, str]) -> None:
    if len(args) < 2:
        return
    payload = list(args[1:])
    for marker in ("CACHE", "PARENT_SCOPE"):
        if marker in {item.upper() for item in payload}:
            payload = payload[: next(i for i, item in enumerate(payload) if item.upper() == marker)]
            break
    expanded = [_expand_cmake_vars(item, values) for item in payload]
    if not expanded:
        return
    values[args[0]] = expanded[0] if len(expanded) == 1 else ";".join(expanded)


def _cmake_include_path(raw: str, base: Path) -> Optional[Path]:
    text = raw.strip()
    if not text or "$" in text or text.startswith("'") or text.startswith("-"):
        return None
    return _resolve(base, text)


def _cmake_file_commands(
    path: Path,
    root: Path,
    values: Dict[str, str],
    deferred: List[Tuple[str, List[List[str]]]],
    cancelled: set,
    *,
    defer: bool,
    seen: set,
    depth: int,
) -> Optional[str]:
    """`execute_process` and `cmake_language(CALL)` in one file, plus its includes.

    `add_subdirectory` is a new directory. An include shares this directory's
    deferred calls, so a later `CANCEL_CALL` can drop one.
    """
    key = os.path.normpath(str(path))
    if depth > 16 or key in seen:
        return None
    if path.is_symlink():
        return "CMake 脚本是符号链接，已拒绝执行"
    if not _within(root, path):
        return None
    text, error = _read_trusted(path)
    if error == "link":
        return "CMake 脚本是符号链接，已拒绝执行"
    if error:
        return "CMake 脚本无法作为普通文件读取，已拒绝执行"
    if text is None:
        return None
    seen.add(key)
    live = _cmake_live_source(text)
    for kind, body in _cmake_calls(
        live, ("set", "include", "add_subdirectory", "execute_process", "cmake_language")
    ):
        if kind == "set":
            _cmake_set_value(_cmake_call_args(body), values)
            continue
        if kind == "execute_process":
            for argv in _cmake_command_lists(body):
                reason = _cmake_argv_reason(argv, values)
                if reason:
                    return reason
            continue
        if kind == "cmake_language":
            action = _cmake_language_action(body)
            if action is None:
                continue
            if action[0] == "call":
                for argv in action[1]:
                    reason = _cmake_argv_reason(argv, values)
                    if reason:
                        return reason
            elif action[0] == "cancel":
                cancelled.update(action[1])
            elif action[0] == "defer" and defer:
                deferred.append((action[1], action[2]))
            continue
        args = _cmake_call_args(body)
        if not args:
            continue
        if kind == "include":
            child = _cmake_include_path(_expand_cmake_vars(args[0], values), path.parent)
            if child is None:
                continue
            reason = _cmake_file_commands(
                child, root, values, deferred, cancelled, defer=defer, seen=seen, depth=depth + 1,
            )
            if reason:
                return reason
            continue
        child = _cmake_include_path(args[0], path.parent)
        if child is None:
            continue
        # The subdirectory finishes, including its deferred calls, before the
        # parent reads the next line. Later `set()` calls do not leak in.
        reason = _cmake_directory_reason(
            child / "CMakeLists.txt",
            root,
            defer=defer,
            values=dict(values),
            seen=seen,
            depth=depth + 1,
        )
        if reason:
            return reason
    return None


def _cmake_directory_reason(
    path: Path,
    root: Path,
    *,
    defer: bool,
    values: Optional[Dict[str, str]] = None,
    seen: Optional[set] = None,
    depth: int = 0,
) -> Optional[str]:
    """One directory: its includes, then the deferred calls that were not cancelled."""
    deferred: List[Tuple[str, List[List[str]]]] = []
    cancelled: set = set()
    local = dict(values or {})
    reason = _cmake_file_commands(
        path,
        root,
        local,
        deferred,
        cancelled,
        defer=defer and path.name == "CMakeLists.txt",
        seen=seen if seen is not None else set(),
        depth=depth,
    )
    if reason:
        return reason
    if not defer:
        return None
    for ident, argvs in deferred:
        if ident and ident in cancelled:
            continue
        for argv in argvs:
            reason = _cmake_argv_reason(argv, local)
            if reason:
                return reason
    return None


def _cmake_subdir_texts(
    path: Path, root: Path, excluded: bool, seen: set
) -> List[Tuple[str, bool]]:
    """`(text, excluded from the default ALL)` for this list and live subdirectories.

    `add_subdirectory(... EXCLUDE_FROM_ALL)` still configures. Its `ALL`
    custom target does not run on a default build. A named `--target` does.
    """
    key = os.path.normpath(str(path))
    if key in seen or len(seen) > 16 or path.is_symlink() or not _within(root, path):
        return []
    text, error = _read_trusted(path)
    if error or text is None:
        return []
    seen.add(key)
    found = [(text, excluded)]
    for _kind, body in _cmake_calls(_cmake_live_source(text), ("add_subdirectory",)):
        args = _cmake_call_args(body)
        if not args or "$" in args[0]:
            continue
        child = _resolve(path.parent, args[0]) / "CMakeLists.txt"
        child_excluded = excluded or any(arg.upper() == "EXCLUDE_FROM_ALL" for arg in args[1:])
        found.extend(_cmake_subdir_texts(child, root, child_excluded, seen))
    return found


def _cmake_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    if any(word.split("=", 1)[0] == "--build" for word in words[1:]):
        return _cmake_build_reason(words, cwd, root)
    if any(word.split("=", 1)[0] == "--install" for word in words[1:]):
        return _cmake_install_reason(words, cwd, root)
    paths, error = _cmake_files(words, cwd, root)
    if error:
        return error
    for path in paths:
        if path.is_symlink():
            return "CMake 脚本是符号链接，已拒绝执行"
        if path.exists() and not _within(root, path):
            return "CMake 脚本越出工作区，已拒绝执行"
        text, read_error = _read_trusted(path)
        if read_error:
            return "CMake 脚本无法作为普通文件读取，已拒绝执行"
        if text is None:
            continue
        # `-P` does not run `cmake_language(DEFER)`. Configure does, in a
        # `CMakeLists.txt`. `if(FALSE)` is not read. A subdirectory is its
        # own directory, so its deferred calls finish before the parent.
        reason = _cmake_directory_reason(
            path, root, defer=_cmake_defers(words) and path.name == "CMakeLists.txt",
        )
        if reason:
            return reason
    if not _cmake_is_configure(words):
        return None
    return _cmake_configure_compiler_reason(words, assignments, cwd, root, parent)


def _cmake_is_configure(words: Sequence[str]) -> bool:
    """True when this cmake invocation configures a project and can run a compiler.

    `-P`, `-E`, `--help`, and `--version` do not identify a compiler.
    `--build` and `--install` are handled before this is called.
    """
    for word in words[1:]:
        name = word.split("=", 1)[0]
        if name in _CMAKE_SKIP or name == "-P":
            return False
    return True


def _cmake_definitions(words: Sequence[str]) -> Dict[str, str]:
    """The last `-D` value of each variable. A typed `-DNAME:FILEPATH=value` keeps the name."""
    chosen: Dict[str, str] = {}
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name == "-D" or (name.startswith("-D") and name != "-D"):
            if name == "-D" and eq:
                raw = value
                index += 1
            elif name == "-D" and index + 1 < len(words):
                raw = words[index + 1]
                index += 2
            elif name.startswith("-D") and name != "-D":
                raw = name[2:] + (("=" + value) if eq else "")
                index += 1
            else:
                index += 1
                continue
            key, sep, payload = raw.partition("=")
            key = key.split(":", 1)[0].strip()
            if sep and key:
                chosen[key] = payload
            continue
        index += 1
    return chosen


def _cmake_source_and_build(words: Sequence[str]) -> Tuple[str, str]:
    """`(source, build)` directories. A missing `-B` is the working directory."""
    source = ""
    build = ""
    positionals: List[str] = []
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if word == "--":
            positionals.extend(words[index + 1 :])
            break
        if word.startswith("-"):
            payload = value if eq else ""
            takes = name in _CMAKE_VALUES and not eq
            if takes and index + 1 < len(words):
                payload = words[index + 1]
                index += 2
            else:
                index += 1
            if name == "-S" and payload:
                source = payload
            elif name == "-B" and payload:
                build = payload
            continue
        positionals.append(word)
        index += 1
    if not source:
        source = positionals[0] if positionals else "."
    if not build:
        build = "."
    return source, build


def _compiler_spawn_reason(raw: str, cwd: Path, root: Path, what: str) -> Optional[str]:
    """Refuse a compiler cmake will exec, without refusing a system symlink.

    `/usr/bin/cc` is a symlink on this machine and is the compiler cmake
    records. Following it is not this check. A symlink inside the workspace
    is refused. A script body is read. A binary is left alone.
    """
    from tiancode.core.path_safety import is_shared_hardlink
    from tiancode.tools.execution import is_dangerous_command

    text = raw.strip()
    if not text:
        return None
    if is_dangerous_command(text):
        return f"{what}会执行高危命令，已拒绝执行"
    path = _resolve(cwd, text.split()[0])
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or is_shared_hardlink(path):
        if _placed_under(root, path):
            return f"{what}是符号链接，已拒绝执行"
        return None
    if not _executable(path):
        return None
    try:
        with path.open("rb") as handle:
            if b"\x00" in handle.read(1024):
                return None
    except OSError:
        if _placed_under(root, path):
            return f"{what}无法作为普通文件读取，已拒绝执行"
        return None
    body, err = _read_trusted(path)
    if err:
        if _placed_under(root, path):
            return f"{what}无法作为普通文件读取，已拒绝执行"
        return None
    if body and _text_runs_danger(body):
        return f"{what}会执行高危命令，已拒绝执行"
    return None


def _same_compiler(left: str, right: str, cwd: Path) -> bool:
    """True when both strings name the compiler cmake already cached."""
    if left.strip() == right.strip():
        return True
    left_path = _resolve(cwd, left.strip().split()[0] if left.strip() else "")
    right_path = _resolve(cwd, right.strip().split()[0] if right.strip() else "")
    try:
        return bool(
            left_path.exists()
            and right_path.exists()
            and left_path.resolve() == right_path.resolve()
        )
    except OSError:
        return False


def _cmake_configure_compiler_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    """Refuse the C or C++ compiler a configure would actually execute.

    A fresh build directory runs `CC` or `-DCMAKE_C_COMPILER`, and the same
    for C++, for every language the top-level list enables. `project()` with
    no languages enables both. `NONE` enables neither. `-D` wins over the
    environment. A cache that already names the same compiler does not run
    it again, and a reconfigure without `-D` ignores `CC` / `CXX`.
    """
    from tiancode.tools.hidden_exec import _env_override

    source_raw, build_raw = _cmake_source_and_build(words)
    source = _resolve(cwd, source_raw)
    build = _resolve(cwd, build_raw)
    if source.is_symlink() or not _within(root, source):
        return "CMake 源目录越出工作区或是符号链接，已拒绝执行"
    if build.is_symlink() or not _within(root, build):
        return "CMake 构建目录越出工作区或是符号链接，已拒绝执行"
    lists = source / "CMakeLists.txt"
    if not lists.exists() and not lists.is_symlink():
        return None
    text, error = _read_trusted(lists)
    if error == "link":
        return "CMakeLists.txt 是符号链接，已拒绝执行"
    if error or text is None:
        return "CMakeLists.txt 无法作为普通文件读取，已拒绝执行"
    _names, _subs, languages = _cmake_active_projects(text)
    if not languages:
        return None
    cache_path = build / "CMakeCache.txt"
    cached = ""
    if cache_path.exists() or cache_path.is_symlink():
        cached, cache_error = _read_trusted(cache_path)
        if cache_error == "link":
            return "CMake 缓存是符号链接，已拒绝执行"
        if cache_error:
            return "CMake 缓存无法作为普通文件读取，已拒绝执行"
        cached = cached or ""
    definitions = _cmake_definitions(words)
    for label, env_name, cache_key in (
        ("C", "CC", "CMAKE_C_COMPILER"),
        ("C++", "CXX", "CMAKE_CXX_COMPILER"),
    ):
        lang = "C" if label == "C" else "CXX"
        if lang not in languages:
            continue
        forced = definitions[cache_key] if cache_key in definitions else None
        if cached:
            if forced is None:
                continue
            previous = _cmake_cache_value(cached, cache_key)
            if previous and _same_compiler(forced, previous, cwd):
                continue
            chosen = forced
        else:
            chosen = forced if forced is not None else _env_override(env_name, assignments, parent)
        if not chosen or not str(chosen).strip():
            continue
        reason = _compiler_spawn_reason(str(chosen), cwd, root, f"CMake 的 {label} 编译器")
        if reason:
            return reason
    return None


def _cmake_files(
    words: Sequence[str], cwd: Path, root: Path
) -> Tuple[List[Path], Optional[str]]:
    if any(word.split("=", 1)[0] in _CMAKE_SKIP for word in words[1:]):
        return [], None
    scripts: List[str] = []
    preloads: List[str] = []
    source = ""
    positionals: List[str] = []
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if word == "--":
            positionals.extend(words[index + 1 :])
            break
        if word.startswith("-"):
            attached = value if eq else ""
            takes = name in _CMAKE_VALUES and not eq
            nxt = words[index + 1] if takes and index + 1 < len(words) else ""
            payload = attached or (nxt if takes else "")
            if name in {"-P"}:
                scripts.append(payload)
            elif name in {"-C"}:
                preloads.append(payload)
            elif name in {"-S"}:
                source = payload
            if takes and nxt:
                index += 2
                continue
            index += 1
            continue
        positionals.append(word)
        index += 1
    if scripts:
        raw_paths = [(raw, False) for raw in scripts]
    else:
        raw_paths = [(raw, False) for raw in preloads]
        # A configure reads the toolchain and the project-include files.
        # `cmake -P` does not. The last `-D` or `--toolchain` wins.
        raw_paths.extend((raw, False) for raw in _cmake_configure_files(words))
        source_raw = source or (positionals[0] if positionals else ".")
        raw_paths.extend((raw, False) for raw in _cmake_named_includes(words, cwd, source_raw))
        raw_paths.append((source_raw, True))
    paths: List[Path] = []
    for raw, is_source in raw_paths:
        if not raw:
            return [], "CMake 脚本路径无法确认，已拒绝执行"
        path = _resolve(cwd, raw)
        paths.append(path / "CMakeLists.txt" if is_source else path)
    return paths, None


_CMAKE_TARGET_KEYS = frozenset({
    "COMMAND", "DEPENDS", "BYPRODUCTS", "WORKING_DIRECTORY", "COMMENT",
    "JOB_POOL", "JOB_SERVER_AWARE", "VERBATIM", "USES_TERMINAL",
    "COMMAND_EXPAND_LISTS", "SOURCES",
})
_CMAKE_DEFAULT_TARGETS = frozenset({"all", "ALL_BUILD"})
_CXX_SOURCES = (".cpp", ".cc", ".cxx", ".C", ".c++")
_CMAKE_C_CHECKS = (
    "CMAKE_C_CLANG_TIDY",
    "CMAKE_C_CPPCHECK",
    "CMAKE_C_INCLUDE_WHAT_YOU_USE",
    "CMAKE_C_CPPLINT",
)
_CMAKE_CXX_CHECKS = (
    "CMAKE_CXX_CLANG_TIDY",
    "CMAKE_CXX_CPPCHECK",
    "CMAKE_CXX_INCLUDE_WHAT_YOU_USE",
    "CMAKE_CXX_CPPLINT",
)


def _cmake_build_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """Refuse a custom command `cmake --build` was proved to run.

    The source directory is `CMAKE_HOME_DIRECTORY` in the build cache.
    An `ALL` custom target runs on the default build. A named `--target`
    runs that target. `POST_BUILD` runs with the target it is attached to.
    A target that is not `ALL` and not named does not run.
    `CMAKE_C_COMPILER_LAUNCHER` runs when a `.c` file in that build is
    compiled. `CMAKE_C_LINKER_LAUNCHER` runs when such an executable is
    linked. A static library compiles and does not use the link launcher.
    A custom target that does not compile does not run either launcher.
    The same is true of the C++ launchers and of clang-tidy, cppcheck,
    include-what-you-use, and cpplint for the language that is compiled.
    `--target install` runs `cmake_install.cmake`. The default build does not.
    """
    from tiancode.tools.execution import is_dangerous_command

    directory, targets, error = _cmake_build_args(words)
    if error:
        return error
    build_path = _resolve(cwd, directory)
    if build_path.is_symlink() or not _within(root, build_path):
        return "CMake 构建目录越出工作区或是符号链接，已拒绝执行"
    cache, cache_error = _read_trusted(build_path / "CMakeCache.txt")
    if cache_error == "link":
        return "CMake 缓存是符号链接，已拒绝执行"
    if cache_error:
        return "CMake 缓存无法作为普通文件读取，已拒绝执行"
    # No cache means this build has nothing to run yet.
    if not cache:
        return None
    source = ""
    for line in cache.splitlines():
        if line.startswith("CMAKE_HOME_DIRECTORY:"):
            source = line.split("=", 1)[1].strip()
            break
    if not source:
        return "CMake 源目录无法从缓存确认，已拒绝执行"
    source_path = Path(source)
    if source_path.is_symlink() or not _within(root, source_path):
        return "CMake 源目录越出工作区或是符号链接，已拒绝执行"
    text, lists_error = _read_trusted(source_path / "CMakeLists.txt")
    if lists_error == "link":
        return "CMakeLists.txt 是符号链接，已拒绝执行"
    if lists_error or text is None:
        return "CMakeLists.txt 无法作为普通文件读取，已拒绝执行"
    default_build = not targets or all(name in _CMAKE_DEFAULT_TARGETS for name in targets)
    for extra, excluded in _cmake_subdir_texts(source_path / "CMakeLists.txt", root, False, set()):
        # An EXCLUDE_FROM_ALL subdirectory stays out of the default build.
        # `cmake --build --target name` still runs a target that lives there.
        if excluded and default_build:
            continue
        for argv in _cmake_build_commands(extra, targets):
            rendered = " ".join(argv)
            if rendered and is_dangerous_command(rendered):
                return "CMake 构建会执行高危命令，已拒绝执行"
    languages = (
        (
            "C",
            (".c",),
            "CMAKE_C_COMPILER_LAUNCHER",
            "CMAKE_C_LINKER_LAUNCHER",
            _CMAKE_C_CHECKS,
            "CMAKE_C_COMPILER",
        ),
        (
            "C++",
            _CXX_SOURCES,
            "CMAKE_CXX_COMPILER_LAUNCHER",
            "CMAKE_CXX_LINKER_LAUNCHER",
            _CMAKE_CXX_CHECKS,
            "CMAKE_CXX_COMPILER",
        ),
    )
    for label, suffixes, launch_key, link_key, checks, compiler_key in languages:
        launcher = _cmake_cache_value(cache, launch_key)
        linker = _cmake_cache_value(cache, link_key)
        tools = [_cmake_cache_value(cache, key) for key in checks]
        compiles, links = _cmake_lang_build(text, targets, suffixes)
        compiler = _cmake_cache_value(cache, compiler_key)
        if compiles and compiler:
            reason = _compiler_spawn_reason(compiler, cwd, root, f"CMake 的 {label} 编译器")
            if reason:
                return reason
        if not launcher and not linker and not any(tools):
            continue
        if compiles and launcher and is_dangerous_command(launcher):
            return f"CMake 的 {label} 编译启动器会执行高危命令，已拒绝执行"
        if links and linker and is_dangerous_command(linker):
            return f"CMake 的 {label} 链接启动器会执行高危命令，已拒绝执行"
        if compiles:
            for tool in tools:
                if tool and is_dangerous_command(tool):
                    return f"CMake 的 {label} 代码检查命令会执行高危命令，已拒绝执行"
    if "install" in targets:
        return _generated_install_reason(build_path, root)
    return None


def _cmake_cache_value(cache: str, key: str) -> str:
    """The value of one `CMakeCache.txt` entry. A missing key is empty."""
    prefix = key + ":"
    for line in cache.splitlines():
        if not line.startswith(prefix):
            continue
        return line.split("=", 1)[1].strip() if "=" in line else ""
    return ""


def _cmake_c_targets(
    cleaned: str, suffixes: Sequence[str] = (".c",)
) -> List[Tuple[str, str, bool]]:
    """`(name, kind, excluded)` for targets that compile one of `suffixes`.

    `kind` is `executable` or `library`. A `.C` file is C++ and is not `.c`.
    """
    found: List[Tuple[str, str, bool]] = []
    for kind, pattern in (
        ("executable", r"\badd_executable\s*\("),
        ("library", r"\badd_library\s*\("),
    ):
        for match in re.finditer(pattern, cleaned, re.IGNORECASE):
            body = _balanced(cleaned, match.end())
            if body is None:
                continue
            tokens = _cmake_tokens(body)
            if not tokens:
                continue
            rest = tokens[1:]
            compiles = any(
                not token.startswith("$")
                and any(token.endswith(suffix) for suffix in suffixes)
                for token in rest
            )
            if not compiles:
                continue
            excluded = any(token.upper() == "EXCLUDE_FROM_ALL" for token in rest)
            found.append((tokens[0], kind, excluded))
    return found


def _cmake_lang_build(
    text: str, targets: Sequence[str], suffixes: Sequence[str]
) -> Tuple[bool, bool]:
    """Whether this build compiles one of `suffixes`, and whether it links an executable.

    The default build skips `EXCLUDE_FROM_ALL`. A named `--target` is only
    that target. A custom target is neither. A static library compiles and
    does not link.
    """
    cleaned = _strip_cmake_comments(text)
    default = not targets or all(name in _CMAKE_DEFAULT_TARGETS for name in targets)
    named = set() if default else set(targets)
    compiles = False
    links = False
    for name, kind, excluded in _cmake_c_targets(cleaned, suffixes):
        if not (name in named or (default and not excluded)):
            continue
        compiles = True
        if kind == "executable":
            links = True
    return compiles, links


def _cmake_c_build(text: str, targets: Sequence[str]) -> Tuple[bool, bool]:
    """Whether this build compiles a `.c` file, and whether it links an executable."""
    return _cmake_lang_build(text, targets, (".c",))


def _cmake_install_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """`cmake --install <dir>` runs that build's `cmake_install.cmake`."""
    directory = ""
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name == "--install":
            if eq:
                directory = value
            elif index + 1 < len(words) and not words[index + 1].startswith("-"):
                directory = words[index + 1]
            else:
                return "CMake 安装目录无法确认，已拒绝执行"
            break
        index += 1
    if not directory:
        return "CMake 安装目录无法确认，已拒绝执行"
    build_path = _resolve(cwd, directory)
    if build_path.is_symlink() or not _within(root, build_path):
        return "CMake 安装目录越出工作区或是符号链接，已拒绝执行"
    return _generated_install_reason(build_path, root)


def _cpack_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """`cpack` runs the same install script as `cmake --install`.

    `--help` and `--version` do not. `--config` names `CPackConfig.cmake`;
    the install script is beside it. A directory with no install script has
    nothing to run.
    """
    if any(
        word.split("=", 1)[0] in {"-h", "--help", "--version", "-version"}
        for word in words[1:]
    ):
        return None
    config = ""
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name == "--config":
            if eq:
                config = value
            elif index + 1 < len(words):
                config = words[index + 1]
            break
        index += 1
    build_path = _resolve(cwd, config).parent if config else cwd
    if build_path.is_symlink() or not _within(root, build_path):
        return "CMake 安装目录越出工作区或是符号链接，已拒绝执行"
    return _generated_install_reason(build_path, root)


def _generated_install_reason(build_path: Path, root: Path) -> Optional[str]:
    script = build_path / "cmake_install.cmake"
    if not script.exists() and not script.is_symlink():
        return None
    return _install_script_reason(script, root, set())


def _install_script_reason(path: Path, root: Path, seen: set) -> Optional[str]:
    """Refuse a dangerous `execute_process` in a generated install script.

    `install(CODE)` is written into `cmake_install.cmake`. `install(SCRIPT)`
    becomes `include()` of that file. A `$` path is left alone. The walk is
    bounded.
    """
    from tiancode.tools.execution import is_dangerous_command

    if len(seen) > 16:
        return "CMake 安装脚本过多，无法确认每一条命令，已拒绝执行"
    key = os.path.normpath(str(path))
    if key in seen:
        return None
    seen.add(key)
    if path.is_symlink():
        return "CMake 安装脚本是符号链接，已拒绝执行"
    text, error = _read_trusted(path)
    if error == "link":
        return "CMake 安装脚本是符号链接，已拒绝执行"
    if error or text is None:
        # `cpack` is often run from the build directory. `install(SCRIPT)`
        # then names a file in the source tree, which is outside that
        # directory. A missing or unreadable file there is not a command.
        # A file inside the build directory that cannot be read is refused.
        if _within(root, path):
            return "CMake 安装脚本无法作为普通文件读取，已拒绝执行"
        return None
    for argv in _cmake_execute_commands(text):
        rendered = " ".join(argv)
        if rendered and is_dangerous_command(rendered):
            return "CMake 安装会执行高危命令，已拒绝执行"
    for included in _cmake_include_paths(text):
        if not included.strip() or "$" in included:
            continue
        target = Path(included)
        if not target.is_absolute():
            target = path.parent / included
        reason = _install_script_reason(target, root, seen)
        if reason:
            return reason
    return None


def _cmake_include_paths(text: str) -> List[str]:
    """Literal paths in `include(...)`. Comments are skipped."""
    cleaned = _strip_cmake_comments(text)
    found: List[str] = []
    for match in re.finditer(r"\binclude\s*\(", cleaned, re.IGNORECASE):
        body = _balanced(cleaned, match.end())
        if body is None:
            continue
        tokens = _cmake_tokens(body)
        if tokens:
            found.append(tokens[0])
    return found


def _cmake_build_args(words: Sequence[str]) -> Tuple[str, List[str], Optional[str]]:
    directory = ""
    targets: List[str] = []
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name == "--build":
            if eq:
                directory = value
                index += 1
                continue
            if index + 1 >= len(words) or words[index + 1].startswith("-"):
                return "", [], "CMake 构建目录无法确认，已拒绝执行"
            directory = words[index + 1]
            index += 2
            continue
        if name in {"--target", "-t"}:
            if eq:
                targets.append(value)
                index += 1
                continue
            if index + 1 >= len(words):
                return "", [], "CMake 构建目标无法确认，已拒绝执行"
            targets.append(words[index + 1])
            index += 2
            continue
        if name in {"--parallel", "-j", "--config", "--preset"} and not eq:
            index += 2
            continue
        index += 1
    if not directory:
        return "", [], "CMake 构建目录无法确认，已拒绝执行"
    return directory, targets, None


def _cmake_build_commands(text: str, targets: Sequence[str]) -> List[List[str]]:
    cleaned = _strip_cmake_comments(text)
    default = not targets or all(name in _CMAKE_DEFAULT_TARGETS for name in targets)
    named = set() if default else set(targets)
    custom = _cmake_custom_targets(cleaned)
    excluded = _cmake_excluded(cleaned)
    binaries = _cmake_default_binaries(cleaned)
    built = {name for name, is_all, _commands in custom if is_all}
    built.update(name for name in binaries if name not in excluded)
    found: List[List[str]] = []
    for name, is_all, commands in custom:
        if name in named or (default and is_all):
            found.extend(commands)
    for name, commands in _cmake_attached_commands(cleaned):
        if name in named or (default and name in built):
            found.extend(commands)
    return found


def _cmake_custom_targets(cleaned: str) -> List[Tuple[str, bool, List[List[str]]]]:
    found: List[Tuple[str, bool, List[List[str]]]] = []
    for match in re.finditer(r"\badd_custom_target\s*\(", cleaned, re.IGNORECASE):
        body = _balanced(cleaned, match.end())
        if body is None:
            continue
        tokens = _cmake_tokens(body)
        if not tokens:
            continue
        name = tokens[0]
        rest = tokens[1:]
        is_all = bool(rest) and rest[0].upper() == "ALL"
        cursor = 1 if is_all else 0
        commands: List[List[str]] = []
        if cursor < len(rest) and rest[cursor].upper() not in _CMAKE_TARGET_KEYS:
            argv: List[str] = []
            while cursor < len(rest) and rest[cursor].upper() not in _CMAKE_TARGET_KEYS:
                argv.append(_cmake_expand(rest[cursor]))
                cursor += 1
            if argv:
                commands.append(argv)
        commands.extend(_cmake_command_lists(body))
        found.append((name, is_all, commands))
    return found


def _cmake_attached_commands(cleaned: str) -> List[Tuple[str, List[List[str]]]]:
    found: List[Tuple[str, List[List[str]]]] = []
    for match in re.finditer(r"\badd_custom_command\s*\(", cleaned, re.IGNORECASE):
        body = _balanced(cleaned, match.end())
        if body is None:
            continue
        tokens = _cmake_tokens(body)
        if len(tokens) < 2 or tokens[0].upper() != "TARGET":
            continue
        found.append((tokens[1], _cmake_command_lists(body)))
    return found


def _cmake_excluded(cleaned: str) -> set:
    excluded: set = set()
    for match in re.finditer(r"\badd_(?:executable|library)\s*\(", cleaned, re.IGNORECASE):
        body = _balanced(cleaned, match.end())
        if body is None:
            continue
        tokens = _cmake_tokens(body)
        if len(tokens) >= 2 and any(token.upper() == "EXCLUDE_FROM_ALL" for token in tokens[1:]):
            excluded.add(tokens[0])
    return excluded


def _cmake_default_binaries(cleaned: str) -> List[str]:
    found: List[str] = []
    for match in re.finditer(r"\badd_(?:executable|library)\s*\(", cleaned, re.IGNORECASE):
        body = _balanced(cleaned, match.end())
        if body is None:
            continue
        tokens = _cmake_tokens(body)
        if tokens:
            found.append(tokens[0])
    return found


def _cmake_execute_commands(text: str) -> List[List[str]]:
    cleaned = _strip_cmake_comments(text)
    found: List[List[str]] = []
    for match in re.finditer(r"\bexecute_process\s*\(", cleaned, re.IGNORECASE):
        body = _balanced(cleaned, match.end())
        if body is None:
            continue
        found.extend(_cmake_command_lists(body))
    return found


def _cmake_command_lists(body: str) -> List[List[str]]:
    tokens = _cmake_tokens(body)
    lists: List[List[str]] = []
    index = 0
    while index < len(tokens):
        if tokens[index].upper() != "COMMAND":
            index += 1
            continue
        index += 1
        argv: List[str] = []
        while index < len(tokens) and tokens[index].upper() not in _CMAKE_END:
            argv.append(tokens[index])
            index += 1
        if argv:
            lists.append(argv)
    return lists


def _cmake_tokens(body: str) -> List[str]:
    tokens: List[str] = []
    index = 0
    limit = len(body)
    while index < limit:
        if body[index].isspace():
            index += 1
            continue
        if body[index] == '"':
            end = index + 1
            buf: List[str] = []
            while end < limit:
                if body[end] == "\\":
                    buf.append(body[end + 1] if end + 1 < limit else "")
                    end += 2
                    continue
                if body[end] == '"':
                    break
                buf.append(body[end])
                end += 1
            tokens.append("".join(buf))
            index = end + 1
            continue
        start = index
        while index < limit and not body[index].isspace():
            index += 1
        tokens.append(body[start:index])
    return tokens


def _cmake_expand(token: str) -> str:
    if token.upper() in {"${CMAKE_COMMAND}", "$CACHE{CMAKE_COMMAND}"}:
        return "cmake"
    return token


def _strip_cmake_comments(text: str) -> str:
    out: List[str] = []
    index = 0
    limit = len(text)
    while index < limit:
        if text[index] == "#":
            end = _cmake_bracket(text, index)
            if end is not None:
                index = end
                out.append(" ")
                continue
            newline = text.find("\n", index)
            index = limit if newline < 0 else newline
            continue
        if text[index] == '"':
            end = index + 1
            out.append('"')
            while end < limit:
                out.append(text[end])
                if text[end] == "\\":
                    if end + 1 < limit:
                        out.append(text[end + 1])
                    end += 2
                    continue
                if text[end] == '"':
                    end += 1
                    break
                end += 1
            index = end
            continue
        out.append(text[index])
        index += 1
    return "".join(out)


def _cmake_bracket(text: str, index: int) -> Optional[int]:
    """End index of a `#[=*[ ... ]=*]`, or None when this `#` is a line comment."""
    if index + 1 >= len(text) or text[index + 1] != "[":
        return None
    cursor = index + 2
    equals = 0
    while cursor < len(text) and text[cursor] == "=":
        equals += 1
        cursor += 1
    if cursor >= len(text) or text[cursor] != "[":
        return None
    closer = "]" + ("=" * equals) + "]"
    end = text.find(closer, cursor + 1)
    if end < 0:
        return len(text)
    return end + len(closer)


def _cargo_reason(
    words: Sequence[str],
    cwd: Path,
    root: Path,
    assignments: Sequence[str],
    parent: Dict[str, str],
) -> Optional[str]:
    sub, manifest = _cargo_subcommand(words)
    if sub not in _CARGO_WRAPPER and sub not in _CARGO_RUNNER:
        return None
    bases = [cwd]
    if manifest:
        manifest_path = _resolve(cwd, manifest)
        if manifest_path.is_symlink() or not _within(root, manifest_path):
            return "Cargo 清单越出工作区或是符号链接，已拒绝执行"
        bases.insert(0, manifest_path.parent)
    wrappers: List[object] = []
    runners: List[object] = []
    build_flags: object = None
    cfg_flags: object = None
    cfg_linker: object = None
    rustc_program: object = None
    workspace_wrapper: object = None
    rustdoc_program: object = None
    for base in bases:
        for path in _cargo_config_files(base, root):
            if not path.exists() and not path.is_symlink():
                continue
            if path.is_symlink():
                return "Cargo 配置是符号链接，已拒绝执行"
            text, error = _read_trusted(path)
            if error or text is None:
                return "Cargo 配置无法作为普通文件读取，已拒绝执行"
            parsed = _toml(text)
            if parsed is None:
                continue
            build = parsed.get("build") if isinstance(parsed, dict) else None
            if isinstance(build, dict) and "rustc-wrapper" in build:
                wrappers.append(build.get("rustc-wrapper"))
            target = parsed.get("target") if isinstance(parsed, dict) else None
            if isinstance(target, dict):
                for name, table in target.items():
                    if not isinstance(table, dict):
                        continue
                    if "runner" in table:
                        runners.append(table.get("runner"))
                    if base == bases[0] and _cfg_all_name(str(name)):
                        if cfg_flags is None and "rustflags" in table:
                            cfg_flags = table.get("rustflags")
                        if cfg_linker is None and "linker" in table:
                            cfg_linker = table.get("linker")
            if base == bases[0] and isinstance(build, dict):
                if build_flags is None and "rustflags" in build:
                    build_flags = build.get("rustflags")
                if rustc_program is None and "rustc" in build:
                    rustc_program = build.get("rustc")
                if workspace_wrapper is None and "rustc-workspace-wrapper" in build:
                    workspace_wrapper = build.get("rustc-workspace-wrapper")
                if rustdoc_program is None and "rustdoc" in build:
                    rustdoc_program = build.get("rustdoc")
    for raw in _flag_values(words, "--config"):
        wrapper = _first_group(_WRAPPER_VALUE.search(raw))
        runner = _first_group(_RUNNER_VALUE.search(raw))
        if wrapper is not None:
            wrappers.append(wrapper)
        if runner is not None:
            runners.append(runner)
    # `RUSTC_WRAPPER` replaces the configured wrapper, and an empty value
    # turns it off, even when `CARGO_BUILD_RUSTC_WRAPPER` names one.
    # That second variable is the config key's own environment form. An
    # empty value turns the file off too, and it loses to `RUSTC_WRAPPER`.
    from tiancode.tools.hidden_exec import _env_override

    chosen_wrapper = _env_override("RUSTC_WRAPPER", assignments, parent)
    if chosen_wrapper is not None:
        wrappers = [chosen_wrapper] if chosen_wrapper.strip() else []
    else:
        build_wrapper = _env_override("CARGO_BUILD_RUSTC_WRAPPER", assignments, parent)
        if build_wrapper is not None:
            wrappers = [build_wrapper] if build_wrapper.strip() else []
    if sub in _CARGO_WRAPPER:
        for value in wrappers:
            reason = _cargo_value_reason(value, cwd, root, "rustc-wrapper")
            if reason:
                return reason
    if sub in _CARGO_RUNNER:
        for value in runners:
            reason = _cargo_value_reason(value, cwd, root, "runner")
            if reason:
                return reason
        # A non-empty `CARGO_TARGET_<triple>_RUNNER` runs on `run` / `test` /
        # `bench`. An empty value does not turn a config runner off. `build`
        # does not run it. The triple is `--target` or `rustc -vV`'s host.
        # The user's `RUSTC` is not executed to learn that.
        reason = _cargo_runner_env_reason(words, assignments, cwd, root, parent)
        if reason:
            return reason
    if sub in _CARGO_LINK:
        for value in _cargo_linkers(
            assignments, parent, build_flags, cfg_flags, cfg_linker
        ):
            reason = _cargo_value_reason(value, cwd, root, "linker")
            if reason:
                return reason
    if sub in _CARGO_RUSTC:
        program = _cargo_chosen_program(
            assignments, parent, rustc_program, "RUSTC", "CARGO_BUILD_RUSTC"
        )
        if program:
            reason = _cargo_value_reason(program, cwd, root, "rustc", allow_outside=True)
            if reason:
                return reason
    if sub in _CARGO_WORKSPACE:
        program = _cargo_chosen_program(
            assignments,
            parent,
            workspace_wrapper,
            "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
        )
        if program:
            reason = _cargo_value_reason(
                program, cwd, root, "rustc-workspace-wrapper", allow_outside=True
            )
            if reason:
                return reason
    if sub == "doc":
        program = _cargo_chosen_program(
            assignments, parent, rustdoc_program, "RUSTDOC", "CARGO_BUILD_RUSTDOC"
        )
        if program:
            reason = _cargo_value_reason(program, cwd, root, "rustdoc", allow_outside=True)
            if reason:
                return reason
    return _cargo_build_script_reason(words, cwd, root)


def _rust_string_literals(text: str) -> List[str]:
    """Ordinary `"..."` literals, skipping `//` and `/* */` comments.

    This is not a Rust parser. A raw string and a concatenated value are left
    alone. The build script that was proved used a normal string.
    """
    found: List[str] = []
    index = 0
    limit = len(text)
    while index < limit:
        if text.startswith("//", index):
            newline = text.find("\n", index)
            index = limit if newline < 0 else newline + 1
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = limit if end < 0 else end + 2
            continue
        if text[index] != '"':
            index += 1
            continue
        index += 1
        buf: List[str] = []
        while index < limit:
            char = text[index]
            if char == "\\" and index + 1 < limit:
                buf.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                index += 1
                break
            buf.append(char)
            index += 1
        found.append("".join(buf))
    return found


def _cargo_build_script_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """Refuse a dangerous string in the build script these subcommands run.

    `[package] build = false` skips it. A string path replaces `build.rs`.
    A missing default file is not an error. `cargo metadata` does not get here
    as a build-script subcommand.
    """
    from tiancode.tools.execution import is_dangerous_command

    sub, manifest = _cargo_subcommand(words)
    if sub not in _CARGO_BUILD_SCRIPT:
        return None
    if any(word in {"--help", "-h", "--version", "-V"} for word in words[1:]):
        return None
    if manifest:
        manifest_path = _resolve(cwd, manifest)
        if manifest_path.is_symlink() or not _within(root, manifest_path):
            return "Cargo 清单越出工作区或是符号链接，已拒绝执行"
        base = manifest_path.parent
    else:
        manifest_path = cwd / "Cargo.toml"
        base = cwd
    text, err = _read_trusted(manifest_path)
    if err == "link":
        return "Cargo 清单是符号链接，已拒绝执行"
    if err or not text:
        return None
    data = _toml(text)
    package = data.get("package") if isinstance(data, dict) else None
    if not isinstance(package, dict):
        return None
    if "build" in package:
        chosen = package.get("build")
        if chosen is False:
            return None
        if not isinstance(chosen, str) or not chosen.strip():
            return None
        script = _resolve(base, chosen.strip())
    else:
        script = base / "build.rs"
        if not script.exists() and not script.is_symlink():
            return None
    if script.is_symlink():
        return "Cargo 构建脚本是符号链接，已拒绝执行"
    if not _within(root, script):
        return "Cargo 构建脚本越出工作区，已拒绝执行"
    body, err = _read_trusted(script)
    if err == "link":
        return "Cargo 构建脚本是符号链接，已拒绝执行"
    if err == "too-large":
        return "Cargo 构建脚本过大，无法确认，已拒绝执行"
    if err or body is None:
        return "Cargo 构建脚本无法作为普通文件读取，已拒绝执行"
    for literal in _rust_string_literals(body):
        if literal and is_dangerous_command(literal):
            return "Cargo 构建脚本会执行高危命令，已拒绝执行"
    return None


_HOST_TUPLE = ""
_HOST_TUPLE_READY = False


def _rustc_host_tuple() -> str:
    """The host triple from `PATH`'s rustc. A missing rustc skips the check."""
    global _HOST_TUPLE, _HOST_TUPLE_READY
    if _HOST_TUPLE_READY:
        return _HOST_TUPLE
    _HOST_TUPLE_READY = True
    import shutil
    import subprocess

    rustc = shutil.which("rustc")
    if not rustc:
        return ""
    try:
        proc = subprocess.run(
            [rustc, "-vV"],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for line in (proc.stdout or "").splitlines():
        if line.lower().startswith("host:"):
            _HOST_TUPLE = line.split(":", 1)[1].strip()
            return _HOST_TUPLE
    return ""


def _cargo_runner_env_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    from tiancode.tools.hidden_exec import _env_override

    values = _flag_values(words, "--target")
    triple = values[-1].strip() if values else _rustc_host_tuple()
    if not re.fullmatch(r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)+", triple or ""):
        return None
    key = "CARGO_TARGET_" + triple.upper().replace("-", "_") + "_RUNNER"
    chosen = _env_override(key, assignments, parent)
    if chosen is None or not chosen.strip():
        return None
    return _cargo_value_reason(chosen.strip(), cwd, root, "runner")


def _cargo_chosen_program(
    assignments: Sequence[str],
    parent: Dict[str, str],
    file_value: object,
    primary: str,
    secondary: str = "",
) -> str:
    """The program Cargo runs. An empty environment value disables the file.

    `primary` wins over `secondary`, and either one, even empty, replaces
    the config key. This is how `RUSTC` beats `CARGO_BUILD_RUSTC`, and how
    `RUSTDOC` beats `CARGO_BUILD_RUSTDOC`.
    """
    from tiancode.tools.hidden_exec import _env_override

    chosen = _env_override(primary, assignments, parent)
    if chosen is None and secondary:
        chosen = _env_override(secondary, assignments, parent)
    if chosen is not None:
        return chosen.strip()
    if isinstance(file_value, list):
        return " ".join(str(part) for part in file_value).strip()
    if file_value is None:
        return ""
    return str(file_value).strip()


def _cfg_all_name(name: str) -> bool:
    """True for `cfg(all())`, including the spaces Cargo accepts.

    Any other cfg, and a named triple, stay out: they do not run on a host
    build, and the host triple is not known without calling rustc.
    """
    return re.sub(r"\s+", "", name) == "cfg(all())"


def _cargo_linkers(
    assignments: Sequence[str],
    parent: Dict[str, str],
    build_flags: object,
    cfg_flags: object,
    cfg_linker: object,
) -> List[object]:
    """Linker programs a linking Cargo subcommand would actually run.

    `CARGO_ENCODED_RUSTFLAGS` wins over `RUSTFLAGS`. Either one, even empty,
    replaces `[build].rustflags`. `target.'cfg(all())'.rustflags` replaces the
    build list. `CARGO_BUILD_RUSTFLAGS` is added on top of the file, and an
    empty value adds nothing. The `cfg(all())` `linker` key still runs when
    the flags name a different option.
    """
    from tiancode.tools.hidden_exec import _env_override

    found: List[object] = []
    if cfg_linker is not None:
        found.append(cfg_linker)
    encoded = _env_override("CARGO_ENCODED_RUSTFLAGS", assignments, parent)
    rustflags = _env_override("RUSTFLAGS", assignments, parent)
    extra = _env_override("CARGO_BUILD_RUSTFLAGS", assignments, parent)
    groups: List[Sequence[str]] = []
    if encoded is not None:
        groups.append([part for part in encoded.split("\x1f") if part])
    elif rustflags is not None:
        groups.append(_split_rustflags(rustflags))
    else:
        chosen = cfg_flags if cfg_flags is not None else build_flags
        if chosen is not None:
            groups.append(_flag_list(chosen))
        if extra is not None and extra.strip():
            groups.append(_split_rustflags(extra))
    for group in groups:
        found.extend(_linkers_in_flags(group))
    return found


def _flag_list(value: object) -> List[str]:
    if isinstance(value, list):
        return [str(part) for part in value]
    if isinstance(value, str):
        return _split_rustflags(value)
    return []


def _split_rustflags(text: str) -> List[str]:
    import shlex

    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return text.split()


def _linkers_in_flags(flags: Sequence[str]) -> List[str]:
    found: List[str] = []
    index = 0
    while index < len(flags):
        word = flags[index]
        if word in {"-C", "--codegen"} and index + 1 < len(flags):
            if flags[index + 1].startswith("linker="):
                found.append(flags[index + 1].split("=", 1)[1])
            index += 2
            continue
        for prefix in ("-Clinker=", "--codegen=linker="):
            if word.startswith(prefix):
                found.append(word[len(prefix) :])
                break
        index += 1
    return found


def _cargo_value_reason(
    value: object, cwd: Path, root: Path, kind: str, *, allow_outside: bool = False
) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command

    if isinstance(value, list):
        text = " ".join(str(part) for part in value)
        program = str(value[0]) if value else ""
    else:
        text = str(value or "").strip()
        program = text.split()[0] if text else ""
    if text and is_dangerous_command(text):
        return f"Cargo {kind} 含高危命令，已拒绝执行"
    if not program or not (program.startswith(("./", "/", "../")) or "/" in program):
        return None
    path = _resolve(cwd, program)
    if path.is_symlink():
        return f"Cargo {kind} 是符号链接，已拒绝执行"
    from tiancode.core.path_safety import is_shared_hardlink

    if is_shared_hardlink(path):
        return f"Cargo {kind} 是硬链接，已拒绝执行"
    if not _within(root, path) and not allow_outside:
        return f"Cargo {kind} 越出工作区，已拒绝执行"
    if not path.is_file():
        return None
    body, error = _read_trusted(path)
    if error:
        return f"Cargo {kind} 无法作为普通文件读取，已拒绝执行"
    if body and "\x00" not in body[:1024] and _text_runs_danger(body):
        return f"Cargo {kind} 脚本含高危命令，已拒绝执行"
    return None


def _cargo_subcommand(words: Sequence[str]) -> Tuple[str, str]:
    manifest = ""
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if word == "--":
            rest = words[index + 1 :]
            return (rest[0], manifest) if rest else ("", manifest)
        if word.startswith("-"):
            if name == "--manifest-path":
                manifest = value if eq else (words[index + 1] if index + 1 < len(words) else "")
            if name in _CARGO_VALUES and not eq:
                index += 2
                continue
            index += 1
            continue
        return word, manifest
    return "", manifest


def _cargo_config_files(start: Path, root: Path) -> List[Path]:
    found: List[Path] = []
    current = start if start.is_dir() else start.parent
    while True:
        try:
            current.resolve().relative_to(root)
        except (OSError, ValueError):
            break
        for name in (".cargo/config.toml", ".cargo/config"):
            found.append(current / name)
        if current.resolve() == root:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return found


_COMPILER_QUERY = frozenset({
    "--version", "-dumpmachine", "-dumpversion", "-dumpfullversion",
    "--help", "-help", "-###",
})
_COMPILER_VALUES = frozenset({
    "-o", "-I", "-L", "-D", "-U", "-x", "-include", "-imacros", "-isystem",
    "-idirafter", "-iprefix", "-iwithprefix", "-iwithprefixbefore", "-isysroot",
    "-imultilib", "-aux-info", "-MF", "-MT", "-MQ", "-wrapper", "-specs",
    "-std", "--sysroot", "-T", "-Xlinker", "-Xpreprocessor", "-Xassembler",
})
_COMPILER_MODE = {"-E": "e", "-S": "s", "-c": "c"}


def _compiler_kind(program: str) -> str:
    """`gcc`, `g++`, or `clang` when this argv0 is one of those drivers."""
    name = program.lower()
    if name in {"clang", "clang++"} or name.startswith(("clang-", "clang++-")):
        return "clang"
    if name in {"g++"} or name.startswith("g++-") or name.endswith("-g++"):
        return "g++"
    if name in {"gcc"} or name.startswith("gcc-") or name.endswith("-gcc"):
        return "gcc"
    return ""


def _resolved_compiler_kind(program: str, parent: Dict[str, str]) -> str:
    """Kind for this argv0, following a `cc` or `c++` symlink.

    On some systems those names are clang and `-B` runs `ld`. On others they
    are gcc and `-B` runs `cc1`. The final symlink name selects the driver
    already proved for `gcc` / `clang`. A regular file that is itself named
    `cc` is not a driver: argv0 does not choose a different program.
    """
    kind = _compiler_kind(program)
    if kind or program not in {"cc", "c++"}:
        return kind
    for directory in parent.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        candidate = Path(directory) / program
        try:
            if not candidate.exists() and not candidate.is_symlink():
                continue
        except OSError:
            continue
        if not candidate.is_symlink():
            return ""
        try:
            final = candidate.resolve(strict=True)
        except OSError:
            return ""
        return _compiler_kind(final.name.lower())
    return ""


def _compiler_prefix(raw: str) -> str:
    """Directory prefix gcc and clang actually search.

    Both `-Bdir` and `-Bdir/` find `dir/cc1`. `COMPILER_PATH` entries do too.
    A trailing slash is added when the argument did not bring one.
    """
    text = raw.strip().strip("'\"")
    if text and not text.endswith("/"):
        text += "/"
    return text


def _compiler_scan(words: Sequence[str]) -> Tuple[bool, str, List[str], bool]:
    """`(query, mode, -B prefixes, has_input)`.

    `mode` is `e`, `s`, `c`, or `link`. The last of `-E`, `-S`, and `-c`
    wins. `--version`, `-dumpmachine`, `-dumpversion`, `--help`, and `-###`
    were proved not to run a prefixed program, even when a source file is
    also named. No positional input was proved not to run one either. `-`
    is the stdin source and does run `cc1`.
    """
    prefixes: List[str] = []
    mode = "link"
    query = False
    has_input = False
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            has_input = has_input or any(
                item == "-" or not item.startswith("-") for item in words[index + 1 :]
            )
            break
        if word in _COMPILER_QUERY or word.startswith("--help="):
            query = True
            index += 1
            continue
        if word in _COMPILER_MODE:
            mode = _COMPILER_MODE[word]
            index += 1
            continue
        if word.startswith("-B") and word != "-B":
            prefixes.append(_compiler_prefix(word[2:]))
            index += 1
            continue
        if word == "-B":
            index += 1
            if index < len(words):
                prefixes.append(_compiler_prefix(words[index]))
            index += 1
            continue
        name, eq, _value = word.partition("=")
        if word.startswith("-") and word != "-":
            if not eq and name in _COMPILER_VALUES:
                index += 2
                continue
            index += 1
            continue
        has_input = True
        index += 1
    return query, mode, prefixes, has_input


def _compiler_tools(kind: str, mode: str) -> List[str]:
    """Programs this driver execs from a prefix for this stopping mode.

    `gcc -E` and `-S` run `cc1` only. `-c` adds `as`. A link adds
    `collect2`. `g++` uses `cc1plus` in place of `cc1`. `clang -B` and
    `COMPILER_PATH` run `ld`, and only when linking.
    """
    if kind == "clang":
        return ["ld"] if mode == "link" else []
    compiler = "cc1plus" if kind == "g++" else "cc1"
    if mode in {"e", "s"}:
        return [compiler]
    if mode == "c":
        return [compiler, "as"]
    return [compiler, "as", "collect2"]


def _compiler_will_run(path: Path) -> bool:
    """True when the driver would exec this path and not keep searching.

    A non-executable file is skipped. That was proved: `cc1` without the
    execute bit did not run, and the real compiler still did.
    """
    try:
        if path.is_symlink():
            return os.access(path, os.X_OK)
        if not path.is_file():
            return False
    except OSError:
        return False
    return _executable(path)


def _prefixed_tool(prefix: str, tool: str, cwd: Path) -> Path:
    path = Path(prefix + tool)
    if not path.is_absolute():
        return cwd / path
    return path


def _compiler_tool_reason(path: Path, root: Path) -> Optional[str]:
    from tiancode.core.path_safety import is_shared_hardlink

    if path.is_symlink() or is_shared_hardlink(path):
        if _placed_under(root, path):
            return "编译器前缀里的程序是符号链接，已拒绝执行"
        return None
    text, error = _read_trusted(path)
    if error:
        if _placed_under(root, path):
            return "编译器前缀里的程序无法作为普通文件读取，已拒绝执行"
        return None
    if text and "\x00" not in text[:1024] and _text_runs_danger(text):
        return "编译器前缀里的程序含高危命令，已拒绝执行"
    return None


def _placed_under(root: Path, path: Path) -> bool:
    """True when the path's own name, not its symlink target, is in the workspace."""
    try:
        path.absolute().relative_to(root)
    except ValueError:
        return False
    return True


def _cmake_configure_files(words: Sequence[str]) -> List[str]:
    """Toolchain and project-include files a configure actually reads.

    `cmake -P` does not reach these. `--toolchain` and `-D CMAKE_TOOLCHAIN_FILE`
    both ran `execute_process`, and so did `CMAKE_PROJECT_INCLUDE`,
    `CMAKE_PROJECT_INCLUDE_BEFORE`, and `CMAKE_PROJECT_TOP_LEVEL_INCLUDES`.
    The last assignment of each name wins. A list is split on `;`.
    """
    chosen: Dict[str, str] = {}
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name in {"--toolchain"}:
            payload = value if eq else ""
            if not eq and index + 1 < len(words):
                payload = words[index + 1]
                index += 1
            if payload:
                chosen["CMAKE_TOOLCHAIN_FILE"] = payload
            index += 1
            continue
        if name == "-D" or name.startswith("-D"):
            raw = value if name == "-D" and eq else ""
            if name == "-D" and not eq and index + 1 < len(words):
                raw = words[index + 1]
                index += 1
            elif name.startswith("-D") and name != "-D":
                raw = name[2:] + (("=" + value) if eq else "")
            key, sep, payload = raw.partition("=")
            key = key.split(":", 1)[0].strip()
            if sep and key in {
                "CMAKE_TOOLCHAIN_FILE",
                "CMAKE_PROJECT_INCLUDE",
                "CMAKE_PROJECT_INCLUDE_BEFORE",
                "CMAKE_PROJECT_TOP_LEVEL_INCLUDES",
            }:
                chosen[key] = payload
            index += 1
            continue
        index += 1
    found: List[str] = []
    for key in (
        "CMAKE_TOOLCHAIN_FILE",
        "CMAKE_PROJECT_INCLUDE",
        "CMAKE_PROJECT_INCLUDE_BEFORE",
        "CMAKE_PROJECT_TOP_LEVEL_INCLUDES",
    ):
        raw = chosen.get(key, "")
        for part in raw.split(";"):
            if part.strip():
                found.append(part.strip())
    return found


def _cmake_named_includes(words: Sequence[str], cwd: Path, source_raw: str) -> List[str]:
    """`CMAKE_PROJECT_<NAME>_INCLUDE` files for project() calls configure runs.

    The name comes from the top-level list and from a literal
    `add_subdirectory` that is not inside `if(FALSE)`, `if(0)`, or `if(OFF)`.
    A relative path is the source directory of the `project()` that names it.
    `if(FALSE)`'s `else()` still runs. An unknown `if()` is scanned.
    """
    source = _resolve(cwd, source_raw)
    if source.is_symlink() or not source.is_dir():
        return []
    chosen = _cmake_dash_values(words)
    projects = _cmake_project_dirs(source / "CMakeLists.txt")
    found: List[str] = []
    for name, directory in projects:
        for suffix in ("_INCLUDE_BEFORE", "_INCLUDE"):
            raw = chosen.get(f"CMAKE_PROJECT_{name}{suffix}", "")
            for part in raw.split(";"):
                part = part.strip()
                if not part:
                    continue
                path = Path(part)
                if not path.is_absolute():
                    path = directory / part
                found.append(str(path))
    return found


def _cmake_dash_values(words: Sequence[str]) -> Dict[str, str]:
    chosen: Dict[str, str] = {}
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name == "-D" or name.startswith("-D"):
            raw = value if name == "-D" and eq else ""
            if name == "-D" and not eq and index + 1 < len(words):
                raw = words[index + 1]
                index += 1
            elif name.startswith("-D") and name != "-D":
                raw = name[2:] + (("=" + value) if eq else "")
            key, sep, payload = raw.partition("=")
            key = key.split(":", 1)[0].strip()
            if sep and key.startswith("CMAKE_PROJECT_") and (
                key.endswith("_INCLUDE") or key.endswith("_INCLUDE_BEFORE")
            ):
                if key not in {
                    "CMAKE_PROJECT_INCLUDE",
                    "CMAKE_PROJECT_INCLUDE_BEFORE",
                }:
                    chosen[key] = payload
            index += 1
            continue
        index += 1
    return chosen


# `if(FALSE)`, `if(0)`, and `if(OFF)` were proved not to configure the branch.
# Anything else, including `if(NOT FALSE)` and an unknown condition, is scanned.
_CMAKE_DEAD = frozenset({"false", "0", "off"})


def _cmake_project_dirs(path: Path, *, depth: int = 0, seen: Optional[set] = None) -> List[Tuple[str, Path]]:
    """`(project name, directory of the list that declares it)`."""
    if seen is None:
        seen = set()
    if depth > 8:
        return []
    key = os.path.normpath(str(path))
    if key in seen or path.is_symlink():
        return []
    text, error = _read_trusted(path)
    if error or text is None:
        return []
    seen.add(key)
    directory = path.parent
    names, subs, _languages = _cmake_active_projects(text)
    found = [(name, directory) for name in names]
    for raw in subs:
        if not raw or raw.startswith(("$", "-")) or "{{" in raw:
            continue
        child = Path(raw)
        if not child.is_absolute():
            child = directory / raw
        found.extend(
            _cmake_project_dirs(child / "CMakeLists.txt", depth=depth + 1, seen=seen)
        )
    return found


_CMAKE_LANGS = frozenset({"C", "CXX"})
_CMAKE_PROJECT_SKIP = frozenset({"VERSION", "DESCRIPTION", "HOMEPAGE_URL", "COMPAT_VERSION"})


def _cmake_project_languages(body: str) -> set:
    """Languages one live `project()` enables.

    A bare `project(name)` enables C and C++. `NONE` and `LANGUAGES NONE`
    enable neither. `VERSION` and `DESCRIPTION` are not language names.
    """
    tokens = _cmake_tokens(body)
    if not tokens:
        return set()
    langs: List[str] = []
    saw_keyword = False
    index = 1
    while index < len(tokens):
        upper = tokens[index].upper()
        index += 1
        if upper in _CMAKE_PROJECT_SKIP and index < len(tokens):
            index += 1
            continue
        if upper == "LANGUAGES":
            saw_keyword = True
            continue
        langs.append(upper)
    if not langs and not saw_keyword:
        return set(_CMAKE_LANGS)
    return {lang for lang in langs if lang in _CMAKE_LANGS}


def _cmake_enable_languages(body: str) -> set:
    return {token.upper() for token in _cmake_tokens(body) if token.upper() in _CMAKE_LANGS}


def _cmake_active_projects(text: str) -> Tuple[List[str], List[str], set]:
    """Project names, subdirectory paths, and enabled C/C++ languages.

    `if(FALSE)`, `if(0)`, and `if(OFF)` skip the then-branch. Their `else()`
    runs. `if(TRUE)` and `if(NOT FALSE)` run the then-branch. Any other
    condition is treated as live so a hidden `project()` is not missed.
    Languages come from `project()` and `enable_language()` in this file.
    """
    cleaned = _strip_cmake_comments(text)
    names: List[str] = []
    subs: List[str] = []
    languages: set = set()
    frames: List[Tuple[bool, str]] = []
    index = 0
    limit = len(cleaned)

    def dead() -> bool:
        for then_dead, phase in frames:
            if phase == "then" and then_dead:
                return True
            if phase == "else" and not then_dead:
                return True
        return False

    def skip_space(cursor: int) -> int:
        while cursor < limit and cleaned[cursor].isspace():
            cursor += 1
        return cursor

    def keyword_at(cursor: int) -> Optional[str]:
        cursor = skip_space(cursor)
        match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", cleaned[cursor:])
        if match is None:
            return None
        return match.group(0).lower()

    while index < limit:
        index = skip_space(index)
        if index >= limit:
            break
        word = keyword_at(index)
        if word is None:
            index += 1
            continue
        start = skip_space(index)
        after = start + len(word)
        nxt = skip_space(after)
        if nxt >= limit or cleaned[nxt] != "(":
            index = after
            continue
        body = _balanced(cleaned, nxt + 1)
        if body is None:
            break
        end = nxt + 1 + len(body) + 1
        if word == "if":
            cond = " ".join(body.strip().lower().split())
            # A proved-dead condition skips the then-branch. Anything else,
            # including an unknown condition, is scanned.
            frames.append((cond in _CMAKE_DEAD, "then"))
            index = end
            continue
        if word == "else" and frames:
            then_dead, _phase = frames[-1]
            frames[-1] = (then_dead, "else")
            index = end
            continue
        if word == "endif" and frames:
            frames.pop()
            index = end
            continue
        if not dead() and word == "project":
            name = _cmake_first_arg(body)
            if name:
                names.append(name)
            languages.update(_cmake_project_languages(body))
        elif not dead() and word == "enable_language":
            languages.update(_cmake_enable_languages(body))
        elif not dead() and word == "add_subdirectory":
            raw = _cmake_first_arg(body)
            if raw:
                subs.append(raw)
        index = end
    return names, subs, languages


def _cmake_first_arg(body: str) -> str:
    token = _cmake_tokens(body)
    if not token:
        return ""
    raw = token[0].strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        raw = raw[1:-1]
    if not raw or "$" in raw or raw.startswith("-"):
        return ""
    return raw


def _response_words(text: str) -> List[str]:
    """Arguments in a compiler response file.

    This is libiberty `buildargv`: backslash escapes the next character,
    including inside quotes, and the backslash itself is not kept. `#` is
    not a comment. A response file whose first line was `# comment` still
    ran the `-wrapper` on the next line.
    """
    words: List[str] = []
    buf: List[str] = []
    squote = False
    dquote = False
    escaped = False
    started = False

    def finish() -> None:
        nonlocal started
        if started:
            words.append("".join(buf))
            buf.clear()
            started = False

    for char in text:
        if escaped:
            buf.append(char)
            started = True
            escaped = False
            continue
        if char == "\\":
            escaped = True
            started = True
            continue
        if squote:
            if char == "'":
                squote = False
            else:
                buf.append(char)
            started = True
            continue
        if dquote:
            if char == '"':
                dquote = False
            else:
                buf.append(char)
            started = True
            continue
        if char.isspace():
            finish()
            continue
        if char == "'":
            squote = True
            started = True
            continue
        if char == '"':
            dquote = True
            started = True
            continue
        buf.append(char)
        started = True
    if escaped:
        buf.append("\\")
    finish()
    return words


def _strip_hash_comment(line: str) -> str:
    """Drop a `#` comment that is outside quotes."""
    quote = ""
    kept: List[str] = []
    for char in line:
        if quote:
            kept.append(char)
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
            kept.append(char)
            continue
        if char == "#":
            break
        kept.append(char)
    return "".join(kept)


def _unquote_config(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def _read_command_file(path: Path, root: Path, label: str) -> Tuple[Optional[str], Optional[str]]:
    """`(text, error message)`. A missing file is `(None, None)`.

    A symlink is refused wherever it sits, because the tool would follow it
    and this check will not. A file outside the workspace is read when it is
    a regular file, and ignored when it cannot be read.
    """
    if not path.exists() and not path.is_symlink():
        return None, None
    placed = _placed_under(root, path)
    text, err = _read_trusted(path)
    if err == "link":
        return None, f"{label}是符号链接，已拒绝执行"
    if err == "too-large":
        return None, f"{label}过大，无法确认，已拒绝执行"
    if err or text is None:
        if placed:
            return None, f"{label}无法作为普通文件读取，已拒绝执行"
        return None, None
    return text, None


def _expand_at_files(
    words: Sequence[str], cwd: Path, root: Path, *, depth: int = 0, seen: Optional[set] = None,
) -> Tuple[List[str], Optional[str]]:
    """Expand `@file` the way gcc and clang do, relative to `cwd`.

    A nested `@inner` is also relative to the working directory, not to the
    file that mentioned it. A missing file stays as a literal argument: gcc
    then reports it as an input and does not run a wrapper.
    """
    if seen is None:
        seen = set()
    if depth > 8:
        return [], "编译器响应文件层数过多，已拒绝执行"
    expanded: List[str] = []
    for word in words:
        if not word.startswith("@") or word.startswith("@@") or len(word) < 2:
            expanded.append(word)
            continue
        path = _resolve(cwd, word[1:])
        key = os.path.normpath(str(path))
        if key in seen:
            return [], "编译器响应文件互相引用，已拒绝执行"
        text, err = _read_command_file(path, root, "编译器响应文件")
        if err:
            return [], err
        if text is None:
            expanded.append(word)
            continue
        seen.add(key)
        nested, err = _expand_at_files(
            _response_words(text), cwd, root, depth=depth + 1, seen=seen,
        )
        seen.discard(key)
        if err:
            return [], err
        expanded.extend(nested)
    return expanded, None


def _ccc_substitution(edit: str) -> Optional[Tuple[str, str]]:
    """`(pattern, replacement)` for a `s/pattern/replacement/` edit."""
    if not edit.startswith("s/") or not edit.endswith("/"):
        return None
    body = edit[2:-1]
    pattern: List[str] = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\" and index + 1 < len(body):
            pattern.append(body[index + 1])
            index += 2
            continue
        if char == "/":
            return "".join(pattern), _unescape_slashes(body[index + 1 :])
        pattern.append(char)
        index += 1
    return None


def _unescape_slashes(text: str) -> str:
    kept: List[str] = []
    index = 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text):
            kept.append(text[index + 1])
            index += 2
            continue
        kept.append(text[index])
        index += 1
    return "".join(kept)


def _apply_ccc(words: Sequence[str], override: str) -> List[str]:
    """Apply clang's `CCC_OVERRIDE_OPTIONS` edits.

    A leading `#` only hides clang's own debug line. `^arg` inserts after
    argv0, `+arg` appends, `xARG` deletes an exact argument, `XARG` also
    deletes the following one, `O2` drops `-O`/`-W` flags and appends `-O2`,
    and `s/old/new/` replaces the first match in each later argument.
    Spaces separate edits. Quotes are not special.
    """
    text = override[1:] if override.startswith("#") else override
    if not text:
        return list(words)
    args = list(words)
    for edit in text.split(" "):
        if not edit:
            continue
        kind = edit[0]
        payload = edit[1:]
        if kind == "^":
            args.insert(1, payload)
            continue
        if kind == "+":
            args.append(payload)
            continue
        if kind == "s":
            parts = _ccc_substitution(edit)
            if parts is None:
                continue
            pattern, replacement = parts
            try:
                compiled = re.compile(pattern)
            except re.error:
                continue
            for index in range(1, len(args)):
                args[index] = compiled.sub(lambda _match: replacement, args[index], count=1)
            continue
        if kind in {"x", "X"}:
            index = 1
            while index < len(args):
                if args[index] != payload:
                    index += 1
                    continue
                del args[index]
                if kind == "X" and index < len(args):
                    del args[index]
            continue
        if kind == "O":
            index = 1
            while index < len(args):
                arg = args[index]
                if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1 and arg[1] in {"O", "W"}:
                    del args[index]
                    continue
                index += 1
            if payload:
                args.append("-O" + payload)
    return args


def _clang_config_words(text: str) -> List[str]:
    """Arguments in a clang config file. `#` comments are removed first.

    A config whose only `-B` sat in a `#` comment did not run `ld`.
    """
    lines = [_strip_hash_comment(line) for line in text.splitlines()]
    return _response_words("\n".join(lines))


def _load_clang_config(
    raw: str,
    cwd: Path,
    root: Path,
    *,
    depth: int,
    seen: set,
) -> Tuple[List[str], List[str], List[str], Optional[str]]:
    """Arguments from one clang `--config` file, including its `@` includes.

    An `@name` inside the file is another config next to that file, not a
    response file in the working directory. Only the `=` form of `--ld-path`
    and `-fuse-ld` runs; a split flag is an unknown argument and is ignored.
    """
    if depth > 8:
        return [], [], [], "clang 配置文件层数过多，已拒绝执行"
    path = _resolve(cwd, raw)
    key = os.path.normpath(str(path))
    if key in seen:
        return [], [], [], "clang 配置文件互相引用，已拒绝执行"
    text, err = _read_command_file(path, root, "clang 配置文件")
    if err:
        return [], [], [], err
    if text is None:
        return [], [], [], None
    seen.add(key)
    words = _clang_config_words(text)
    folder = path.parent
    expanded: List[str] = []
    ld_paths: List[str] = []
    fuses: List[str] = []
    for word in words:
        if word.startswith("@") and not word.startswith("@@") and len(word) > 1:
            nested, nested_ld, nested_fuse, err = _load_clang_config(
                word[1:], folder, root, depth=depth + 1, seen=seen,
            )
            if err:
                return [], [], [], err
            expanded.extend(nested)
            ld_paths.extend(nested_ld)
            fuses.extend(nested_fuse)
            continue
        expanded.append(word)
        name, eq, value = word.partition("=")
        if not eq:
            continue
        if name == "--ld-path":
            ld_paths.append(value)
        elif name == "-fuse-ld":
            fuses.append(value)
    seen.discard(key)
    return expanded, ld_paths, fuses, None


def _apply_clang_configs(
    words: Sequence[str], cwd: Path, root: Path, *, depth: int = 0,
) -> Tuple[List[str], List[str], List[str], Optional[str]]:
    """Splice `--config` files into the argument list. The later file wins."""
    if depth > 8:
        return [], [], [], "clang 配置文件层数过多，已拒绝执行"
    expanded: List[str] = []
    ld_paths: List[str] = []
    fuses: List[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name != "--config":
            expanded.append(word)
            index += 1
            continue
        if eq:
            raw = value
            index += 1
        elif index + 1 < len(words):
            raw = words[index + 1]
            index += 2
        else:
            return [], [], [], "clang 配置文件路径无法确认，已拒绝执行"
        loaded, loaded_ld, loaded_fuse, err = _load_clang_config(raw, cwd, root, depth=0, seen=set())
        if err:
            return [], [], [], err
        nested, nested_ld, nested_fuse, err = _apply_clang_configs(loaded, cwd, root, depth=depth + 1)
        if err:
            return [], [], [], err
        expanded.extend(nested)
        ld_paths.extend(loaded_ld)
        ld_paths.extend(nested_ld)
        fuses.extend(loaded_fuse)
        fuses.extend(nested_fuse)
    return expanded, ld_paths, fuses, None


def _program_text_reason(raw: str, cwd: Path, root: Path, what: str) -> Optional[str]:
    """Refuse when this program string, or a workspace script it names, is dangerous."""
    from tiancode.tools.execution import is_dangerous_command

    text = raw.strip()
    if not text:
        return None
    if is_dangerous_command(text):
        return f"{what}会执行高危命令，已拒绝执行"
    path = _resolve(cwd, text.split()[0])
    if not path.exists() and not path.is_symlink():
        return None
    # A non-executable file is not exec'd. A symlink is refused instead of followed.
    if not path.is_symlink() and not _executable(path):
        return None
    try:
        with path.open("rb") as handle:
            if b"\x00" in handle.read(1024):
                return None
    except OSError:
        pass
    body, err = _read_command_file(path, root, what)
    if err:
        return err
    if body and _text_runs_danger(body):
        return f"{what}会执行高危命令，已拒绝执行"
    return None


def _last_attached(words: Sequence[str], name: str) -> Optional[str]:
    """The last `name=value` on this argv. A flag without `=` is not a value.

    Clang rejects `-fuse-ld path` and `--ld-path path`. The `=` form runs.
    None means the flag was absent. An empty value was present.
    """
    found: Optional[str] = None
    for word in words[1:]:
        key, eq, value = word.partition("=")
        if key == name and eq:
            found = value
    return found


def _specs_linker_program(text: str) -> str:
    """The last `*linker` program in a gcc specs file.

    A token that contains `%` is spec syntax, not a program. `*cc1` is an
    extra filename for cc1 and is not executed.
    """
    current = ""
    chunks: List[str] = []
    chosen = ""

    def finish() -> None:
        nonlocal chosen, chunks
        if current == "linker":
            body = " ".join(chunks).strip()
            tokens = body.split()
            # The whole spec line is the linker command. `rm` alone is not
            # dangerous; `rm -rf /` is. A `%` token is spec syntax.
            if tokens and "%" not in tokens[0]:
                chosen = body
        chunks = []

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("*") and ":" in stripped:
            finish()
            name, _sep, rest = stripped[1:].partition(":")
            current = name.strip().lower()
            chunks = [rest] if rest.strip() else []
            continue
        if current:
            chunks.append(line)
    finish()
    return chosen


def _gcc_specs_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """Refuse `*linker` from `-specs` when gcc or g++ will link.

    `gcc -c` does not run it. A query (`--version`) does not either. The last
    specs file that names a linker wins. Clang does not use this path.
    """
    query, mode, _prefixes, has_input = _compiler_scan(words)
    if query or not has_input or mode != "link":
        return None
    chosen = ""
    for raw in _flag_values(words, "-specs"):
        path = _resolve(cwd, raw)
        text, err = _read_command_file(path, root, "gcc 的 specs")
        if err:
            return err
        if not text:
            continue
        program = _specs_linker_program(text)
        if program:
            chosen = program
    if not chosen:
        return None
    return _program_text_reason(chosen, cwd, root, "gcc 的 specs 链接器")


def _compiler_launch_reason(
    kind: str,
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    """Hidden compiler options after `@file`, clang config, and `CCC_OVERRIDE_OPTIONS`.

    Response files are expanded first. Clang then applies `CCC_OVERRIDE_OPTIONS`,
    which was proved to delete a `-c` that came from `@file` and not a `-c`
    that came from `--config`. `--config` is read after that. `--ld-path=`
    is the linker when it is set, including from the command line, and it
    wins over `-fuse-ld=`. A command-line value wins over the config file.
    Either runs only when clang is linking.
    """
    from tiancode.tools.hidden_exec import _compiler_wrappers, _env_override

    expanded, err = _expand_at_files(words, cwd, root)
    if err:
        return err
    if kind == "clang":
        override = _env_override("CCC_OVERRIDE_OPTIONS", assignments, parent)
        if override:
            expanded = _apply_ccc(expanded, override)
            expanded, err = _expand_at_files(expanded, cwd, root)
            if err:
                return err
        cli_ld = _last_attached(expanded, "--ld-path")
        cli_fuse = _last_attached(expanded, "-fuse-ld")
        expanded, config_ld, config_fuse, err = _apply_clang_configs(expanded, cwd, root)
        if err:
            return err
    else:
        cli_ld = None
        cli_fuse = None
        config_ld = []
        config_fuse = []
    if kind != "clang":
        for extra in _compiler_wrappers(expanded):
            reason = _program_text_reason(extra, cwd, root, "编译器的 -wrapper")
            if reason:
                return reason
    prefix = _compiler_prefix_reason(kind, expanded, assignments, cwd, root, parent)
    if prefix:
        return prefix
    if kind != "clang":
        return _gcc_specs_reason(expanded, cwd, root)
    query, mode, _prefixes, has_input = _compiler_scan(expanded)
    if query or not has_input or mode != "link":
        return None
    # `--ld-path=` is the linker whenever it is set. `-fuse-ld=` runs only
    # when no `--ld-path=` was set. The command line wins over `--config`.
    ld_path = cli_ld if cli_ld is not None else (config_ld[-1] if config_ld else None)
    fuse = cli_fuse if cli_fuse is not None else (config_fuse[-1] if config_fuse else None)
    chosen = ld_path if ld_path is not None else fuse
    if chosen is None:
        return None
    return _program_text_reason(chosen, cwd, root, "编译器的链接器")


def _script_present(scripts: Dict[str, object], name: str) -> bool:
    body = scripts.get(name)
    return isinstance(body, str) and bool(body.strip())


def _package_runs_named_scripts(base: Path, names: Sequence[str]) -> Tuple[bool, Optional[str]]:
    """Whether any of these package.json scripts will actually start.

    `npm test` with no `test` script exits before `pretest`. An install
    lifecycle runs whichever of its scripts exist, so any one of them counts.
    """
    text, err = _read_trusted(base / "package.json")
    if err == "link":
        return False, "package.json 是符号链接，已拒绝执行"
    if err:
        return False, "package.json 无法作为普通文件读取，已拒绝执行"
    if text is None:
        return False, None
    try:
        import json

        data = json.loads(text)
    except json.JSONDecodeError:
        return False, None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return False, None
    if (
        len(names) == 3
        and names[0] == f"pre{names[1]}"
        and names[2] == f"post{names[1]}"
    ):
        return _script_present(scripts, names[1]), None
    return any(_script_present(scripts, name) for name in names), None


def _npmrc_script_shell(text: str) -> Tuple[bool, str]:
    seen = False
    found = ""
    for raw in text.splitlines():
        line = _strip_hash_comment(raw).strip()
        if not line or line.startswith(";"):
            continue
        name, sep, value = line.partition("=")
        if sep and name.strip().lower() == "script-shell":
            seen = True
            found = _unquote_config(value)
    return seen, found


def _yarnrc_script_shell(text: str) -> Tuple[bool, str]:
    """Yarn 1's `script-shell <path>` line. `--script-shell` in this file did not run."""
    seen = False
    found = ""
    for raw in text.splitlines():
        line = _strip_hash_comment(raw).strip()
        if not line or line.startswith("--"):
            continue
        if not line.startswith("script-shell"):
            continue
        rest = line[len("script-shell") :]
        if rest[:1] not in {"", " ", "\t", "="}:
            continue
        if rest[:1] == "=":
            rest = rest[1:]
        seen = True
        found = _unquote_config(rest)
    return seen, found


def _rc_script_shell(path: Path, kind: str) -> Tuple[Optional[str], Optional[str]]:
    """`(value, error)`. None value means the file does not set `script-shell`."""
    if not path.exists() and not path.is_symlink():
        return None, None
    text, err = _read_trusted(path)
    if err == "link":
        return None, f"{path.name} 是符号链接，已拒绝执行"
    if err or text is None:
        return None, f"{path.name} 无法作为普通文件读取，已拒绝执行"
    seen, value = _yarnrc_script_shell(text) if kind == "yarn" else _npmrc_script_shell(text)
    if not seen:
        return None, None
    return value, None


def _manager_script_shell(
    program: str, words: Sequence[str], assignments: Sequence[str], parent: Dict[str, str],
) -> Optional[str]:
    """The shell flag or environment value, when this command sets one.

    npm accepts `--script-shell` after the script name. pnpm only accepts it
    before the subcommand, including `--config.script-shell`. An empty string
    is a value the command set.
    """
    from tiancode.tools.hidden_exec import _env_override

    args = list(words[1:])
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        if name == "--script-shell" or (program == "pnpm" and name == "--config.script-shell"):
            if eq:
                return value
            if index + 1 < len(args):
                return args[index + 1]
            return ""
        if program == "pnpm" and not word.startswith("-"):
            break
        index += 1
    if program == "yarn":
        return None
    # An empty environment value does not turn the shell off. `.npmrc` still runs.
    # An empty command-line flag does turn it off, and that already returned above.
    env = _env_override("npm_config_script_shell", assignments, parent)
    return env or None


def _script_shell_reason(
    program: str,
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    """Refuse `script-shell` when a package script would actually run under it.

    Yarn reads `.yarnrc` ahead of `npm_config_script_shell`, and that variable
    ahead of `.npmrc`. npm and pnpm do the opposite: the flag, then the
    variable, then `.npmrc` in the package directory. A parent `.npmrc` is
    not read. `npm --version` and an install with no lifecycle scripts do
    not run the shell.
    """
    from tiancode.tools.execution import _parse_package_scripts

    parsed = _parse_package_scripts(" ".join(words))
    if parsed is None:
        return None
    prefix, unscoped, names = parsed
    if unscoped or not names or names == ["*"]:
        return None
    if prefix == "":
        return "包脚本命令的 --prefix/--cwd 无法确认仍在工作区内，已拒绝执行"
    base = cwd if prefix is None else _resolve(cwd, prefix)
    if not _within(root, base):
        return "包脚本命令的 --prefix/--cwd 越出工作区，已拒绝执行"
    runs, err = _package_runs_named_scripts(base, names)
    if err:
        return err
    if not runs:
        return None
    chosen = _manager_script_shell(program, words, assignments, parent)
    if program == "yarn" and chosen is None:
        yarn_value, yarn_err = _rc_script_shell(base / ".yarnrc", "yarn")
        if yarn_err:
            return yarn_err
        if yarn_value:
            chosen = yarn_value
        else:
            from tiancode.tools.hidden_exec import _env_override

            # A blank `script-shell` line does not stick. The environment still runs.
            env = _env_override("npm_config_script_shell", assignments, parent)
            if env:
                chosen = env
    if chosen is None:
        file_value, file_err = _rc_script_shell(base / ".npmrc", "npm")
        if file_err:
            return file_err
        chosen = file_value
    if chosen is None:
        return None
    return _program_text_reason(chosen, base, root, "包管理器的 script-shell")


def _npmrc_node_options(text: str) -> str:
    """The last `node-options` value. An absent key is an empty string."""
    found = ""
    seen = False
    for raw in text.splitlines():
        line = _strip_hash_comment(raw).strip()
        if not line or line.startswith(";"):
            continue
        name, sep, value = line.partition("=")
        if sep and name.strip().lower() == "node-options":
            seen = True
            found = _unquote_config(value)
    return found if seen else ""


def _running_script_bodies(base: Path, names: Sequence[str]) -> Tuple[List[str], Optional[str]]:
    """Bodies of the package.json scripts this invocation will start."""
    text, err = _read_trusted(base / "package.json")
    if err == "link":
        return [], "package.json 是符号链接，已拒绝执行"
    if err:
        return [], "package.json 无法作为普通文件读取，已拒绝执行"
    if text is None:
        return [], None
    try:
        import json

        data = json.loads(text)
    except json.JSONDecodeError:
        return [], None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return [], None
    selected = list(names)
    if (
        len(names) == 3
        and names[0] == f"pre{names[1]}"
        and names[2] == f"post{names[1]}"
    ):
        if not _script_present(scripts, names[1]):
            return [], None
    found: List[str] = []
    for name in selected:
        body = scripts.get(name)
        if isinstance(body, str) and body.strip():
            found.append(body)
    return found, None


def _body_invokes_node(body: str) -> bool:
    """True when a command word is `node` or `nodejs`, not a mention of the name."""
    from tiancode.tools.execution import (
        _peel_prefixes,
        _pipe_parts,
        _quote_aware_segments,
        _split_words,
        _unquote_shell_word,
    )

    for segment in _quote_aware_segments(body):
        for part in _pipe_parts(segment):
            peeled = _peel_prefixes(_split_words(part.strip()))
            if peeled is None:
                continue
            _assignments, command = peeled
            if not command:
                continue
            name = Path(_unquote_shell_word(command[0])).name
            if name in {"node", "nodejs"}:
                return True
    return False


def _node_option_modules(value: str) -> List[str]:
    """Paths named by `--require` or `--import` in a node-options string."""
    from tiancode.tools.execution import _NODE_LOAD

    found: List[str] = []
    for match in _NODE_LOAD.finditer(value):
        target = match.group(3).strip().strip("'\"")
        if target:
            found.append(target)
    return found


def _node_options_reason(
    program: str, words: Sequence[str], cwd: Path, root: Path
) -> Optional[str]:
    """Refuse `--require` / `--import` when a script that runs is `node`.

    npm's `--node-options` replaces the project `.npmrc`. pnpm was proved for
    the file only. Yarn 1 does not apply `node-options`. A script of `true`
    does not load the module, so a dangerous file stays allowed.
    """
    from tiancode.tools.command_scan import executed_literals
    from tiancode.tools.execution import _parse_package_scripts, is_dangerous_command

    if program not in {"npm", "pnpm"}:
        return None
    parsed = _parse_package_scripts(" ".join(words))
    if parsed is None:
        return None
    prefix, unscoped, names = parsed
    if unscoped or not names or names == ["*"]:
        return None
    if prefix == "":
        return "包脚本命令的 --prefix/--cwd 无法确认仍在工作区内，已拒绝执行"
    base = cwd if prefix is None else _resolve(cwd, prefix)
    if not _within(root, base):
        return "包脚本命令的 --prefix/--cwd 越出工作区，已拒绝执行"
    bodies, err = _running_script_bodies(base, names)
    if err:
        return err
    if not any(_body_invokes_node(body) for body in bodies):
        return None
    chosen: Optional[str] = None
    if program == "npm":
        cli = _flag_values(words, "--node-options")
        if cli:
            chosen = cli[-1]
    if chosen is None:
        text, file_err = _read_trusted(base / ".npmrc")
        if file_err == "link":
            return "包管理器的 .npmrc 是符号链接，已拒绝执行"
        if file_err:
            return "包管理器的 .npmrc 无法作为普通文件读取，已拒绝执行"
        if text:
            chosen = _npmrc_node_options(text)
    if not chosen:
        return None
    for raw in _node_option_modules(chosen):
        path = _resolve(base, raw)
        module, read_err = _read_command_file(path, root, "node-options 加载的文件")
        if read_err:
            return read_err
        if not module:
            continue
        for piece in executed_literals("node", module):
            if is_dangerous_command(piece):
                return "包脚本的 node-options 会执行高危命令，已拒绝执行"
    return None


_ANSIBLE_VALUES = frozenset({
    "-i", "--inventory", "-e", "--extra-vars", "-t", "--tags", "--skip-tags",
    "-l", "--limit", "-f", "--forks", "--vault-password-file", "--vault-id",
    "-M", "--module-path", "-c", "--connection", "-u", "--user",
    "--start-at-task", "--private-key", "--timeout", "-T",
    "--become-method", "--become-user", "--ssh-common-args", "--ssh-extra-args",
    "--sftp-extra-args", "--scp-extra-args", "-k", "-K",
})
_ANSIBLE_SKIP_TASKS = frozenset({
    "--syntax-check", "--list-tasks", "--list-tags", "--list-hosts", "--check", "-C",
})
_ANSIBLE_MODULES = frozenset({"command", "shell", "raw", "script"})


def _ansible_entries(raw: str) -> List[str]:
    """Inventory files from a command-line `-i` value.

    Any comma makes `-i` a host list. `ansible-playbook -i env.sh,` and
    `-i cfg.sh,env.sh` ran neither script, and they did not fall back to
    ansible.cfg.
    """
    text = raw.strip().strip("'\"")
    if not text or "," in text:
        return []
    return [text]


def _env_inventory_paths(raw: str) -> List[str]:
    """File sources named by `ANSIBLE_INVENTORY`. Empty pieces are not files."""
    return [part.strip().strip("'\"") for part in raw.split(",") if part.strip().strip("'\"")]


def _ansible_cli(words: Sequence[str]) -> Tuple[Optional[List[str]], List[str], bool, bool]:
    """`(inventory or None, playbooks, skip tasks, help only)`.

    None inventory means the command did not pass `-i`. `--syntax-check`,
    `--list-*`, and `--check` do not run tasks. They still load inventory.
    """
    inventory: List[str] = []
    saw_inventory = False
    playbooks: List[str] = []
    skip = False
    help_only = False
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            playbooks.extend(words[index + 1 :])
            break
        if word in {"--help", "-h", "--version"}:
            help_only = True
            index += 1
            continue
        if word in _ANSIBLE_SKIP_TASKS:
            skip = True
            index += 1
            continue
        name, eq, value = word.partition("=")
        if name in {"-i", "--inventory"}:
            saw_inventory = True
            if eq:
                payload = value
                index += 1
            elif index + 1 < len(words):
                payload = words[index + 1]
                index += 2
            else:
                payload = ""
                index += 1
            inventory.extend(_ansible_entries(payload))
            continue
        if word.startswith("-") and word != "-":
            index += 1
            if not eq and name in _ANSIBLE_VALUES and index < len(words) and not words[index].startswith("-"):
                index += 1
            continue
        playbooks.append(word)
        index += 1
    return (inventory if saw_inventory else None), playbooks, skip, help_only


def _ansible_cfg_path(
    assignments: Sequence[str], parent: Dict[str, str], cwd: Path, root: Path,
) -> Tuple[Optional[Path], Optional[str]]:
    from tiancode.tools.hidden_exec import _env_override

    raw = _env_override("ANSIBLE_CONFIG", assignments, parent)
    # An empty value or a missing file does not hide ansible.cfg.
    if raw and raw.strip():
        path = _resolve(cwd, raw.strip())
        if path.exists() or path.is_symlink():
            return path, None
    current = cwd
    while True:
        candidate = current / "ansible.cfg"
        if candidate.exists() or candidate.is_symlink():
            return candidate, None
        if current == root or current.parent == current:
            return None, None
        try:
            current.relative_to(root)
        except ValueError:
            return None, None
        parent_dir = current.parent
        try:
            parent_dir.relative_to(root)
        except ValueError:
            return None, None
        current = parent_dir


def _ansible_cfg_inventory(path: Path, root: Path) -> Tuple[List[str], Optional[str]]:
    import configparser

    text, err = _read_command_file(path, root, "Ansible 配置")
    if err:
        return [], err
    if text is None:
        return [], None
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return [], "Ansible 配置无法解析，已拒绝执行"
    if not parser.has_option("defaults", "inventory"):
        return [], None
    return _ansible_entries(parser.get("defaults", "inventory")), None


def _inventory_sources(
    words: Sequence[str],
    assignments: Sequence[str],
    parent: Dict[str, str],
    cwd: Path,
    root: Path,
) -> Tuple[List[str], Optional[str]]:
    """CLI `-i` replaces every other inventory. A real env value does too.

    `ANSIBLE_INVENTORY=a.sh` left the cfg script unrun. A comma-separated list
    without a trailing comma did the same and ran each named file.
    A trailing comma still ran ansible.cfg, the named files, and other
    executable scripts in the working directory. An empty
    `ANSIBLE_INVENTORY` or a missing `ANSIBLE_CONFIG` still read ansible.cfg.
    """
    from tiancode.tools.hidden_exec import _env_override

    cli, _playbooks, _skip, help_only = _ansible_cli(words)
    if help_only:
        return [], None
    if cli is not None:
        return cli, None
    sources: List[str] = []
    use_cfg = True
    env = _env_override("ANSIBLE_INVENTORY", assignments, parent)
    if env:
        use_cfg = env.strip().endswith(",")
        sources.extend(_env_inventory_paths(env))
        if use_cfg:
            sources.append(".")
    if not use_cfg:
        return sources, None
    cfg, err = _ansible_cfg_path(assignments, parent, cwd, root)
    if err:
        return [], err
    if cfg is not None:
        found, err = _ansible_cfg_inventory(cfg, root)
        if err:
            return [], err
        sources.extend(found)
    return sources, None


def _inventory_file_reason(path: Path, root: Path, depth: int = 0) -> Optional[str]:
    """An executable inventory file is a script. A directory runs the scripts under it.

    Nested directories run too. A non-executable file, including an ini inventory,
    is not executed.
    """
    if depth > 8:
        return "Ansible 清单目录层数过多，已拒绝执行"
    if path.is_symlink():
        return "Ansible 清单脚本是符号链接，已拒绝执行"
    from tiancode.core.path_safety import is_shared_hardlink

    if is_shared_hardlink(path):
        return "Ansible 清单脚本是硬链接，已拒绝执行"
    if path.is_dir():
        try:
            entries = sorted(path.iterdir())
        except OSError:
            return "Ansible 清单目录无法读取，已拒绝执行"
        if len(entries) > 64:
            return "Ansible 清单目录条目过多，已拒绝执行"
        for child in entries:
            if child.is_symlink() or is_shared_hardlink(child):
                if _executable(child):
                    return "Ansible 清单脚本是符号链接，已拒绝执行"
                continue
            if child.is_dir() or (child.is_file() and _executable(child)):
                reason = _inventory_file_reason(child, root, depth + 1)
                if reason:
                    return reason
        return None
    if not path.is_file() or not _executable(path):
        return None
    body, err = _read_command_file(path, root, "Ansible 清单脚本")
    if err:
        return err
    if body and _text_runs_danger(body):
        return "Ansible 清单脚本会执行高危命令，已拒绝执行"
    return None


def _ansible_module(key: str) -> str:
    return key.split(".")[-1].lower()


def _when_off(node: dict) -> bool:
    return node.get("when") is False


def _task_can_notify(task: dict) -> bool:
    """Whether this task notifies handlers.

    `changed_when: false` does not. A plain `debug` task does not either.
    `debug` with `changed_when: true` does, and so does `copy` or `command`.
    """
    if task.get("changed_when") is False:
        return False
    leaves = [
        _ansible_module(key)
        for key in task
        if isinstance(key, str)
    ]
    if "debug" in leaves and not any(leaf in _ANSIBLE_MODULES for leaf in leaves):
        return "changed_when" in task
    return True


def _notify_names(node: dict) -> List[str]:
    raw = node.get("notify")
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    if isinstance(raw, list):
        return [item.strip() for item in raw if isinstance(item, str) and item.strip()]
    return []


def _module_strings(module: str, value: object) -> List[str]:
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        if module == "script":
            return [item for item in value if item.strip()]
        return [" ".join(value)]
    if isinstance(value, dict):
        command = value.get("cmd")
        if isinstance(command, str) and command.strip():
            return [command.strip()]
        argv = value.get("argv")
        if isinstance(argv, list) and argv and all(isinstance(item, str) for item in argv):
            return [" ".join(argv)]
        raw = value.get("_raw_params")
        if isinstance(raw, str) and raw.strip():
            return [raw.strip()]
        file_name = value.get("file") or value.get("cmd")
        if module == "script" and isinstance(file_name, str) and file_name.strip():
            return [file_name.strip()]
    return []


def _ansible_task_commands(task: dict) -> List[Tuple[str, str]]:
    """`(module, text)` this task would run, including `local_action` and `action`.

    `shell` `executable` is a program, proved for the dict form and for
    `args.executable`. The `command` module ignores `executable`.
    """
    found: List[Tuple[str, str]] = []
    task_args = task.get("args") if isinstance(task.get("args"), dict) else {}
    for key, value in task.items():
        if not isinstance(key, str):
            continue
        module = _ansible_module(key)
        parsed_module = ""
        texts: List[str] = []
        executable = ""
        if module in {"local_action", "action"}:
            parsed = _parse_ansible_action(value)
            if parsed is None:
                continue
            parsed_module, texts, executable = parsed
        elif module in _ANSIBLE_MODULES:
            parsed_module = module
            texts = _module_strings(module, value)
            if module == "shell":
                executable = _ansible_executable(value) or str(task_args.get("executable") or "")
        else:
            continue
        for text in texts:
            found.append((parsed_module, text))
        if parsed_module == "shell" and executable.strip():
            found.append(("shell-executable", executable.strip()))
    return found


def _parse_ansible_action(value: object) -> Optional[Tuple[str, List[str], str]]:
    if isinstance(value, str):
        parts = value.split(None, 1)
        if not parts:
            return None
        module = _ansible_module(parts[0])
        if module not in _ANSIBLE_MODULES:
            return None
        text = parts[1].strip() if len(parts) > 1 else ""
        return module, ([text] if text else []), ""
    if not isinstance(value, dict):
        return None
    raw_module = value.get("module")
    if not isinstance(raw_module, str) or not raw_module.strip():
        return None
    module = _ansible_module(raw_module)
    if module not in _ANSIBLE_MODULES:
        return None
    args = value.get("args", value)
    payload = args if args is not value else {
        key: item for key, item in value.items() if key != "module"
    }
    texts = _module_strings(module, payload)
    executable = _ansible_executable(value) if module == "shell" else ""
    return module, texts, executable


def _ansible_executable(value: object) -> str:
    if not isinstance(value, dict):
        return ""
    direct = value.get("executable")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    args = value.get("args")
    if isinstance(args, dict):
        nested = args.get("executable")
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
    return ""


def _handler_labels(task: dict) -> List[str]:
    """Names and listen topics a handler answers. A notify matches either."""
    labels: List[str] = []
    name = task.get("name")
    if isinstance(name, str) and name.strip():
        labels.append(name.strip())
    listen = task.get("listen")
    if isinstance(listen, str) and listen.strip():
        labels.append(listen.strip())
    elif isinstance(listen, list):
        labels.extend(item.strip() for item in listen if isinstance(item, str) and item.strip())
    return labels


def _follow_ansible_file(
    raw: str,
    base: Path,
    root: Path,
    commands: List[Tuple[str, str, Path]],
    notifies: List[str],
    handler_defs: List[Tuple[List[str], str, str, Path]],
    *,
    depth: int,
    seen: set,
    check_mode: bool,
    handlers_only: bool = False,
) -> Optional[str]:
    if not raw.strip() or "{{" in raw:
        return None
    path = raw if Path(raw).is_absolute() else base / raw
    if path.is_symlink():
        return "Ansible 任务文件是符号链接，已拒绝执行"
    if not path.exists():
        return None
    if not _within(root, path):
        return "Ansible 任务文件越出工作区，已拒绝执行"
    return _read_ansible_tasks(
        path, root, commands, notifies, handler_defs,
        depth=depth, seen=seen, check_mode=check_mode, handlers_only=handlers_only,
    )


def _role_name(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("name", "role"):
            raw = value.get(key)
            if isinstance(raw, str):
                return raw.strip()
    return ""


def _walk_role(
    name: str,
    base: Path,
    root: Path,
    commands: List[Tuple[str, str, Path]],
    notifies: List[str],
    handler_defs: List[Tuple[List[str], str, str, Path]],
    *,
    depth: int,
    seen: set,
    check_mode: bool,
) -> Optional[str]:
    if not name or "{{" in name or "/" in name or name.startswith("."):
        return None
    role = base / "roles" / name
    for folder in ("tasks", "handlers"):
        err = _read_ansible_tasks(
            role / folder / "main.yml",
            root,
            commands,
            notifies,
            handler_defs,
            depth=depth,
            seen=seen,
            check_mode=check_mode,
            handlers_only=(folder == "handlers"),
        )
        if err:
            return err
    return None


def _walk_task_list(
    tasks: object,
    base: Path,
    root: Path,
    commands: List[Tuple[str, str, Path]],
    notifies: List[str],
    handler_defs: List[Tuple[List[str], str, str, Path]],
    *,
    depth: int,
    seen: set,
    check_mode: bool,
    handlers_only: bool,
) -> Optional[str]:
    if not isinstance(tasks, list):
        return None
    for task in tasks:
        if not isinstance(task, dict) or _when_off(task):
            continue
        for key in ("include_tasks", "import_tasks", "include", "import_playbook"):
            if key not in task:
                continue
            raw = task.get(key)
            if isinstance(raw, dict):
                raw = raw.get("file") or raw.get("name")
            if isinstance(raw, str):
                err = _follow_ansible_file(
                    raw, base, root, commands, notifies, handler_defs,
                    depth=depth + 1, seen=seen, check_mode=check_mode, handlers_only=handlers_only,
                )
                if err:
                    return err
        for key in ("include_role", "import_role"):
            if key in task:
                err = _walk_role(
                    _role_name(task.get(key)), base, root, commands, notifies, handler_defs,
                    depth=depth + 1, seen=seen, check_mode=check_mode,
                )
                if err:
                    return err
        for key in ("block", "rescue", "always"):
            if key in task:
                err = _walk_task_list(
                    task.get(key), base, root, commands, notifies, handler_defs,
                    depth=depth + 1, seen=seen, check_mode=check_mode, handlers_only=handlers_only,
                )
                if err:
                    return err
        entries = _ansible_task_commands(task)
        if entries and check_mode:
            continue
        if not handlers_only:
            if not check_mode:
                for module, text in entries:
                    commands.append((module, text, base))
            if _task_can_notify(task):
                notifies.extend(_notify_names(task))
            continue
        if check_mode:
            continue
        labels = _handler_labels(task)
        if not labels:
            continue
        for module, text in entries:
            handler_defs.append((labels, module, text, base))
    return None


def _read_ansible_tasks(
    path: Path,
    root: Path,
    commands: List[Tuple[str, str, Path]],
    notifies: List[str],
    handler_defs: List[Tuple[List[str], str, str, Path]],
    *,
    depth: int,
    seen: set,
    check_mode: bool,
    handlers_only: bool = False,
) -> Optional[str]:
    if depth > 8:
        return "Ansible 任务文件层数过多，已拒绝执行"
    key = os.path.normpath(str(path))
    if key in seen:
        return None
    if not path.exists() and not path.is_symlink():
        return None
    text, err = _read_command_file(path, root, "Ansible 任务文件")
    if err:
        return err
    if text is None:
        return None
    seen.add(key)
    try:
        import yaml

        documents = list(yaml.safe_load_all(text))
    except Exception:
        seen.discard(key)
        return _ansible_line_reason(text)
    base = path.parent
    for doc in documents:
        nodes = doc if isinstance(doc, list) else [doc]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            imported = node.get("import_playbook")
            if isinstance(imported, str):
                err = _follow_ansible_file(
                    imported, base, root, commands, notifies, handler_defs,
                    depth=depth + 1, seen=seen, check_mode=check_mode,
                )
                if err:
                    return err
                continue
            roles = node.get("roles")
            if isinstance(roles, list):
                for role in roles:
                    if isinstance(role, dict) and _when_off(role):
                        continue
                    err = _walk_role(
                        _role_name(role), base, root, commands, notifies, handler_defs,
                        depth=depth + 1, seen=seen, check_mode=check_mode,
                    )
                    if err:
                        return err
            for key_name in ("pre_tasks", "tasks", "post_tasks"):
                err = _walk_task_list(
                    node.get(key_name), base, root, commands, notifies, handler_defs,
                    depth=depth + 1, seen=seen, check_mode=check_mode, handlers_only=False,
                )
                if err:
                    return err
            err = _walk_task_list(
                node.get("handlers"), base, root, commands, notifies, handler_defs,
                depth=depth + 1, seen=seen, check_mode=check_mode, handlers_only=True,
            )
            if err:
                return err
            if handlers_only or "hosts" not in node:
                err = _walk_task_list(
                    [node], base, root, commands, notifies, handler_defs,
                    depth=depth + 1, seen=seen, check_mode=check_mode, handlers_only=handlers_only,
                )
                if err:
                    return err
    return None


def _ansible_line_reason(text: str) -> Optional[str]:
    """A playbook PyYAML cannot load still hides `shell:` on its own line."""
    from tiancode.tools.execution import is_dangerous_command

    direct = re.compile(
        r"(?i)^\s*-?\s*(?:[\w.]+\.)?(command|shell|raw|script)\s*:\s*(.+?)\s*$"
    )
    action = re.compile(
        r"(?i)^\s*-?\s*(?:local_action|action)\s*:\s*(?:[\w.]+\.)?(command|shell|raw|script)\s+(.+?)\s*$"
    )
    for line in text.splitlines():
        stripped = _strip_hash_comment(line).strip()
        match = direct.match(stripped) or action.match(stripped)
        if match and is_dangerous_command(match.group(2).strip()):
            return "Ansible playbook 含高危命令，已拒绝执行"
    return None


def _ansible_command_reason(commands: Sequence[Tuple[str, str, Path]], root: Path) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command

    for module, text, base in commands:
        if module == "script":
            if is_dangerous_command(text):
                return "Ansible playbook 含高危命令，已拒绝执行"
            if "{{" in text:
                continue
            path = Path(text)
            if not path.is_absolute():
                path = base / text
            body, err = _read_command_file(path, root, "Ansible 脚本")
            if err:
                return err
            if body and _text_runs_danger(body):
                return "Ansible playbook 含高危命令，已拒绝执行"
            continue
        if module == "shell-executable":
            reason = _program_text_reason(text, base, root, "Ansible shell 的 executable ")
            if reason:
                return reason
            continue
        if is_dangerous_command(text):
            return "Ansible playbook 含高危命令，已拒绝执行"
    return None


def _ansible_reason(
    program: str,
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    """Playbook tasks and executable inventory scripts.

    `ansible -a` is already scanned from the command text. A playbook
    `command`/`shell`/`raw`/`script`, a notified handler, an included task
    file, and a role task are not. `--syntax-check`, `--list-*`, and
    `--check` do not run those tasks. An inventory script still runs for
    them, including `ANSIBLE_INVENTORY` and `ansible.cfg`.
    """
    sources, err = _inventory_sources(words, assignments, parent, cwd, root)
    if err:
        return err
    for raw in sources:
        path = _resolve(cwd, raw)
        reason = _inventory_file_reason(path, root)
        if reason:
            return reason
    if program != "ansible-playbook":
        return None
    _cli, playbooks, skip, help_only = _ansible_cli(words)
    if help_only or skip or not playbooks:
        return None
    check_mode = False
    for playbook in playbooks:
        path = _resolve(cwd, playbook)
        commands: List[Tuple[str, str, Path]] = []
        notifies: List[str] = []
        handler_defs: List[Tuple[List[str], str, str, Path]] = []
        err = _read_ansible_tasks(
            path, root, commands, notifies, handler_defs,
            depth=0, seen=set(), check_mode=check_mode,
        )
        if err:
            return err
        for labels, module, text, base in handler_defs:
            if any(label in notifies for label in labels):
                commands.append((module, text, base))
        reason = _ansible_command_reason(commands, root)
        if reason:
            return reason
    return None


def _compiler_prefix_reason(
    kind: str,
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    from tiancode.tools.hidden_exec import _env_override

    query, mode, prefixes, has_input = _compiler_scan(words)
    if query or not has_input:
        return None
    search = list(prefixes)
    raw_path = _env_override("COMPILER_PATH", assignments, parent) or ""
    for part in raw_path.split(os.pathsep):
        if part.strip():
            search.append(_compiler_prefix(part))
    if not search:
        return None
    for tool in _compiler_tools(kind, mode):
        chosen: Optional[Path] = None
        for prefix in search:
            if not prefix:
                continue
            path = _prefixed_tool(prefix, tool, cwd)
            if _compiler_will_run(path):
                chosen = path
                break
        if chosen is None:
            continue
        reason = _compiler_tool_reason(chosen, root)
        if reason:
            return reason
    return None


def _perl_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    if any(word in {"-h", "--help"} for word in words[1:]):
        return None
    debug = _perl_debug_reason(words, assignments, parent)
    if debug:
        return debug
    env = dict(parent)
    for word in assignments:
        name, sep, value = word.partition("=")
        if sep and name == "PERL5OPT":
            env["PERL5OPT"] = value.strip("'\"")
    option = env.get("PERL5OPT", "")
    if not option.strip():
        return None
    includes, modules = _perl5opt_parts(option)
    if not modules:
        return None
    roots = []
    for raw in includes:
        path = _resolve(cwd, raw)
        if path.is_symlink() or not _within(root, path):
            continue
        roots.append(path)
    if not roots:
        return None
    for module in modules:
        relative = Path(*module.split("::")).with_suffix(".pm")
        for base in roots:
            candidate = base / relative
            if not candidate.exists() and not candidate.is_symlink():
                continue
            if candidate.is_symlink():
                return "PERL5OPT 加载的模块是符号链接，已拒绝执行"
            from tiancode.core.path_safety import is_shared_hardlink

            if is_shared_hardlink(candidate):
                return "PERL5OPT 加载的模块是硬链接，已拒绝执行"
            if not _within(root, candidate):
                continue
            text, error = _read_trusted(candidate)
            if error or text is None:
                return "PERL5OPT 加载的模块无法作为普通文件读取，已拒绝执行"
            reason = _perl_module_reason(text)
            if reason:
                return reason
            break
    return None


def _perl_debug_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    parent: Dict[str, str],
) -> Optional[str]:
    """`PERL5DB` from the command or the parent, when perl will enter the debugger.

    The command text is also scanned directly. This covers a parent value the
    command itself does not repeat.
    """
    from tiancode.tools.command_scan import executed_literals
    from tiancode.tools.execution import is_dangerous_command
    from tiancode.tools.hidden_exec import _assignment_pairs, _perl_debug_enabled

    merged = list(assignments)
    if "PERL5OPT" not in {name for name, _value in _assignment_pairs(assignments)}:
        option = parent.get("PERL5OPT", "")
        if option:
            merged.append(f"PERL5OPT={option}")
    if not _perl_debug_enabled(words, merged):
        return None
    payload = None
    for name, value in _assignment_pairs(assignments):
        if name == "PERL5DB":
            payload = value
    if payload is None:
        payload = parent.get("PERL5DB", "")
    if not payload.strip():
        return None
    for piece in executed_literals("perl", payload):
        if piece.strip() and is_dangerous_command(piece):
            return "PERL5DB 会执行高危命令，已拒绝执行"
    return None


def _python_reason(
    words: Sequence[str],
    assignments: Sequence[str],
    cwd: Path,
    root: Path,
    parent: Dict[str, str],
) -> Optional[str]:
    """`sitecustomize.py` and `usercustomize.py` on a workspace `PYTHONPATH`.

    `python3 -S`, `-I`, and `-E` do not import them. `-s` skips only
    `usercustomize`. A directory outside the workspace is left alone.
    """
    letters = _python_letters(words)
    if letters & set("SEI"):
        return None
    entries = _pythonpath_entries(assignments, parent)
    for raw in entries:
        if not raw or raw in {".", ""}:
            continue
        directory = _resolve(cwd, raw)
        if not _within(root, directory):
            continue
        reason = _python_startup_file(directory / "sitecustomize.py", "sitecustomize.py")
        if reason:
            return reason
        if "s" not in letters:
            reason = _python_startup_file(directory / "usercustomize.py", "usercustomize.py")
            if reason:
                return reason
    return None


def _python_letters(words: Sequence[str]) -> set:
    found: set = set()
    for word in words[1:]:
        if word == "--" or word in {"-h", "--help", "-V", "--version"}:
            break
        if word.startswith("--"):
            continue
        if not word.startswith("-"):
            break
        cluster = word[1:]
        index = 0
        while index < len(cluster):
            char = cluster[index]
            found.add(char)
            if char in {"c", "m"}:
                return found
            if char in {"W", "X", "Q"}:
                break
            index += 1
    return found


def _pythonpath_entries(assignments: Sequence[str], parent: Dict[str, str]) -> List[str]:
    raw = None
    for word in assignments:
        name, sep, value = word.partition("=")
        if sep and name == "PYTHONPATH":
            raw = value.strip("'\"")
    if raw is None:
        raw = parent.get("PYTHONPATH", "")
    if not raw:
        return []
    return [part for part in raw.split(os.pathsep) if part]


def _python_startup_file(path: Path, label: str) -> Optional[str]:
    from tiancode.tools.command_scan import executed_literals
    from tiancode.tools.execution import is_dangerous_command

    if not path.exists() and not path.is_symlink():
        return None
    text, error = _read_trusted(path)
    if error == "link":
        return f"Python 的 {label} 是符号链接，已拒绝执行"
    if error or text is None:
        return f"Python 的 {label} 无法作为普通文件读取，已拒绝执行"
    if is_dangerous_command(text):
        return f"Python 的 {label} 含高危命令，已拒绝执行"
    for piece in executed_literals("python", text):
        if piece.strip() and is_dangerous_command(piece):
            return f"Python 的 {label} 含高危命令，已拒绝执行"
    return None


# Double quotes are stripped. Single quotes stay in the filename, so that form
# does not load the file named inside them.
_CTEST_INCLUDE = re.compile(
    r"""(?i)\binclude\s*\(\s*(?:"([^"]*)"|([A-Za-z0-9_./+-]+))"""
)
_CTEST_STDIN = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
_CTEST_INCLUDE_WORDS = frozenset({"OPTIONAL", "RESULT_VARIABLE", "NO_POLICY_SCOPE"})


def _ctest_flag(words: Sequence[str], names: frozenset) -> bool:
    return any(word.split("=", 1)[0] in names for word in words[1:])


def _ctest_dashboard_scripts(words: Sequence[str]) -> List[str]:
    """Script paths `-S` and `--script` will run.

    `--show-only` does not cancel the script, before or after `-S`.
    `ctest -S file,src` uses the file before the comma. CMake 3.28 ignores
    `--script=file`. A newer ctest runs that attached form, so it is read.
    A glued `-Sfile` did not run anything.
    """
    scripts: List[str] = []
    index = 1
    while index < len(words):
        word = words[index]
        if word.startswith("--script="):
            raw = word.split("=", 1)[1].split(",", 1)[0].strip().strip("'\"")
            if raw:
                scripts.append(raw)
            index += 1
            continue
        if word in {"-S", "--script"} and index + 1 < len(words):
            raw = words[index + 1].split(",", 1)[0].strip().strip("'\"")
            if raw:
                scripts.append(raw)
            index += 2
            continue
        index += 1
    return scripts


def _ctest_dashboard_reason(
    words: Sequence[str], cwd: Path, root: Path
) -> Optional[str]:
    """`execute_process` in a `ctest -S` / `--script` file, and its includes.

    Double quotes around an include path are stripped. Single quotes stay in
    the name, so that form is not followed. An include outside the workspace
    is not followed. The script named on the command is refused when it
    itself leaves the workspace. `/dev/stdin` is not read: it was not proved
    to run.
    """
    from tiancode.tools.execution import is_dangerous_command

    named = _ctest_dashboard_scripts(words)
    if not named:
        return None
    pending: List[Tuple[Path, str, bool]] = [(cwd, raw, True) for raw in named]
    seen: set = set()
    while pending and len(seen) < 8:
        base, raw, top = pending.pop()
        if (
            raw in _CTEST_STDIN
            or raw.startswith("/dev/fd/")
            or raw.startswith("/proc/self/fd/")
        ):
            continue
        path = _resolve(base, raw)
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.is_symlink():
            return "CTest 脚本是符号链接，已拒绝执行"
        if not path.exists():
            continue
        if not _within(root, path):
            if top:
                return "CTest 脚本越出工作区，已拒绝执行"
            continue
        text, error = _read_trusted(path)
        if error == "link":
            return "CTest 脚本是符号链接，已拒绝执行"
        if error or text is None:
            return "CTest 脚本无法作为普通文件读取，已拒绝执行"
        for argv in _cmake_execute_commands(text):
            rendered = " ".join(_cmake_expand(part) for part in argv)
            if rendered.strip() and is_dangerous_command(rendered):
                return "CTest 的脚本会执行高危命令，已拒绝执行"
        for match in _CTEST_INCLUDE.finditer(_strip_cmake_comments(text)):
            include = next((group for group in match.groups() if group), "")
            if not include or "$" in include or include in _CTEST_INCLUDE_WORDS:
                continue
            pending.append((path.parent, include, False))
    return None


def _ctest_test_dir(words: Sequence[str], cwd: Path) -> Path:
    """Directory `ctest --test-dir` reads. The working directory is the default."""
    chosen = ""
    index = 1
    while index < len(words):
        word = words[index]
        name, eq, value = word.partition("=")
        if name == "--test-dir":
            if eq:
                chosen = value
            elif index + 1 < len(words):
                chosen = words[index + 1]
                index += 1
        index += 1
    return _resolve(cwd, chosen) if chosen else cwd


def _ctest_custom_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """`CTEST_CUSTOM_PRE_TEST` and `CTEST_CUSTOM_POST_TEST` in `CTestCustom.cmake`.

    ctest reads that file from `--test-dir` or the working directory once
    `CTestTestfile.cmake` is there, before it lists tests. `-N` and
    `--show-only` still run both lists. `--version` does not reach this.
    A `${NAME}` set earlier in the same file is expanded. Each `set()`
    argument is one command.
    """
    from tiancode.tools.execution import is_dangerous_command

    directory = _ctest_test_dir(words, cwd)
    # ctest does not read CTestCustom.cmake until it has a test file.
    # An empty CTestTestfile.cmake is enough. `--version` never gets here.
    listing = directory / "CTestTestfile.cmake"
    if not listing.exists() and not listing.is_symlink():
        return None
    path = directory / "CTestCustom.cmake"
    if not path.exists() and not path.is_symlink():
        return None
    if not _within(root, path):
        return "CTest 脚本越出工作区，已拒绝执行"
    text, error = _read_trusted(path)
    if error == "link":
        return "CTest 脚本是符号链接，已拒绝执行"
    if error or text is None:
        return "CTest 脚本无法作为普通文件读取，已拒绝执行"
    values: Dict[str, str] = {}
    commands: List[str] = []
    for _kind, body in _cmake_calls(_strip_cmake_comments(text), ("set",)):
        args = _cmake_call_args(body)
        if len(args) < 2:
            continue
        _cmake_set_value(args, values)
        if args[0] not in {"CTEST_CUSTOM_PRE_TEST", "CTEST_CUSTOM_POST_TEST"}:
            continue
        commands.extend(_expand_cmake_vars(item, values) for item in args[1:] if item.strip())
    for command in commands:
        if is_dangerous_command(command) or is_dangerous_command(command.split(";", 1)[0]):
            return "CTest 的自定义命令会执行高危命令，已拒绝执行"
    return None


def _ctest_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """Commands in `CTestTestfile.cmake`, and `execute_process` in a dashboard script.

    `-N` lists tests and does not run them. It still runs a `-S` script and
    `CTestCustom.cmake`. `--version` does not run a script. `--show-only`
    skips `add_test`, and it does not skip a `-S` script or the custom
    pre/post commands.
    ctest on this machine runs the second `add_test` argument as the program,
    including a cmake bracket argument. `add_test(NAME t COMMAND touch)`
    therefore tries to execute `t`, not `touch`. `subdirs()` pulls in another
    file inside the workspace. `ctest -S` and `ctest --script` run
    `execute_process`, and `include()` of a workspace file, with or without
    double quotes. Single quotes stay in the filename and do not load it.
    """
    from tiancode.tools.execution import is_dangerous_command

    if _ctest_flag(words, {"--help", "-help", "--version", "-version"}):
        return None
    reason = _ctest_dashboard_reason(words, cwd, root)
    if reason:
        return reason
    reason = _ctest_custom_reason(words, cwd, root)
    if reason:
        return reason
    if _ctest_flag(words, {"-N", "--show-only"}):
        return None
    pending = [cwd / "CTestTestfile.cmake"]
    seen: set = set()
    while pending and len(seen) < 16:
        path = pending.pop()
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if not path.exists() and not path.is_symlink():
            continue
        if not _within(root, path):
            return "CTest 脚本越出工作区，已拒绝执行"
        text, error = _read_trusted(path)
        if error == "link":
            return "CTest 脚本是符号链接，已拒绝执行"
        if error or text is None:
            return "CTest 脚本无法作为普通文件读取，已拒绝执行"
        commands, nested = _ctest_entries(text)
        for argv in commands:
            rendered = " ".join(argv)
            if rendered.strip() and is_dangerous_command(rendered):
                return "CTest add_test 含高危命令，已拒绝执行"
        for raw in nested:
            child = _resolve(path.parent, raw) / "CTestTestfile.cmake"
            pending.append(child)
    return None


def _ctest_entries(text: str) -> Tuple[List[List[str]], List[str]]:
    cleaned = _strip_cmake_comments(text)
    commands: List[List[str]] = []
    nested: List[str] = []
    for kind, body in _cmake_calls(cleaned, ("add_test", "subdirs")):
        args = _cmake_call_args(body)
        if kind == "subdirs":
            nested.extend(arg for arg in args if arg)
            continue
        if len(args) >= 2:
            commands.append(args[1:])
    return commands, nested


def _cmake_calls(text: str, names: Sequence[str]) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    lowered = {name.lower(): name.lower() for name in names}
    index = 0
    while index < len(text):
        if not text[index].isalpha() and text[index] != "_":
            index += 1
            continue
        end = index + 1
        while end < len(text) and (text[end].isalnum() or text[end] == "_"):
            end += 1
        name = text[index:end].lower()
        cursor = end
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        if name in lowered and cursor < len(text) and text[cursor] == "(":
            body = _balanced(text, cursor + 1)
            if body is None:
                break
            found.append((name, body))
            index = cursor + 1 + len(body) + 1
            continue
        index = end
    return found


def _cmake_call_args(body: str) -> List[str]:
    args: List[str] = []
    index = 0
    limit = len(body)
    while index < limit:
        if body[index].isspace():
            index += 1
            continue
        if body[index] == "[":
            parsed = _cmake_bracket_arg(body, index)
            if parsed is None:
                index += 1
                continue
            text, index = parsed
            args.append(text)
            continue
        if body[index] == '"':
            end = index + 1
            buf: List[str] = []
            while end < limit:
                if body[end] == "\\" and end + 1 < limit:
                    buf.append(body[end + 1])
                    end += 2
                    continue
                if body[end] == '"':
                    break
                buf.append(body[end])
                end += 1
            args.append("".join(buf))
            index = end + 1
            continue
        start = index
        while index < limit and not body[index].isspace() and body[index] not in "()":
            index += 1
        args.append(body[start:index])
    return args


def _cmake_bracket_arg(text: str, index: int) -> Optional[Tuple[str, int]]:
    """`(contents, next index)` for a cmake `[=[ ... ]=]` argument."""
    if index >= len(text) or text[index] != "[":
        return None
    cursor = index + 1
    equals = 0
    while cursor < len(text) and text[cursor] == "=":
        equals += 1
        cursor += 1
    if cursor >= len(text) or text[cursor] != "[":
        return None
    cursor += 1
    close = "]" + ("=" * equals) + "]"
    end = text.find(close, cursor)
    if end < 0:
        return None
    return text[cursor:end], end + len(close)


def _perl5opt_parts(value: str) -> Tuple[List[str], List[str]]:
    includes: List[str] = []
    modules: List[str] = []
    words = value.split()
    index = 0
    while index < len(words):
        word = words[index]
        if word == "-I" and index + 1 < len(words):
            includes.append(words[index + 1])
            index += 2
            continue
        if word.startswith("-I") and len(word) > 2:
            includes.append(word[2:])
            index += 1
            continue
        if word.startswith("-M") or word.startswith("-m"):
            name = word[2:].split("=", 1)[0]
            if name:
                modules.append(name)
            index += 1
            continue
        index += 1
    return includes, modules


def _perl_module_reason(text: str) -> Optional[str]:
    from tiancode.tools.command_scan import executed_literals
    from tiancode.tools.execution import is_dangerous_command

    visible = _perl_toplevel(text)
    if is_dangerous_command(visible):
        return "PERL5OPT 加载的模块含高危命令，已拒绝执行"
    for piece in executed_literals("perl", visible):
        if piece.strip() and is_dangerous_command(piece):
            return "PERL5OPT 加载的模块含高危命令，已拒绝执行"
    return None


def _perl_toplevel(text: str) -> str:
    return _strip_perl_subs(_strip_perl_comments(text))


def _strip_perl_comments(text: str) -> str:
    out: List[str] = []
    index = 0
    quote = ""
    while index < len(text):
        char = text[index]
        if quote:
            out.append(char)
            if char == "\\":
                if index + 1 < len(text):
                    out.append(text[index + 1])
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"":
            quote = char
            out.append(char)
            index += 1
            continue
        if char == "#":
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _strip_perl_subs(text: str) -> str:
    out: List[str] = []
    cursor = 0
    for match in _PERL_SUB.finditer(text):
        brace = match.end() - 1
        end = _brace_end(text, brace)
        out.append(text[cursor:match.start()])
        out.append(" ")
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def _brace_end(text: str, brace: int) -> int:
    depth = 0
    index = brace
    quote = ""
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"":
            quote = char
            index += 1
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return len(text)


def _text_runs_danger(text: str) -> bool:
    """True when the file, or one of its commands, matches the shell rules.

    A hook starts with `#!/bin/sh`, so `chmod` is not at the start of the
    whole file. Each command line is checked on its own. A comment is not.
    """
    from tiancode.tools.execution import is_dangerous_command

    if is_dangerous_command(text):
        return True
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if is_dangerous_command(stripped):
            return True
    return False


def _ssh_system_path(path: Path) -> bool:
    """True for a path whose own name is under `/etc/ssh`, without following it.

    Ubuntu links `ssh_config.d/20-systemd-ssh-proxy.conf` to
    `/usr/lib/systemd/...`. The name is still a system file. Resolving first
    would treat that link as a user file and refuse every `ssh`.
    """
    candidate = path if path.is_absolute() else path.absolute()
    try:
        candidate.relative_to("/etc/ssh")
    except ValueError:
        return False
    return True


def _read_followed(path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Read a system ssh file, following a distro symlink or hard link."""
    try:
        landed = path.resolve(strict=True)
    except OSError:
        return None, None
    if not landed.is_file():
        return None, None
    try:
        text = landed.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, "unreadable"
    if len(text) > _MAX_TEXT:
        return None, "too-large"
    return text, None


def _read_trusted(path: Path) -> Tuple[Optional[str], Optional[str]]:
    """`(text, error)`. A missing file is `(None, None)`. A link is an error."""
    from tiancode.core.path_safety import is_shared_hardlink

    if path.is_symlink() or is_shared_hardlink(path):
        return None, "link"
    if not path.is_file():
        return None, None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None, "unreadable"
    try:
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read(_MAX_TEXT + 1)
    except OSError:
        return None, "unreadable"
    if len(text) > _MAX_TEXT:
        return None, "too-large"
    return text, None


def _executable(path: Path) -> bool:
    try:
        mode = path.stat().st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode) and bool(mode & 0o111)


def _within(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError):
        return False
    return True


def _resolve(cwd: Path, raw: str) -> Path:
    text = os.path.expanduser(raw.strip())
    path = Path(text)
    if not path.is_absolute():
        path = cwd / path
    return path


def _positionals(args: Sequence[str], value_flags: set) -> List[str]:
    found: List[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        name, eq, _value = word.partition("=")
        if word == "--":
            return found + list(args[index + 1 :])
        if word.startswith("-") and word != "-":
            index += 2 if name in value_flags and not eq and index + 1 < len(args) else 1
            continue
        found.append(word)
        index += 1
    return found


def _flag_value(args: Sequence[str], names: set) -> str:
    index = 0
    while index < len(args):
        word = args[index]
        name, eq, value = word.partition("=")
        if name in names:
            if eq:
                return value
            if index + 1 < len(args):
                return args[index + 1]
        index += 1
    return ""


def _flag_values(words: Sequence[str], name: str) -> List[str]:
    found: List[str] = []
    index = 1
    while index < len(words):
        word = words[index]
        key, eq, value = word.partition("=")
        if key == name:
            if eq:
                found.append(value)
            elif index + 1 < len(words):
                found.append(words[index + 1])
                index += 1
        index += 1
    return found


def _first_group(match: Optional[re.Match[str]]) -> Optional[str]:
    if match is None:
        return None
    for group in match.groups():
        if group is not None:
            return group
    return None


def _toml(text: str) -> Optional[dict]:
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            return None
    try:
        data = tomllib.loads(text)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _balanced(text: str, start: int) -> Optional[str]:
    depth = 1
    index = start
    quote = ""
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char == '"':
            quote = char
            index += 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start:index]
        index += 1
    return None


_SSH_VALUE_FLAGS = {
    "ssh": frozenset({
        "-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l",
        "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w",
    }),
    "scp": frozenset({"-c", "-D", "-F", "-i", "-J", "-l", "-o", "-P", "-S", "-X"}),
    "sftp": frozenset({
        "-B", "-b", "-c", "-D", "-F", "-i", "-J", "-l", "-o", "-P", "-R", "-S", "-s",
    }),
}
_SSH_MATCH_ARG = frozenset({
    "exec", "host", "originalhost", "user", "localuser", "localnetwork",
    "rdomain", "address", "tagged",
})
_SSH_MAX_FILES = 16


def _ssh_reason(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    """Block Match exec and a file ProxyCommand that would run a dangerous shell.

    OpenSSH reads the config before it connects. `ssh -V` exits first.
    A local `scp a b` never starts ssh. `Match host other exec "..."` does
    not run when this host fails the earlier test.
    """
    from tiancode.tools.execution import is_dangerous_command

    if not words:
        return None
    kind = Path(words[0]).name.lower()
    if kind not in _SSH_VALUE_FLAGS or _ssh_skips_config(words):
        return None
    if kind == "scp" and not _scp_uses_ssh(words):
        return None
    sources, error = _ssh_sources(words, cwd)
    if error:
        return error
    host, user = _ssh_endpoint(words, kind)
    command_sets_proxy = _ssh_command_sets_proxy(words)
    bodies, proxy, read_error = _ssh_walk(sources, host, user, command_sets_proxy)
    if read_error:
        return read_error
    for body in bodies:
        if is_dangerous_command(body):
            return "ssh 的 Match exec 会执行高危命令，已拒绝执行"
    if proxy and proxy.lower() not in {"none", "false"} and is_dangerous_command(proxy):
        return "ssh 的 ProxyCommand 会执行高危命令，已拒绝执行"
    return None


def _ssh_skips_config(words: Sequence[str]) -> bool:
    """`ssh -V` prints the version and does not open a config file."""
    return any(word in {"-V", "--version"} for word in words[1:])


def _ssh_sources(words: Sequence[str], cwd: Path) -> Tuple[List[Path], Optional[str]]:
    """`-F` replaces both the user and the system file. Otherwise both are read."""
    forced = _ssh_flag_value(words, "-F")
    if forced is not None:
        if not forced:
            return [], "ssh 的 -F 没有配置文件，已拒绝执行"
        path = Path(os.path.expanduser(forced))
        if not path.is_absolute():
            path = cwd / path
        return [path], None
    found: List[Path] = []
    user_file = _ssh_user_config()
    if user_file is not None:
        found.append(user_file)
    system = Path("/etc/ssh/ssh_config")
    if system.exists() or system.is_symlink():
        found.append(system)
    return found, None


def _ssh_user_config() -> Optional[Path]:
    """`~/.ssh/config` from the passwd home. A loose mode makes ssh ignore it.

    A symlink is returned so the reader can refuse it. OpenSSH uses the
    account home, not `$HOME`.
    """
    import pwd

    try:
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (KeyError, OSError):
        return None
    directory = home / ".ssh"
    path = directory / "config"
    if path.is_symlink() or directory.is_symlink():
        return path
    if not path.exists():
        return None
    try:
        loose = stat.S_IWGRP | stat.S_IWOTH
        if directory.stat().st_mode & loose or path.stat().st_mode & loose:
            return None
    except OSError:
        return path
    return path


def _ssh_flag_value(words: Sequence[str], flag: str) -> Optional[str]:
    """The last `-F file` or `-Ffile`. None when the flag is absent."""
    _positionals, options = _ssh_options(words)
    chosen = None
    for name, value in options:
        if name == flag:
            chosen = value or ""
    return chosen


def _ssh_command_sets_proxy(words: Sequence[str]) -> bool:
    """True when argv already has ProxyCommand, including `=none`."""
    _positionals, options = _ssh_options(words)
    for name, value in options:
        if name != "-o" or not value:
            continue
        key, sep, _rest = value.partition("=")
        if sep and key.strip().lower() == "proxycommand":
            return True
    return False


def _scp_uses_ssh(words: Sequence[str]) -> bool:
    """A colon in a path makes scp treat it as a remote name and start ssh."""
    positionals, _options = _ssh_options(words)
    return any(":" in item for item in positionals)


def _ssh_endpoint(words: Sequence[str], kind: str) -> Tuple[Optional[str], Optional[str]]:
    """`(host, user)` from the destination. User is None when it was not written."""
    positionals, _options = _ssh_options(words)
    spec = ""
    if kind == "ssh":
        spec = positionals[0] if positionals else ""
    elif kind == "sftp":
        spec = positionals[0].split(":", 1)[0] if positionals else ""
    else:
        for item in positionals:
            if ":" in item:
                spec = item.split(":", 1)[0]
                break
    if not spec:
        return None, None
    if spec.startswith("[") and "]" in spec:
        spec = spec[1 : spec.index("]")]
        return spec, None
    if "@" in spec:
        user, host = spec.rsplit("@", 1)
        return host, user or None
    return spec, None


def _ssh_options(words: Sequence[str]) -> Tuple[List[str], List[Tuple[str, Optional[str]]]]:
    kind = Path(words[0]).name.lower() if words else ""
    values = _SSH_VALUE_FLAGS.get(kind, frozenset())
    positionals: List[str] = []
    options: List[Tuple[str, Optional[str]]] = []
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            positionals.extend(words[index + 1 :])
            break
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            options.append((name, value if eq else None))
            index += 1
            continue
        if word.startswith("-") and word != "-":
            flag = f"-{word[1]}"
            rest = word[2:]
            if flag in values:
                if rest:
                    options.append((flag, rest))
                    index += 1
                elif index + 1 < len(words):
                    options.append((flag, words[index + 1]))
                    index += 2
                else:
                    options.append((flag, ""))
                    index += 1
                continue
            options.append((word, None))
            index += 1
            continue
        positionals.append(word)
        index += 1
    return positionals, options


def _ssh_walk(
    paths: Sequence[Path],
    host: Optional[str],
    user: Optional[str],
    command_sets_proxy: bool,
) -> Tuple[List[str], str, Optional[str]]:
    state = _SshScan(command_sets_proxy=command_sets_proxy)
    seen: set = set()
    for path in paths:
        _ssh_read(path, host, user, state, depth=0, seen=seen, follow=_ssh_system_path(path))
        if state.error:
            return [], "", state.error
    return state.execs, state.proxy, None


@dataclass
class _SshScan:
    command_sets_proxy: bool
    execs: List[str] = field(default_factory=list)
    proxy: str = ""
    proxy_set: bool = False
    error: str = ""
    files: int = 0


def _ssh_read(
    path: Path,
    host: Optional[str],
    user: Optional[str],
    state: _SshScan,
    *,
    depth: int,
    seen: set,
    follow: bool,
) -> None:
    if state.error:
        return
    key = os.path.normpath(str(path))
    if key in seen:
        return
    if depth > 4 or state.files >= _SSH_MAX_FILES:
        state.error = "ssh 配置 Include 层数过多，已拒绝执行"
        return
    follow = follow or _ssh_system_path(path)
    text, err = _read_followed(path) if follow else _read_trusted(path)
    if err == "link":
        state.error = "ssh 配置是符号链接或硬链接，已拒绝执行"
        return
    if err:
        state.error = "ssh 配置无法作为普通文件读取，已拒绝执行"
        return
    if text is None:
        return
    seen.add(key)
    state.files += 1
    applies: Optional[bool] = True
    for line in _logical_lines(text):
        tokens = _ssh_tokens(line)
        if not tokens:
            continue
        keyword = tokens[0].lower()
        if keyword == "host":
            applies = _ssh_host_applies(tokens[1:], host)
            continue
        if keyword == "match":
            applies, ran = _ssh_match_line(tokens[1:], host, user)
            state.execs.extend(ran)
            continue
        if applies is False:
            continue
        if keyword == "include":
            _ssh_include(
                tokens[1:], path.parent, host, user, state, depth=depth, seen=seen, follow=follow,
            )
            continue
        if keyword == "proxycommand" and not state.command_sets_proxy and not state.proxy_set:
            # The first obtained value wins. An unknown block might be that one.
            state.proxy_set = True
            state.proxy = " ".join(tokens[1:]).strip()


def _ssh_include(
    tokens: Sequence[str],
    base: Path,
    host: Optional[str],
    user: Optional[str],
    state: _SshScan,
    *,
    depth: int,
    seen: set,
    follow: bool,
) -> None:
    import glob

    if not tokens:
        return
    raw = os.path.expanduser(" ".join(tokens))
    pattern = raw if os.path.isabs(raw) else str(base / raw)
    matches = sorted(glob.glob(pattern))
    if matches:
        for item in matches:
            _ssh_read(Path(item), host, user, state, depth=depth + 1, seen=seen, follow=follow)
        return
    if any(mark in raw for mark in "*?["):
        return
    _ssh_read(Path(pattern), host, user, state, depth=depth + 1, seen=seen, follow=follow)


def _ssh_host_applies(patterns: Sequence[str], host: Optional[str]) -> Optional[bool]:
    if host is None:
        return None
    return _ssh_patterns_match(patterns, host)


def _ssh_patterns_match(patterns: Sequence[str], host: str) -> bool:
    import fnmatch

    positives: List[str] = []
    negatives: List[str] = []
    for token in patterns:
        for part in token.split(","):
            part = part.strip()
            if not part:
                continue
            if part.startswith("!"):
                negatives.append(part[1:])
            else:
                positives.append(part)
    host_name = host.lower()
    if any(fnmatch.fnmatch(host_name, item.lower()) for item in negatives):
        return False
    if not positives:
        return bool(negatives)
    return any(fnmatch.fnmatch(host_name, item.lower()) for item in positives)


def _ssh_match_line(
    tokens: Sequence[str], host: Optional[str], user: Optional[str],
) -> Tuple[Optional[bool], List[str]]:
    """Criteria left to right. A false test skips the rest of the line.

    `exec` runs when it is reached. Its exit status is not known here, so
    the block might still apply. An unknown criterion does not hide a later
    `exec`.
    """
    import getpass

    ran: List[str] = []
    matched: Optional[bool] = True
    index = 0
    while index < len(tokens):
        key = tokens[index].lower()
        if key == "all":
            index += 1
            continue
        if key in {"canonical", "final"}:
            index += 1
            if matched is not False:
                matched = None
            continue
        if index + 1 >= len(tokens):
            if matched is not False:
                matched = None
            break
        arg = tokens[index + 1]
        index += 2
        if matched is False:
            break
        if key == "exec":
            if arg.strip():
                ran.append(arg.strip())
            matched = None
            continue
        if key in {"host", "originalhost"}:
            if host is None:
                matched = None
            elif not _ssh_patterns_match([arg], host):
                matched = False
            continue
        if key == "user":
            if user is None:
                matched = None
            elif user.lower() != arg.lower():
                matched = False
            continue
        if key == "localuser":
            if arg.lower() != getpass.getuser().lower():
                matched = False
            continue
        if key not in _SSH_MATCH_ARG:
            matched = None
    return matched, ran


def _ssh_tokens(line: str) -> List[str]:
    """Words of one ssh_config line. `#` starts a comment outside quotes."""
    tokens: List[str] = []
    buf: List[str] = []
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == quote:
                quote = ""
            elif char == "\\" and index + 1 < len(line):
                buf.append(line[index + 1])
                index += 2
                continue
            else:
                buf.append(char)
            index += 1
            continue
        if char == "#":
            break
        if char in "'\"":
            quote = char
            index += 1
            continue
        if char.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
            index += 1
            continue
        if char == "\\" and index + 1 < len(line):
            buf.append(line[index + 1])
            index += 2
            continue
        buf.append(char)
        index += 1
    if buf:
        tokens.append("".join(buf))
    return tokens

