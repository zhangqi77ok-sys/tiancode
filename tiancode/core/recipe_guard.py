"""Expand make, just, and tox recipes before the shell danger rules run.

`make test` is not itself a dangerous string. The recipe, the `$(shell ...)`
that runs while make reads the file, and the same idea for just and tox are
checked with the shell rules. `MAKEFILES` is read first, including a file
named by the command or the parent environment, but it does not become the
default goal. `MAKEFLAGS` and `GNUMAKEFLAGS` are extra arguments, so
`--eval=$(shell ...)` in either one runs while make starts. A command-line
`:=`, `::=`, or `!=` assignment runs then too, and so does `make -E`. A
symlink or hard link is not opened. A `-C`, `-f`, `--justfile`, or `-c`
path that leaves the workspace is refused. A makefile read from `-`,
`/dev/stdin`, `/dev/fd/N`, or `/proc/self/fd/N` is refused: those are this
process, not a file in the workspace.

The check is a bounded reader, not a full make implementation. It does expand
`$(call)`, `$(foreach)`, and `$(eval)` far enough to see a recipe those
functions write, and it applies a suffix rule when the prerequisite file is
already in the working directory. An explicit prerequisite, a pattern
prerequisite, and an `include` line expand `$(shell)` while the file is read,
so `make -n` still runs it even when the pattern is not the goal. Functions
that expand their arguments do too, including `$(wildcard)`, `$(info)`,
`$(origin)`, `$(value)`, and `$(subst)`. `$(if)`, `$(and)`, and `$(or)`
expand only the branch that is selected. `.SECONDEXPANSION` before a rule
expands its prerequisites again after every makefile is read. GNU make 4.3
does that for an explicit rule this goal never builds. Make 4.4 only does it
for a target it is about to update, including `make -n`. A pattern's
second expansion runs when that pattern is selected, and also when make
remakes the makefile itself (`Makefile.o` and the other built-in sources).
`$$(shell)` on a pattern that matches neither does not run. `ifeq`,
`ifneq`, `ifdef`, and `ifndef` expand the condition they actually test,
including under `make -n`, and a dead branch is not read. `else ifeq` is
tested only when no earlier branch matched. `vpath`, `load`, `-load`, and
`undefine` expand while the file is read. `define`, `override define`, and
`export define` with `!=` run the body as a shell script. An exported
recursive variable, a bare `export`, `.EXPORT_ALL_VARIABLES`, and a
command-line `X=$(shell ...)` run when a recipe actually starts, including
a `+` line under `make -n`, and not when the target is current or the run
is only `-n`, `-q`, or `-t`. GNU make 4.3 also exports a `private` variable, including one that
says `export private`. Make 4.4 never exports a `private` variable. `.RECIPEPREFIX`
changes which following lines are recipes; only its first character counts, a
command-line value beats the file, and `override` beats the command line. A
recursive `=` does not expand. `.SHELLFLAGS` is the argv in front of a recipe.
A non-option word after `-c` is the shell script and the recipe text is only
`$0`. Empty flags pass the recipe as a filename. `make -n` prints that script
and does not run it. A prerequisite that is not on disk is not chased,
except one archive member: `lib.a(foo.o)` builds `foo.o` with the built-in rule and then
runs `AR` when that source is already present. A source that is already on
disk is still rebuilt when it is strictly older than the built-in file that
produces it, or when that file is itself out of date the same way. Make uses
the first such producer that exists; a later one does not run while the
earlier file exists and is current. `$(shell)` inside a recursive variable is
checked when that variable is expanded into a recipe that would run, and
immediately when the assignment or `$(eval)` runs while the file is read.
Make runs those functions and recipe lines through `SHELL`. A command-line
`SHELL` replaces the makefile, including for `$(shell)` while the file is
read; `make -n` still does not start an ordinary recipe. `CO` does run under
`-n`, `-q`, and `--question`, because its recipe starts with `+`, and it does
not run under `-t` or `--touch`. A recipe line that itself starts with `+`
runs under `-n` too. `$(shell)` inside a recipe make expands — including
under `-n` and `-q`, and including `CFLAGS` or `COMPILE.c` on a built-in
rule — runs while make prints or decides that recipe. It does not run for a
target that is already newer than its prerequisites. `make -t` does not
expand those recipes. The environment `SHELL` is ignored.
`COMPILE.c`, `LINK.o`, `YACC.y`, `LEX.l`, `LINT.c`, `PREPROCESS.F`,
`CHECKOUT,v`, and the other recipe macros from GNU make 4.3 replace the
tool named in the built-in rule when they are set. `OUTPUT_OPTION`,
`LDLIBS`, `LOADLIBES`, `ARFLAGS`, `MAKEINFO_FLAGS`, and `TEXI2DVI_FLAGS`
are spliced beside those macros. A bare word there is an argument. A
`;`, `|`, or `$(shell)` in that value still runs when the macro is
overridden. When a
target has no recipe and a built-in source is already in the directory, that
rule's tool is checked. GNU make 4.3's order is followed: `YACC`, `LEX`,
`CTANGLE`, then `CC` / `CXX` / `PC` / `FC` / `OBJC` / `AS` / `M2C` for the
object or the link, `CC` again to preprocess `.S` into `.s` and to link `.s`
/ `.S`, `TEX` / `TEXI2DVI`, `MAKEINFO`, `CWEAVE`, `WEAVE`, and `TANGLE`.
`.ln` uses `LINT`. `.ln` from a missing `.c` also runs `YACC` or `LEX` and
`RM`. An older `.c` is rebuilt with `YACC` before `LINT` when `.y` is newer;
that rebuild does not run `RM`. `.F` and `.r` preprocess to `.f` with `FC`.
A missing target is checked out with `CO` from `,v` / `RCS` or `GET` from
`s.` / `SCCS` when no earlier rule matches. The first source that is already
present wins. A tool that was not set is the system one and is left alone.
`.s` to `.o` uses `AS`, not `CC`, unless `.S` is newer than `.s` and the
preprocess runs `CC` first. `.S` to `.o` uses `CC`, not `CPP`.
"""

from __future__ import annotations

import configparser
import functools
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


_MAX_TEXT = 512_000
_MAX_FILES = 16
_MAKE_NAMES = ("GNUmakefile", "makefile", "Makefile")
_JUST_NAMES = ("justfile", "Justfile", ".justfile")
_MAKE_BINS = frozenset({"make", "gmake", "bmake"})
_ASSIGN_OP = ("::=", ":=", "?=", "+=", "!=")
# GNU make accepts dots and commas in variable names (`COMPILE.c`, `CHECKOUT,v`).
# A leading dot is `.RECIPEPREFIX` and `.SHELLFLAGS`. `.PHONY:` has no `=`.
_MAKE_NAME = re.compile(r"^\.?[A-Za-z_][A-Za-z0-9_.,]*$")
_MAKE_REF = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_.,]*)\)|\$\{([A-Za-z_][A-Za-z0-9_.,]*)\}")
_SHELL_SPLIT_OPS = re.compile(r"&&|\|\||[;|\n]")
_MAKE_RECURSE = re.compile(
    r"(?:\$\(\s*MAKE\s*\)|\$\{\s*MAKE\s*\}|\b(?:g?make|bmake)\b)\s+([A-Za-z0-9_./+-]+)"
)
# GNU make 4.3 expands every argument of these before the function runs.
# A nested `$(shell)` therefore runs at read time. `if`, `and`, and `or` do not.
_EXPAND_ARGS = frozenset({
    "subst", "patsubst", "findstring", "filter", "filter-out", "sort",
    "word", "words", "wordlist", "firstword", "lastword",
    "dir", "notdir", "suffix", "basename", "addsuffix", "addprefix", "join",
    "wildcard", "realpath", "abspath",
    "info", "warning", "error", "origin", "flavor", "file",
})


@dataclass
class _Rule:
    prereqs: List[str] = field(default_factory=list)
    recipes: List[str] = field(default_factory=list)
    local: Dict[str, str] = field(default_factory=dict)
    # Once-expanded pattern prerequisites. The second pass runs only when the
    # pattern is actually matched. The first `$(shell)` already ran at read time.
    prereq_text: str = ""
    second: bool = False
    # Names this target exports or stops exporting for its own recipe.
    exported: set = field(default_factory=set)
    unexported: set = field(default_factory=set)
    # `private` names. Make 4.4 leaves these out of `.EXPORT_ALL_VARIABLES`.
    private: set = field(default_factory=set)
    # Target-specific `override` names. Those beat a command-line value.
    local_override: set = field(default_factory=set)


@dataclass
class _MakeFile:
    variables: Dict[str, str] = field(default_factory=dict)
    rules: Dict[str, _Rule] = field(default_factory=dict)
    patterns: List[tuple] = field(default_factory=list)
    includes: List[str] = field(default_factory=list)
    # `(SHELL at the moment make expands it, body)`. Command-line SHELL wins later.
    immediate_shells: List[tuple] = field(default_factory=list)
    suffix_ops: List[List[str]] = field(default_factory=list)
    default_goal: str = ""
    command_line: Dict[str, str] = field(default_factory=dict)
    # True after a `.SECONDEXPANSION` target. The target that defined it is not included.
    second_on: bool = False
    # Prerequisite text already expanded once. The second pass runs after every makefile.
    second_texts: List[str] = field(default_factory=list)
    # Basenames make tries to rebuild. A pattern can match `Makefile.o` and so on.
    make_names: List[str] = field(default_factory=list)
    # `export`, a bare `export`, and `.EXPORT_ALL_VARIABLES`. Command-line
    # variables are exported too, unless `unexport` names them.
    exported: set = field(default_factory=set)
    unexported: set = field(default_factory=set)
    private: set = field(default_factory=set)
    export_all: bool = False
    # The first character of `.RECIPEPREFIX`. Empty and unset both mean a tab.
    recipe_prefix: str = "\t"
    # A command-line `.RECIPEPREFIX` beats a later non-override assignment.
    prefix_from_cli: bool = False
    # Names a makefile assigned. A command-line `=` is not in this set.
    makefile_set: set = field(default_factory=set)
    # Makefile `override` names. Those beat a command-line value.
    var_override: set = field(default_factory=set)


# Suffixes GNU make 4.3 actually searches while it remakes a makefile.
# `%.h` and `%.lm` are in the default list and were not searched. `%.mk`
# matches only when the makefile's own name ends in `.mk`.
_MAKEFILE_REMAKE_SUFFIXES = (
    ".o", ".c", ".cc", ".C", ".cpp", ".p", ".f", ".F", ".m", ".r",
    ".s", ".S", ".mod", ".sh", ".y", ".l", ".ym", ".web", ".w",
)


# GNU make 4.3 built-in list. A makefile that never mentions `.SUFFIXES` still
# applies these. `.SUFFIXES:` with no prerequisites clears the list.
_DEFAULT_SUFFIXES = (
    ".out", ".a", ".ln", ".o", ".c", ".cc", ".C", ".cpp", ".p", ".f", ".F",
    ".m", ".r", ".y", ".l", ".ym", ".yl", ".s", ".S", ".mod", ".sym", ".def",
    ".h", ".info", ".dvi", ".tex", ".texinfo", ".texi", ".txinfo", ".w",
    ".ch", ".web", ".sh", ".elc", ".el",
)


def _owned_text(path: Path) -> Optional[str]:
    from tiancode.core.path_safety import is_shared_hardlink
    from tiancode.core.polyglot import _read_owned_text

    if path.is_symlink() or is_shared_hardlink(path):
        return None
    if not path.is_file():
        return None
    return _read_owned_text(path)


def _inside(root: Path, raw: str, base: Path) -> Optional[Path]:
    from tiancode.tools.execution import _directory_inside

    return _directory_inside(base, raw, root)


def _basename(token: str) -> str:
    name = Path(token).name.lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name


def _join_continuations(text: str) -> List[str]:
    logical: List[str] = []
    buf = ""
    for line in text.splitlines():
        if line.endswith("\\") and not line.endswith("\\\\"):
            buf += line[:-1] + " "
            continue
        logical.append(buf + line)
        buf = ""
    if buf:
        logical.append(buf)
    return logical


def _strip_make_comment(line: str) -> str:
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"":
            quote = char
            index += 1
            continue
        if char == "\\" and index + 1 < len(line):
            index += 2
            continue
        if char == "#":
            return line[:index]
        index += 1
    return line


def _matching_closer(text: str, open_at: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for index in range(open_at, len(text)):
        if text[index] == open_ch:
            depth += 1
        elif text[index] == close_ch:
            depth -= 1
            if depth == 0:
                return index
    return -1


def _next_expansion(text: str, start: int) -> Optional[tuple]:
    """`(inner, end_index, dollar_index)` for the next `$(...)` or `${...}`."""
    index = start
    while True:
        dollar = text.find("$", index)
        if dollar < 0 or dollar + 1 >= len(text):
            return None
        opener = text[dollar + 1]
        if opener not in "({":
            index = dollar + 1
            continue
        closer = ")" if opener == "(" else "}"
        end = _matching_closer(text, dollar + 1, opener, closer)
        if end < 0:
            return None
        return text[dollar + 2 : end], end, dollar


def _split_func(inner: str) -> tuple:
    parts = inner.strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0], parts[1] if len(parts) > 1 else ""


def _split_make_args(text: str) -> List[str]:
    """Split make function arguments on commas that are not inside a nested call."""
    args: List[str] = []
    buf: List[str] = []
    paren = 0
    brace = 0
    for char in text:
        if char == "(":
            paren += 1
        elif char == ")":
            paren = max(0, paren - 1)
        elif char == "{":
            brace += 1
        elif char == "}":
            brace = max(0, brace - 1)
        elif char == "," and paren == 0 and brace == 0:
            args.append("".join(buf))
            buf = []
            continue
        buf.append(char)
    args.append("".join(buf))
    return args


def _shell_bodies(text: str) -> List[str]:
    """Every `$(shell ...)` / `${shell ...}`, including one nested inside another function."""
    bodies: List[str] = []
    index = 0
    while True:
        found = _next_expansion(text, index)
        if found is None:
            break
        inner, end, _dollar = found
        name, rest = _split_func(inner)
        if name == "shell":
            command = rest.strip()
            if command:
                bodies.append(command)
            bodies.extend(_shell_bodies(rest))
        else:
            bodies.extend(_shell_bodies(inner))
        index = end + 1
    return bodies


def _expand_make(
    text: str,
    variables: Dict[str, str],
    depth: int = 0,
    *,
    read: bool = False,
    parsed: Optional["_MakeFile"] = None,
    pending: Optional[List[str]] = None,
) -> str:
    """Expand variables, `call`, `foreach`, and `if`.

    `read` is for text make expands while reading the file. `$(shell)` is
    recorded and removed, and `$(eval)` is parsed as more makefile. A recipe
    leaves `$(shell)` in the text so the danger check can see the command
    without running it.
    """
    if depth > 12 or "$" not in text:
        return text
    text = text.replace("$$", "\0")
    out: List[str] = []
    index = 0
    while True:
        found = _next_expansion(text, index)
        if found is None:
            out.append(text[index:])
            break
        inner, end, dollar = found
        out.append(text[index:dollar])
        out.append(
            _expand_function(
                inner, variables, depth, read=read, parsed=parsed, pending=pending,
            )
        )
        index = end + 1
    return "".join(out).replace("\0", "$")


def _expand_function(
    inner: str,
    variables: Dict[str, str],
    depth: int,
    *,
    read: bool,
    parsed: Optional["_MakeFile"],
    pending: Optional[List[str]],
) -> str:
    name, rest = _split_func(inner)
    if not name:
        return ""
    if name == "shell":
        if read and parsed is not None:
            command = rest.strip()
            bodies = [command] if command else []
            bodies.extend(_shell_bodies(rest))
            _note_immediate(parsed, variables, bodies)
            return ""
        return "$(" + inner + ")"
    if name == "eval" and read and pending is not None:
        body = _expand_make(rest, variables, depth + 1, read=True, parsed=parsed, pending=pending)
        pending.extend(_join_continuations(body))
        return ""
    if name == "call":
        return _expand_call(rest, variables, depth, read=read, parsed=parsed, pending=pending)
    if name == "foreach":
        return _expand_foreach(rest, variables, depth, read=read, parsed=parsed, pending=pending)
    if name == "if":
        return _expand_if(rest, variables, depth, read=read, parsed=parsed, pending=pending)
    if name in {"and", "or"}:
        return _expand_logic(
            rest, variables, depth, read=read, parsed=parsed, pending=pending,
            empty_stops=name == "and",
        )
    if name == "strip":
        expanded = _expand_make(rest, variables, depth + 1, read=read, parsed=parsed, pending=pending)
        return " ".join(expanded.split())
    if name == "value":
        # The name is expanded, so `$(value $(shell ...))` runs the shell.
        # A recipe still looks the name up as text: that path was not the one proved.
        if read:
            key = _expand_make(
                rest, variables, depth + 1, read=True, parsed=parsed, pending=pending,
            ).strip()
            return variables.get(key, "")
        return variables.get(rest.strip(), "")
    if name in _EXPAND_ARGS:
        if read:
            _expand_make(rest, variables, depth + 1, read=True, parsed=parsed, pending=pending)
            return ""
        return "$(" + inner + ")"
    if name == "eval":
        if read:
            return ""
        return "$(" + inner + ")"
    if name in variables:
        return _expand_make(variables[name], variables, depth + 1, read=read, parsed=parsed, pending=pending)
    if read:
        return ""
    return "$(" + inner + ")"


def _expand_call(
    rest: str,
    variables: Dict[str, str],
    depth: int,
    *,
    read: bool,
    parsed: Optional["_MakeFile"],
    pending: Optional[List[str]],
) -> str:
    parts = _split_make_args(rest)
    if not parts or not parts[0].strip():
        return ""
    name = _expand_make(parts[0], variables, depth + 1, read=read, parsed=parsed, pending=pending).strip()
    args = [
        _expand_make(part, variables, depth + 1, read=read, parsed=parsed, pending=pending)
        for part in parts[1:]
    ]
    template = variables.get(name)
    if template is None:
        return ""
    local = dict(variables)
    local["0"] = name
    for index, arg in enumerate(args, start=1):
        local[str(index)] = arg
    return _expand_make(template, local, depth + 1, read=read, parsed=parsed, pending=pending)


def _expand_foreach(
    rest: str,
    variables: Dict[str, str],
    depth: int,
    *,
    read: bool,
    parsed: Optional["_MakeFile"],
    pending: Optional[List[str]],
) -> str:
    parts = _split_make_args(rest)
    if len(parts) < 3:
        return ""
    var = parts[0].strip()
    words = _expand_make(parts[1], variables, depth + 1, read=read, parsed=parsed, pending=pending).split()
    chunks: List[str] = []
    for word in words:
        local = dict(variables)
        local[var] = word
        chunks.append(_expand_make(parts[2], local, depth + 1, read=read, parsed=parsed, pending=pending))
    return " ".join(chunks)


def _expand_if(
    rest: str,
    variables: Dict[str, str],
    depth: int,
    *,
    read: bool,
    parsed: Optional["_MakeFile"],
    pending: Optional[List[str]],
) -> str:
    parts = _split_make_args(rest)
    if not parts:
        return ""
    cond = _expand_make(parts[0], variables, depth + 1, read=read, parsed=parsed, pending=pending).strip()
    branch = parts[1] if cond and len(parts) > 1 else (parts[2] if not cond and len(parts) > 2 else "")
    return _expand_make(branch, variables, depth + 1, read=read, parsed=parsed, pending=pending)


def _expand_logic(
    rest: str,
    variables: Dict[str, str],
    depth: int,
    *,
    read: bool,
    parsed: Optional["_MakeFile"],
    pending: Optional[List[str]],
    empty_stops: bool,
) -> str:
    """`$(and)` stops at an empty word. `$(or)` stops at the first word that is not.

    The word is expanded before the test, so a `$(shell)` whose output is
    empty still runs. A later word that the test skips does not.
    """
    chosen = ""
    for part in _split_make_args(rest):
        value = _expand_make(part, variables, depth + 1, read=read, parsed=parsed, pending=pending)
        if not value.strip():
            if empty_stops:
                return ""
            continue
        chosen = value
        if not empty_stops:
            return chosen
    return chosen


def _only_expansions(line: str) -> bool:
    """True when the line is only make functions, the shape of a bare `$(eval ...)`."""
    text = line.strip()
    if not text.startswith("$"):
        return False
    index = 0
    saw = False
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        found = _next_expansion(text, index)
        if found is None:
            return False
        _inner, end, dollar = found
        if dollar != index:
            return False
        saw = True
        index = end + 1
    return saw


def _strip_var_prefixes(text: str) -> tuple:
    """Drop `override`, `export`, and `private`.

    The bools are whether `export` and `private` were there. Make 4.4 does not
    export a `private` variable just because `.EXPORT_ALL_VARIABLES` is set.
    An explicit `export` still does.
    """
    exported = False
    private = False
    changed = True
    while changed:
        changed = False
        for prefix in ("override ", "export ", "private "):
            if text.startswith(prefix):
                exported = exported or prefix == "export "
                private = private or prefix == "private "
                text = text[len(prefix) :].lstrip()
                changed = True
    return text, exported, private


def _line_has_override(line: str) -> bool:
    """True when `override` is one of the prefixes on this assignment."""
    text = line.strip()
    while text:
        if text.startswith("override "):
            return True
        if text.startswith("export ") or text.startswith("private "):
            text = text.split(" ", 1)[1].lstrip()
            continue
        return False
    return False


def _recipe_prefix_char(value: str) -> str:
    """The recipe marker make will use. An empty value is a tab."""
    if not value:
        return "\t"
    return value[0]


def _split_shellflags(text: str) -> List[str]:
    """Words of `.SHELLFLAGS`, keeping a quoted or backslash-escaped argument."""
    words: List[str] = []
    buf: List[str] = []
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == quote:
                quote = ""
            elif char == "\\" and quote != "'" and index + 1 < len(text):
                buf.append(text[index + 1])
                index += 2
                continue
            else:
                buf.append(char)
            index += 1
            continue
        if char in " \t":
            if buf:
                words.append("".join(buf))
                buf = []
            index += 1
            continue
        if char in "'\"":
            quote = char
            index += 1
            continue
        if char == "\\" and index + 1 < len(text):
            buf.append(text[index + 1])
            index += 2
            continue
        buf.append(char)
        index += 1
    if buf:
        words.append("".join(buf))
    return words


def _shellflags_effect(flags: str) -> tuple:
    """`(script, recipe_is_the_command)` for this `.SHELLFLAGS` value.

    `sh -c script recipe` runs `script`. The recipe is `$0` and is not the
    command. `-c` with no following word, or a following word that is itself
    a flag (`-c -x`), runs the recipe. No `-c` at all, including empty flags,
    passes the recipe to the shell as a filename.
    """
    words = _split_shellflags(flags) if flags.strip() else []
    for index, word in enumerate(words):
        if word.startswith("-") and not word.startswith("--") and "c" in word[1:]:
            nxt = words[index + 1] if index + 1 < len(words) else None
            if nxt is not None and not nxt.startswith("-"):
                return nxt, False
            return "", True
    return "", False


def _effective_shellflags(parsed: "_MakeFile", rule: Optional["_Rule"], command_line: Dict[str, str]) -> str:
    """The `.SHELLFLAGS` make will pass when this target's recipe starts.

    A target `override` beats the command line. A global `override` does too,
    and it beats a target value that is not `override`. The command line beats
    every non-override assignment. A target value beats the global makefile.
    Neither set means `-c`, so the recipe itself is the command.
    """
    cli = command_line.get(".SHELLFLAGS")
    target = None
    target_override = False
    if rule is not None and ".SHELLFLAGS" in rule.local:
        target = rule.local[".SHELLFLAGS"]
        target_override = ".SHELLFLAGS" in rule.local_override
    global_value = parsed.variables.get(".SHELLFLAGS") if ".SHELLFLAGS" in parsed.makefile_set else None
    global_override = ".SHELLFLAGS" in parsed.var_override and global_value is not None
    if target is not None and target_override:
        return target
    if global_override and global_value is not None:
        return global_value
    if cli is not None:
        return cli
    if target is not None:
        return target
    if global_value is not None:
        return global_value
    return "-c"


def _assignment(line: str) -> Optional[tuple]:
    """`(name, operator, value, exported)` or None.

    `export` / `override` / `private` may stack. `export X =` is exported.
    `export X` with no operator is not an assignment.
    """
    stripped, exported, private = _strip_var_prefixes(line.strip())
    for op in _ASSIGN_OP:
        slot = stripped.find(op)
        if slot <= 0:
            continue
        name = stripped[:slot].strip()
        if _MAKE_NAME.fullmatch(name):
            return name, op, stripped[slot + len(op) :].strip(), exported, private
    slot = stripped.find("=")
    if slot <= 0:
        return None
    name = stripped[:slot].strip()
    if _MAKE_NAME.fullmatch(name):
        return name, "=", stripped[slot + 1 :].strip(), exported, private
    return None


@dataclass
class _Cond:
    """One `ifeq` / `ifdef` frame.

    `open` means a `$(shell)` in the condition hid its output, so both
    branches are read. A known condition leaves the untaken branch unread.
    """

    live: bool
    seen: bool
    open: bool = False


def _conds_live(frames: Sequence[_Cond]) -> bool:
    return all(frame.live for frame in frames)


def _cond_word(line: str) -> tuple:
    """`(keyword, rest)`. `ifeq(` with no space is still the keyword.

    `ifdef` and `ifndef` take a name, not parentheses. `else ifeq` is two
    keywords, so the rest is parsed again.
    """
    for word in ("ifeq", "ifneq", "ifdef", "ifndef", "else", "endif"):
        if line == word or line.startswith(word + " ") or line.startswith(word + "("):
            return word, line[len(word) :].lstrip()
    return "", ""


def _quoted_arg(text: str, index: int, quote: str) -> Optional[tuple]:
    buf: List[str] = []
    cursor = index + 1
    while cursor < len(text):
        if text[cursor] == quote:
            return "".join(buf), cursor + 1
        buf.append(text[cursor])
        cursor += 1
    return None


def _ifeq_pair(text: str) -> Optional[tuple]:
    """The two texts of `ifeq (` / `ifeq "` / `ifeq '`.

    Parentheses keep a space after `(` and before `)`. Spaces around the
    comma are dropped. Quotes keep the bytes between them. None when this
    is not one of those three forms.
    """
    index = 0
    while index < len(text) and text[index].isspace():
        index += 1
    if index >= len(text):
        return None
    if text[index] in "'\"":
        first = _quoted_arg(text, index, text[index])
        if first is None:
            return None
        left, index = first
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text) or text[index] not in "'\"":
            return None
        second = _quoted_arg(text, index, text[index])
        if second is None:
            return None
        return left, second[0]
    if text[index] != "(":
        return None
    depth = 0
    comma = -1
    close = -1
    for cursor in range(index, len(text)):
        char = text[cursor]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                close = cursor
                break
        elif char == "," and depth == 1 and comma < 0:
            comma = cursor
    if comma < 0 or close < 0:
        return None
    return text[index + 1 : comma].rstrip(), text[comma + 1 : close].lstrip()


def _expanded_text(text: str, parsed: _MakeFile, pending: List[str]) -> tuple:
    """`(expanded, unknown)`. Unknown when a `$(shell)` ran and its output is not known."""
    before = len(parsed.immediate_shells)
    value = _expand_read(text, parsed, pending)
    return value, len(parsed.immediate_shells) > before


def _condition_holds(kind: str, args: str, parsed: _MakeFile, pending: List[str]) -> tuple:
    """`(branch taken, output unknown)`. The condition is expanded either way."""
    if kind in {"ifeq", "ifneq"}:
        pair = _ifeq_pair(args)
        if pair is None:
            return True, True
        left, left_unknown = _expanded_text(pair[0], parsed, pending)
        right, right_unknown = _expanded_text(pair[1], parsed, pending)
        if left_unknown or right_unknown:
            return True, True
        equal = left == right
        return (equal if kind == "ifeq" else not equal), False
    name, unknown = _expanded_text(args, parsed, pending)
    if unknown:
        return True, True
    defined = bool(_var_env(parsed).get(name.strip(), ""))
    return (defined if kind == "ifdef" else not defined), False


def _push_condition(kind: str, args: str, frames: List[_Cond], parsed: _MakeFile, pending: List[str]) -> None:
    if not _conds_live(frames):
        # A dead branch is not parsed. Its condition does not run.
        frames.append(_Cond(False, True, False))
        return
    taken, unknown = _condition_holds(kind, args, parsed, pending)
    if unknown:
        frames.append(_Cond(True, False, True))
        return
    frames.append(_Cond(taken, taken, False))


def _note_shell_script(parsed: _MakeFile, variables: Dict[str, str], body: str) -> None:
    """A `!=` body is a shell script. Each line is its own command."""
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if lines:
        _note_immediate(parsed, variables, lines)


def _split_rule(line: str) -> Optional[tuple]:
    """Return targets, remainder after the first unquoted single colon."""
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"":
            quote = char
        elif char == "\\" and index + 1 < len(line):
            index += 2
            continue
        elif char == ":":
            if line.startswith(":=", index) or line.startswith("::=", index):
                return None
            targets = line[:index].strip()
            rest = line[index + 1 :]
            if rest.startswith(":"):
                rest = rest[1:]
            if targets:
                return targets, rest.strip()
            return None
        index += 1
    return None


def _apply_immediate(parsed: _MakeFile, op: str, value: str, pending: List[str]) -> str:
    """Expand `:=` / `!=` and record the shell make runs while reading it."""
    if op == "!=":
        expanded = _expand_make(value, parsed.variables, read=True, parsed=parsed, pending=pending)
        _note_shell_script(parsed, parsed.variables, expanded)
        _note_immediate(parsed, parsed.variables, _shell_bodies(value))
        return expanded
    if op in {":=", "::="}:
        return _expand_make(value, parsed.variables, read=True, parsed=parsed, pending=pending)
    return value


def _parse_make_lines(lines: Sequence[str], parsed: _MakeFile, *, from_file: bool = True) -> None:
    pending: List[str] = list(lines)
    depth = 0
    while pending and depth < 4:
        depth += 1
        current = pending
        pending = []
        rule_targets: List[str] = []
        in_define = ""
        define_lines: List[str] = []
        define_op = "="
        define_exported = False
        frames: List[_Cond] = []
        for raw_line in current:
            if in_define:
                if raw_line.strip() == "endef":
                    body = "\n".join(define_lines)
                    if define_op in {":=", "::=", "!="}:
                        body = _apply_immediate(parsed, define_op, body, pending)
                    parsed.variables[in_define] = "" if define_op == "!=" else body
                    if define_exported and in_define:
                        parsed.exported.add(in_define)
                        parsed.unexported.discard(in_define)
                    in_define = ""
                    define_lines = []
                    define_exported = False
                else:
                    define_lines.append(raw_line)
                continue
            prefix = parsed.recipe_prefix or "\t"
            if raw_line.startswith(prefix) and rule_targets:
                if not _conds_live(frames):
                    continue
                recipe = raw_line[len(prefix):]
                for target in rule_targets:
                    parsed.rules.setdefault(target, _Rule()).recipes.append(recipe)
                continue
            line = _strip_make_comment(raw_line).strip()
            word, rest = _cond_word(line)
            if word in {"ifeq", "ifneq", "ifdef", "ifndef"}:
                _push_condition(word, rest, frames, parsed, pending)
                continue
            if word == "else" and frames:
                frame = frames[-1]
                if frame.open:
                    frame.live = True
                    else_word, else_rest = _cond_word(rest)
                    if else_word in {"ifeq", "ifneq", "ifdef", "ifndef"}:
                        _condition_holds(else_word, else_rest, parsed, pending)
                elif frame.seen or not _conds_live(frames[:-1]):
                    frame.live = False
                else:
                    else_word, else_rest = _cond_word(rest)
                    if else_word in {"ifeq", "ifneq", "ifdef", "ifndef"}:
                        taken, unknown = _condition_holds(else_word, else_rest, parsed, pending)
                        frame.live = True if unknown else taken
                        frame.seen = True
                        frame.open = unknown
                    else:
                        frame.live = True
                        frame.seen = True
                continue
            if word == "endif" and frames:
                frames.pop()
                continue
            if not line or not _conds_live(frames):
                if line and _conds_live(frames):
                    rule_targets = []
                elif not line and _conds_live(frames):
                    rule_targets = []
                continue
            # A bare `$(eval ...)` or `$(foreach ... $(eval ...))` runs while
            # make reads the file. The generated lines are parsed next.
            if _only_expansions(line):
                _expand_make(line, parsed.variables, read=True, parsed=parsed, pending=pending)
                rule_targets = []
                continue
            head, head_exported, _head_private = _strip_var_prefixes(line)
            if head.startswith("define ") or head == "define":
                header = head[len("define ") :].strip() if head.startswith("define ") else ""
                define_op = "="
                name = header
                for op in _ASSIGN_OP + ("=",):
                    if header.endswith(op) or f" {op}" in header:
                        name = header.split(op, 1)[0].strip()
                        define_op = op if op != "=" or header.find("=") >= 0 else "="
                        break
                in_define = name.split()[0] if name else ""
                define_exported = head_exported
                rule_targets = []
                continue
            if line == "export":
                parsed.export_all = True
                rule_targets = []
                continue
            if line == "unexport" or line.startswith("unexport "):
                for name in line[len("unexport") :].split():
                    parsed.unexported.add(name)
                    parsed.exported.discard(name)
                rule_targets = []
                continue
            if line.startswith("export ") and _assignment(line) is None:
                for name in line[len("export ") :].split():
                    if _MAKE_NAME.fullmatch(name):
                        parsed.exported.add(name)
                        parsed.unexported.discard(name)
                rule_targets = []
                continue
            expanded_directive = False
            for prefix in ("vpath", "load", "-load", "undefine"):
                if line != prefix and not line.startswith(prefix + " "):
                    continue
                # `load = $(shell ...)` is an assignment. Make does not run it
                # while reading. `load $(shell ...)` is the directive.
                rest = line[len(prefix) :].lstrip()
                if rest.startswith(("=", ":=", "::=", "!=", "+=", "?=")):
                    break
                _expand_read(rest, parsed, pending)
                expanded_directive = True
                break
            if expanded_directive:
                rule_targets = []
                continue
            included = False
            for prefix in ("include ", "-include ", "sinclude "):
                if line.startswith(prefix):
                    # `include $(shell ...)` runs while the line is read.
                    # The path list stays literal; only the shell is recorded.
                    body = line[len(prefix) :]
                    _expand_read(body, parsed, pending)
                    parsed.includes.extend(body.split())
                    included = True
                    break
            if included:
                rule_targets = []
                continue
            assigned = _assignment(line)
            rule = _split_rule(line) if assigned is None else None
            if rule is not None:
                target_text, rest = rule
                specific = _assignment(rest)
                targets = target_text.split()
                if specific is not None:
                    name, op, value, exported, private = specific
                    value = _apply_immediate(parsed, op, value, pending)
                    overrides_value = _line_has_override(rest)
                    for target in targets:
                        item = parsed.rules.setdefault(target, _Rule())
                        item.local[name] = value
                        if overrides_value:
                            item.local_override.add(name)
                        else:
                            item.local_override.discard(name)
                        if exported:
                            item.exported.add(name)
                            item.unexported.discard(name)
                        if private:
                            item.private.add(name)
                    # A target-specific line does not start a recipe. The next
                    # tab line is "recipe commences before first target".
                    rule_targets = []
                    continue
                inline = ""
                prereq_text = rest
                if ";" in rest:
                    prereq_text, _, inline = rest.partition(";")
                prereqs = prereq_text.split()
                # Prerequisites expand at read time, including a pattern the
                # goal never builds and including `make -n`. `$$` stays one
                # dollar. The second pass is below, and only for a match.
                pattern = any("%" in target for target in targets)
                expanded = _expand_read(prereq_text, parsed, pending)
                # Make 4.3 second-expands every explicit rule. Make 4.4 only
                # expands a target it is about to update; those stay on the rule.
                if parsed.second_on and not pattern and _second_expands_every_rule():
                    parsed.second_texts.append(expanded)
                if ".SUFFIXES" in targets:
                    # Empty prerequisites clear the list, including the defaults.
                    # A later `.SUFFIXES: .foo` adds to whatever remains.
                    parsed.suffix_ops.append(prereqs)
                if ".EXPORT_ALL_VARIABLES" in targets:
                    parsed.export_all = True
                for target in targets:
                    item = parsed.rules.setdefault(target, _Rule())
                    item.prereqs = prereqs
                    if parsed.second_on:
                        item.prereq_text = expanded
                        item.second = True
                    if inline.strip():
                        item.recipes.append(inline.strip())
                    if "%" in target:
                        parsed.patterns.append((target, item))
                    elif not parsed.default_goal and not target.startswith("."):
                        parsed.default_goal = target
                if ".SECONDEXPANSION" in targets:
                    # Rules above this line are not expanded a second time.
                    parsed.second_on = True
                # A pattern keeps its recipe. Make still will not build `%` as a goal.
                rule_targets = list(targets)
                continue
            if assigned is not None:
                name, op, value, exported, private = assigned
                if op == "+=":
                    value = (parsed.variables.get(name, "") + " " + value).strip()
                elif op == "?=" and name in parsed.variables:
                    rule_targets = []
                    continue
                else:
                    value = _apply_immediate(parsed, op, value, pending)
                parsed.variables[name] = value
                if from_file:
                    parsed.makefile_set.add(name)
                    if _line_has_override(line):
                        parsed.var_override.add(name)
                    else:
                        parsed.var_override.discard(name)
                if name == ".RECIPEPREFIX" and (
                    _line_has_override(line) or not parsed.prefix_from_cli
                ):
                    parsed.recipe_prefix = _recipe_prefix_char(value)
                if exported:
                    parsed.exported.add(name)
                    parsed.unexported.discard(name)
                if private:
                    parsed.private.add(name)
                rule_targets = []
                continue
            rule_targets = []


def _load_make(
    path: Path, root: Path, seen: set, parsed: _MakeFile, *, keep_goal: bool = False,
) -> Optional[str]:
    """Read one makefile. `keep_goal` leaves the default target unchanged.

    GNU make reads `MAKEFILES` first and never takes the default goal from
    those files. Their rules still apply when a later target uses them.
    """
    goal = parsed.default_goal
    try:
        return _load_make_body(path, root, seen, parsed, keep_goal=keep_goal)
    finally:
        if keep_goal:
            parsed.default_goal = goal


def _load_make_body(
    path: Path, root: Path, seen: set, parsed: _MakeFile, *, keep_goal: bool,
) -> Optional[str]:
    if len(seen) >= _MAX_FILES:
        return "Makefile 引用过多，无法在执行前检查配方，已拒绝执行"
    key = str(path)
    if key in seen:
        return None
    seen.add(key)
    if path.is_symlink():
        return "Makefile 是符号链接或硬链接，已拒绝执行"
    from tiancode.core.path_safety import is_shared_hardlink

    if is_shared_hardlink(path):
        return "Makefile 是符号链接或硬链接，已拒绝执行"
    text = _owned_text(path)
    if text is None:
        return "Makefile 无法作为普通文件读取，已拒绝执行"
    parsed.make_names.append(path.name)
    if len(text) > _MAX_TEXT:
        return "Makefile 过大，无法在执行前检查配方，已拒绝执行"
    before = list(parsed.includes)
    _parse_make_lines(_join_continuations(text), parsed)
    base = path.parent
    for raw in parsed.includes[len(before) :]:
        dest = _inside(root, raw, base)
        if dest is None:
            return "Makefile 引入了工作区外的文件，已拒绝执行"
        if not dest.exists():
            continue
        reason = _load_make(dest, root, seen, parsed, keep_goal=keep_goal)
        if reason:
            return reason
    return None


def _stated_path(root: Path, raw: str, base: Path) -> tuple:
    """A makefile path that is not resolved through its final symlink."""
    text = raw.strip().strip("'\"")
    if not text or text.startswith("-"):
        return None, "make 的 MAKEFILES 路径无法确认，已拒绝执行"
    path = Path(text)
    dest = path if path.is_absolute() else base / path
    try:
        parent = dest.parent.resolve()
        parent.relative_to(root)
    except (OSError, ValueError):
        return None, "make 的 MAKEFILES 越出工作区，已拒绝执行"
    final = parent / dest.name
    if final.is_symlink():
        try:
            final.resolve().relative_to(root)
        except (OSError, ValueError):
            return None, "make 的 MAKEFILES 越出工作区，已拒绝执行"
    try:
        final.relative_to(root)
    except ValueError:
        return None, "make 的 MAKEFILES 越出工作区，已拒绝执行"
    return final, None


def _pattern_rule(parsed: _MakeFile, target: str) -> Optional[_Rule]:
    for pattern, rule in parsed.patterns:
        if "%" not in pattern or not _has_recipe(rule):
            continue
        prefix, _, suffix = pattern.partition("%")
        if target.startswith(prefix) and target.endswith(suffix) and len(target) >= len(prefix) + len(suffix):
            return rule
    return None


def _has_recipe(rule: Optional[_Rule]) -> bool:
    return rule is not None and any(_recipe_text(line) for line in rule.recipes)


def _active_suffixes(parsed: _MakeFile) -> List[str]:
    if not parsed.suffix_ops:
        return list(_DEFAULT_SUFFIXES)
    suffixes = list(_DEFAULT_SUFFIXES)
    for op in parsed.suffix_ops:
        if not op:
            suffixes = []
            continue
        for item in op:
            if item not in suffixes:
                suffixes.append(item)
    return suffixes


def _prereq_present(directory: Path, name: str) -> bool:
    """True when make would find this prerequisite. The file is not opened."""
    path = directory / name
    return path.is_symlink() or path.exists()


def _suffix_rule(parsed: _MakeFile, target: str, directory: Path) -> Optional[_Rule]:
    """A suffix rule make would run because its prerequisite is already on disk.

    A file that still has to be built is not chased. The longest target suffix
    wins, then prerequisite suffixes follow the suffix list. This is the part
    of GNU make's search that decides the cases covered by the tests.
    """
    suffixes = _active_suffixes(parsed)
    matching = [suffix for suffix in suffixes if suffix and target.endswith(suffix) and target != suffix]
    matching.sort(key=len, reverse=True)
    for target_suffix in matching:
        stem = target[: -len(target_suffix)]
        if not stem:
            continue
        for source_suffix in suffixes:
            rule = parsed.rules.get(source_suffix + target_suffix)
            if not _has_recipe(rule):
                continue
            if _prereq_present(directory, stem + source_suffix):
                return rule
    for source_suffix in suffixes:
        rule = parsed.rules.get(source_suffix)
        # The key is the suffix itself (`.sh:`), so `.c.o` is not selected here.
        if rule is None or not _has_recipe(rule):
            continue
        if _prereq_present(directory, target + source_suffix):
            return rule
    return None


def _recipe_text(line: str) -> str:
    text = line.strip()
    # An empty string is a substring of "@+-", so the test has to be on one character.
    while text and text[0] in "@+-":
        text = text[1:].lstrip()
    return text


def _var_env(parsed: _MakeFile) -> Dict[str, str]:
    """Makefile variables with the command line laid over them.

    A command-line assignment replaces the file, which is how `FOO=$(shell ...)`
    on the `make` command still runs when the prerequisite is `$(FOO)`.
    """
    env = dict(parsed.variables)
    env.update(parsed.command_line)
    return env


def _expand_read(text: str, parsed: _MakeFile, pending: Optional[List[str]]) -> str:
    """Expand `text` the way make does while reading, recording every `$(shell)`."""
    return _expand_make(text, _var_env(parsed), read=True, parsed=parsed, pending=pending)


def _note_immediate(parsed: _MakeFile, variables: Dict[str, str], bodies: Sequence[str]) -> None:
    """Remember `$(shell)` bodies with the SHELL make had expanded so far.

    A later makefile line does not change a function that already ran. The
    command line is applied when the bodies are checked, because it overrides
    every assignment in the file.
    """
    shell = variables.get("SHELL", "")
    for body in bodies:
        text = body.strip()
        if text:
            parsed.immediate_shells.append((shell, text))


def _command_value(command_line: Dict[str, str], variables: Dict[str, str], name: str) -> Optional[str]:
    """The command-line assignment, otherwise the makefile value.

    None means neither set it. An empty command-line value is still set:
    make uses that empty string instead of the makefile.
    """
    if name in command_line:
        return command_line[name]
    if name in variables:
        return variables[name]
    return None


def _placed_in(root: Path, path: Path) -> bool:
    """True when this path's own name is inside the workspace. Symlinks stay put."""
    try:
        path.absolute().relative_to(root)
    except ValueError:
        return False
    return True


def _make_program_reason(program: str, directory: Path, root: Path, what: str) -> Optional[str]:
    """Refuse when make will exec `program` and that program is dangerous.

    `/bin/sh` is a symlink and stays allowed. A bare name is a PATH search,
    not a file in this directory. A workspace symlink is not followed.
    """
    from tiancode.tools.execution import is_dangerous_command

    text = program.strip()
    if not text:
        return None
    if is_dangerous_command(text):
        return f"make 的 {what} 会执行高危命令，已拒绝执行"
    if "/" not in text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = directory / path
    from tiancode.core.launch_guard import _read_trusted, _text_runs_danger
    from tiancode.core.path_safety import is_shared_hardlink

    if path.is_symlink() or is_shared_hardlink(path):
        if _placed_in(root, path):
            return f"make 的 {what} 是符号链接，已拒绝执行"
        return None
    if not path.is_file():
        return None
    body, error = _read_trusted(path)
    if error:
        if _placed_in(root, path):
            return f"make 的 {what} 无法作为普通文件读取，已拒绝执行"
        return None
    if body and "\x00" not in body[:1024] and _text_runs_danger(body):
        return f"make 的 {what} 脚本含高危命令，已拒绝执行"
    return None


def _dangerous_recipe(text: str) -> bool:
    from tiancode.tools.execution import is_dangerous_command

    command = _recipe_text(text)
    if not command:
        return False
    if is_dangerous_command(command):
        return True
    return any(is_dangerous_command(body) for body in _shell_bodies(command))


# GNU make 4.3's built-in order for the rules that were proved to run.
# An empty target suffix is the link rule (`%: %.o` before `%: %.c`).
# A `.c` and a `.cc` for the same stem use `CC`, which is make's order.
# Linking a lone `.cc` / `.cpp` / `.C` uses `CXX`. Linking a lone `.s` or
# `.S` uses `CC`, not `AS`. `.c` from `.l` also runs `RM`. `.ln` from `.y`
# or `.l` runs that tool, `LINT`, and `RM`. `.c` wins over `.y` for `.ln`
# when `foo.c` is current. A newer `foo.y` rebuilds `foo.c` with `YACC`
# before `LINT`, and that step does not use `RM`. An older `foo.y` does
# not lose to a newer `foo.l`.
_BUILTIN_RULES = (
    (".ln", ".c", ("LINT",)),
    (".ln", ".y", ("YACC", "LINT", "RM")),
    (".ln", ".l", ("LEX", "LINT", "RM")),
    (".c", ".y", ("YACC",)),
    (".c", ".l", ("LEX", "RM")),
    (".c", ".w", ("CTANGLE",)),
    (".f", ".F", ("FC",)),
    (".f", ".r", ("FC",)),
    (".m", ".ym", ("YACC",)),
    (".r", ".l", ("LEX",)),
    (".o", ".c", ("CC",)),
    (".o", ".cc", ("CXX",)),
    (".o", ".C", ("CXX",)),
    (".o", ".cpp", ("CXX",)),
    (".o", ".p", ("PC",)),
    (".o", ".f", ("FC",)),
    (".o", ".F", ("FC",)),
    (".o", ".m", ("OBJC",)),
    (".o", ".r", ("FC",)),
    (".o", ".s", ("AS",)),
    (".o", ".S", ("CC",)),
    (".o", ".mod", ("M2C",)),
    (".s", ".S", ("CC",)),
    (".sym", ".def", ("M2C",)),
    (".dvi", ".tex", ("TEX",)),
    (".dvi", ".texinfo", ("TEXI2DVI",)),
    (".dvi", ".texi", ("TEXI2DVI",)),
    (".dvi", ".txinfo", ("TEXI2DVI",)),
    (".info", ".texinfo", ("MAKEINFO",)),
    (".info", ".texi", ("MAKEINFO",)),
    (".info", ".txinfo", ("MAKEINFO",)),
    (".tex", ".w", ("CWEAVE",)),
    (".tex", ".web", ("WEAVE",)),
    (".p", ".web", ("TANGLE",)),
    ("", ".o", ("CC",)),
    ("", ".c", ("CC",)),
    ("", ".cc", ("CXX",)),
    ("", ".C", ("CXX",)),
    ("", ".cpp", ("CXX",)),
    ("", ".p", ("PC",)),
    ("", ".f", ("FC",)),
    ("", ".F", ("FC",)),
    ("", ".m", ("OBJC",)),
    ("", ".r", ("FC",)),
    ("", ".s", ("CC",)),
    ("", ".S", ("CC",)),
    ("", ".mod", ("M2C",)),
)


@dataclass(frozen=True)
class _Macro:
    """A recipe variable that expands to a tool plus the flags make splices in."""

    name: str
    tools: tuple
    flags: tuple


# Defaults copied from `make -p -f /dev/null` on GNU make 4.3. A user value
# replaces that text, so `COMPILE.c=./tool` does not run `CC` or `CFLAGS`.
_MACRO_DEFAULTS = {
    "COMPILE.c": "$(CC) $(CFLAGS) $(CPPFLAGS) $(TARGET_ARCH) -c",
    "COMPILE.cc": "$(CXX) $(CXXFLAGS) $(CPPFLAGS) $(TARGET_ARCH) -c",
    "COMPILE.cpp": "$(COMPILE.cc)",
    "COMPILE.C": "$(COMPILE.cc)",
    "COMPILE.f": "$(FC) $(FFLAGS) $(TARGET_ARCH) -c",
    "COMPILE.F": "$(FC) $(FFLAGS) $(CPPFLAGS) $(TARGET_ARCH) -c",
    "COMPILE.p": "$(PC) $(PFLAGS) $(CPPFLAGS) $(TARGET_ARCH) -c",
    "COMPILE.m": "$(OBJC) $(OBJCFLAGS) $(CPPFLAGS) $(TARGET_ARCH) -c",
    "COMPILE.r": "$(FC) $(FFLAGS) $(RFLAGS) $(TARGET_ARCH) -c",
    "COMPILE.s": "$(AS) $(ASFLAGS) $(TARGET_MACH)",
    "COMPILE.S": "$(CC) $(ASFLAGS) $(CPPFLAGS) $(TARGET_MACH) -c",
    "COMPILE.mod": "$(M2C) $(M2FLAGS) $(MODFLAGS) $(TARGET_ARCH)",
    "COMPILE.def": "$(M2C) $(M2FLAGS) $(DEFFLAGS) $(TARGET_ARCH)",
    "LINK.o": "$(CC) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.c": "$(CC) $(CFLAGS) $(CPPFLAGS) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.cc": "$(CXX) $(CXXFLAGS) $(CPPFLAGS) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.cpp": "$(LINK.cc)",
    "LINK.C": "$(LINK.cc)",
    "LINK.f": "$(FC) $(FFLAGS) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.F": "$(FC) $(FFLAGS) $(CPPFLAGS) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.p": "$(PC) $(PFLAGS) $(CPPFLAGS) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.m": "$(OBJC) $(OBJCFLAGS) $(CPPFLAGS) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.r": "$(FC) $(FFLAGS) $(RFLAGS) $(LDFLAGS) $(TARGET_ARCH)",
    "LINK.s": "$(CC) $(ASFLAGS) $(LDFLAGS) $(TARGET_MACH)",
    "LINK.S": "$(CC) $(ASFLAGS) $(CPPFLAGS) $(LDFLAGS) $(TARGET_MACH)",
    "PREPROCESS.F": "$(FC) $(FFLAGS) $(CPPFLAGS) $(TARGET_ARCH) -F",
    "PREPROCESS.r": "$(FC) $(FFLAGS) $(RFLAGS) $(TARGET_ARCH) -F",
    "PREPROCESS.S": "$(CC) -E $(CPPFLAGS)",
    "YACC.y": "$(YACC) $(YFLAGS)",
    "YACC.m": "$(YACC) $(YFLAGS)",
    "LEX.l": "$(LEX) $(LFLAGS) -t",
    "LEX.m": "$(LEX) $(LFLAGS) -t",
    "LINT.c": "$(LINT) $(LINTFLAGS) $(CPPFLAGS) $(TARGET_ARCH)",
}
_RULE_MACROS = {
    (".ln", ".c"): (_Macro("LINT.c", ("LINT",), ("LINTFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".ln", ".y"): (
        _Macro("YACC.y", ("YACC",), ("YFLAGS",)),
        _Macro("LINT.c", ("LINT",), ("LINTFLAGS", "CPPFLAGS", "TARGET_ARCH")),
    ),
    (".ln", ".l"): (
        _Macro("LEX.l", ("LEX",), ("LFLAGS",)),
        _Macro("LINT.c", ("LINT",), ("LINTFLAGS", "CPPFLAGS", "TARGET_ARCH")),
    ),
    (".c", ".y"): (_Macro("YACC.y", ("YACC",), ("YFLAGS",)),),
    (".c", ".l"): (_Macro("LEX.l", ("LEX",), ("LFLAGS",)),),
    (".f", ".F"): (_Macro("PREPROCESS.F", ("FC",), ("FFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".f", ".r"): (_Macro("PREPROCESS.r", ("FC",), ("FFLAGS", "RFLAGS", "TARGET_ARCH")),),
    (".m", ".ym"): (_Macro("YACC.m", ("YACC",), ("YFLAGS",)),),
    (".r", ".l"): (_Macro("LEX.l", ("LEX",), ("LFLAGS",)),),
    (".o", ".c"): (_Macro("COMPILE.c", ("CC",), ("CFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".o", ".cc"): (_Macro("COMPILE.cc", ("CXX",), ("CXXFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".o", ".C"): (_Macro("COMPILE.C", ("CXX",), ("CXXFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".o", ".cpp"): (_Macro("COMPILE.cpp", ("CXX",), ("CXXFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".o", ".p"): (_Macro("COMPILE.p", ("PC",), ("PFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".o", ".f"): (_Macro("COMPILE.f", ("FC",), ("FFLAGS", "TARGET_ARCH")),),
    (".o", ".F"): (_Macro("COMPILE.F", ("FC",), ("FFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".o", ".m"): (_Macro("COMPILE.m", ("OBJC",), ("OBJCFLAGS", "CPPFLAGS", "TARGET_ARCH")),),
    (".o", ".r"): (_Macro("COMPILE.r", ("FC",), ("FFLAGS", "RFLAGS", "TARGET_ARCH")),),
    (".o", ".s"): (_Macro("COMPILE.s", ("AS",), ("ASFLAGS", "TARGET_MACH")),),
    (".o", ".S"): (_Macro("COMPILE.S", ("CC",), ("ASFLAGS", "CPPFLAGS", "TARGET_MACH")),),
    (".o", ".mod"): (_Macro("COMPILE.mod", ("M2C",), ("M2FLAGS", "MODFLAGS", "TARGET_ARCH")),),
    (".s", ".S"): (_Macro("PREPROCESS.S", ("CC",), ("CPPFLAGS",)),),
    (".sym", ".def"): (_Macro("COMPILE.def", ("M2C",), ("M2FLAGS", "DEFFLAGS", "TARGET_ARCH")),),
    ("", ".o"): (_Macro("LINK.o", ("CC",), ("LDFLAGS", "TARGET_ARCH")),),
    ("", ".c"): (_Macro("LINK.c", ("CC",), ("CFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".cc"): (_Macro("LINK.cc", ("CXX",), ("CXXFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".C"): (_Macro("LINK.C", ("CXX",), ("CXXFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".cpp"): (_Macro("LINK.cpp", ("CXX",), ("CXXFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".p"): (_Macro("LINK.p", ("PC",), ("PFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".f"): (_Macro("LINK.f", ("FC",), ("FFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".F"): (_Macro("LINK.F", ("FC",), ("FFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".m"): (_Macro("LINK.m", ("OBJC",), ("OBJCFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".r"): (_Macro("LINK.r", ("FC",), ("FFLAGS", "RFLAGS", "LDFLAGS", "TARGET_ARCH")),),
    ("", ".s"): (_Macro("LINK.s", ("CC",), ("ASFLAGS", "LDFLAGS", "TARGET_MACH")),),
    ("", ".S"): (_Macro("LINK.S", ("CC",), ("ASFLAGS", "CPPFLAGS", "LDFLAGS", "TARGET_MACH")),),
    ("", ".mod"): (_Macro("COMPILE.mod", ("M2C",), ("M2FLAGS", "MODFLAGS", "TARGET_ARCH")),),
}
# Variables that sit beside the macro in the recipe, so overriding the macro
# does not stop them. `$(LINK.o) $^ $(LOADLIBES) $(LDLIBS)` is the link line.
_OUTSIDE_FLAGS = {
    (".o", ".c"): ("OUTPUT_OPTION",),
    (".o", ".cc"): ("OUTPUT_OPTION",),
    (".o", ".C"): ("OUTPUT_OPTION",),
    (".o", ".cpp"): ("OUTPUT_OPTION",),
    (".o", ".p"): ("OUTPUT_OPTION",),
    (".o", ".f"): ("OUTPUT_OPTION",),
    (".o", ".F"): ("OUTPUT_OPTION",),
    (".o", ".m"): ("OUTPUT_OPTION",),
    (".o", ".r"): ("OUTPUT_OPTION",),
    (".f", ".F"): ("OUTPUT_OPTION",),
    (".f", ".r"): ("OUTPUT_OPTION",),
    ("", ".o"): ("LOADLIBES", "LDLIBS"),
    ("", ".c"): ("LOADLIBES", "LDLIBS"),
    ("", ".cc"): ("LOADLIBES", "LDLIBS"),
    ("", ".C"): ("LOADLIBES", "LDLIBS"),
    ("", ".cpp"): ("LOADLIBES", "LDLIBS"),
    ("", ".p"): ("LOADLIBES", "LDLIBS"),
    ("", ".f"): ("LOADLIBES", "LDLIBS"),
    ("", ".F"): ("LOADLIBES", "LDLIBS"),
    ("", ".m"): ("LOADLIBES", "LDLIBS"),
    ("", ".r"): ("LOADLIBES", "LDLIBS"),
    ("", ".s"): ("LOADLIBES", "LDLIBS"),
    ("", ".S"): ("LOADLIBES", "LDLIBS"),
    (".info", ".texi"): ("MAKEINFO_FLAGS",),
    (".info", ".texinfo"): ("MAKEINFO_FLAGS",),
    (".info", ".txinfo"): ("MAKEINFO_FLAGS",),
    (".dvi", ".texi"): ("TEXI2DVI_FLAGS",),
    (".dvi", ".texinfo"): ("TEXI2DVI_FLAGS",),
    (".dvi", ".txinfo"): ("TEXI2DVI_FLAGS",),
    ("archive", ""): ("ARFLAGS",),
}


def _make_refs(text: str) -> List[str]:
    return [left or right for left, right in _MAKE_REF.findall(text)]


def _macro_is_set(
    name: str,
    command_line: Dict[str, str],
    variables: Dict[str, str],
    depth: int = 0,
) -> bool:
    """True when a user assignment replaces this macro before the built-in tool."""
    if depth > 8:
        return False
    if _command_value(command_line, variables, name) is not None:
        return True
    default = _MACRO_DEFAULTS.get(name, "")
    return any(
        ref in _MACRO_DEFAULTS and _macro_is_set(ref, command_line, variables, depth + 1)
        for ref in _make_refs(default)
    )


def _deep_names(
    text: str,
    command_line: Dict[str, str],
    variables: Dict[str, str],
    depth: int = 0,
) -> set:
    found: set = set()
    if depth > 8:
        return found
    for name in _make_refs(text):
        found.add(name)
        user = _command_value(command_line, variables, name)
        if user is not None:
            found |= _deep_names(user, command_line, variables, depth + 1)
        elif name in _MACRO_DEFAULTS:
            found |= _deep_names(_MACRO_DEFAULTS[name], command_line, variables, depth + 1)
    return found


def _effective_names(
    name: str,
    command_line: Dict[str, str],
    variables: Dict[str, str],
    depth: int = 0,
) -> set:
    """Names the value make would actually expand for this macro still mentions."""
    if depth > 8:
        return set()
    user = _command_value(command_line, variables, name)
    if user is not None:
        return _deep_names(user, command_line, variables, depth + 1)
    found: set = set()
    for ref in _make_refs(_MACRO_DEFAULTS.get(name, "")):
        if ref in _MACRO_DEFAULTS:
            found |= _effective_names(ref, command_line, variables, depth + 1)
        else:
            found.add(ref)
    return found


def _active_macro_value(
    name: str,
    command_line: Dict[str, str],
    variables: Dict[str, str],
    depth: int = 0,
):
    """`(label, text)` of the user value that replaces this macro, if one does."""
    if depth > 8:
        return None
    user = _command_value(command_line, variables, name)
    if user is not None:
        return name, user
    if not _macro_is_set(name, command_line, variables, depth):
        return None
    for ref in _make_refs(_MACRO_DEFAULTS.get(name, "")):
        if ref in _MACRO_DEFAULTS:
            found = _active_macro_value(ref, command_line, variables, depth + 1)
            if found:
                return found
    return None


def _hidden_tools(key: tuple, command_line: Dict[str, str], variables: Dict[str, str]) -> set:
    """Tools this rule will not exec because a recipe macro replaced them."""
    hidden: set = set()
    for macro in _RULE_MACROS.get(key, ()):
        if not _macro_is_set(macro.name, command_line, variables):
            continue
        reachable = _effective_names(macro.name, command_line, variables)
        hidden.update(set(macro.tools) - reachable)
    if key == ("checkout", "CO") and _command_value(command_line, variables, "CHECKOUT,v") is not None:
        hidden.add("CO")
    return hidden


def _extra_fragments(
    key: tuple, command_line: Dict[str, str], variables: Dict[str, str]
) -> List[tuple]:
    """`(label, text)` make splices into this rule beyond the bare tool name."""
    found: List[tuple] = []
    seen: set = set()
    for macro in _RULE_MACROS.get(key, ()):
        active = _active_macro_value(macro.name, command_line, variables)
        if active and active[0] not in seen:
            seen.add(active[0])
            found.append(active)
        refs = _effective_names(macro.name, command_line, variables)
        for flag in macro.flags:
            if flag not in refs or flag in seen:
                continue
            chosen = _command_value(command_line, variables, flag)
            if chosen:
                seen.add(flag)
                found.append((flag, chosen))
    for flag in _OUTSIDE_FLAGS.get(key, ()):
        if flag in seen:
            continue
        chosen = _command_value(command_line, variables, flag)
        if chosen:
            seen.add(flag)
            found.append((flag, chosen))
    if key == ("checkout", "CO"):
        override = _command_value(command_line, variables, "CHECKOUT,v")
        if override is not None:
            found.append(("CHECKOUT,v", override))
        else:
            flags = _command_value(command_line, variables, "COFLAGS")
            if flags:
                found.append(("COFLAGS", flags))
    return found


def _command_programs(text: str, *, leading: bool = True) -> List[str]:
    """Program words a shell would exec from this recipe fragment.

    A flag such as `CFLAGS` is spliced into the middle of a command. Its
    first segment is an argument (`./tool` does not run) unless a `;`, `|`,
    or newline starts a new command. A recipe macro replaces the command,
    so its first segment does run. `$(shell)` is always a command.
    """
    programs: List[str] = []
    for index, part in enumerate(_SHELL_SPLIT_OPS.split(text)):
        if not leading and index == 0:
            continue
        word = part.strip()
        while word and word[0] in "@+-":
            word = word[1:].lstrip()
        if not word or word.startswith("#") or word.startswith("$"):
            continue
        programs.append(word.split()[0])
    for body in _shell_bodies(text):
        programs.extend(_command_programs(body))
    return programs


def _fragment_reason(
    text: str,
    directory: Path,
    root: Path,
    what: str,
    *,
    runs: bool,
    as_command: bool = True,
) -> Optional[str]:
    """Refuse a fragment make will exec, or a `$(shell)` it expands while printing.

    `runs` is false under `-n` for an ordinary recipe: the line is printed,
    not started, but `$(shell)` inside it still runs. `as_command` is false
    for a flag spliced into a larger recipe: only a later command and
    `$(shell)` run, not the flag's first word.
    """
    from tiancode.tools.execution import is_dangerous_command

    if runs and _dangerous_recipe(text):
        return f"make 的 {what} 会执行高危命令，已拒绝执行"
    bodies = _shell_bodies(text) if not runs else []
    for body in bodies:
        if is_dangerous_command(body):
            return f"make 的 {what} 会在展开时执行高危 $(shell)，已拒绝执行"
    scan = _command_programs(text, leading=as_command) if runs else []
    for body in bodies:
        scan.extend(_command_programs(body))
    for program in scan:
        reason = _make_program_reason(program, directory, root, what)
        if reason:
            return reason
    return None


def _rule_tools(key: tuple) -> tuple:
    if key == ("archive", ""):
        return ("AR",)
    if key[0] == "checkout":
        return (key[1],)
    for target_suffix, source_suffix, variables in _BUILTIN_RULES:
        if (target_suffix, source_suffix) == key:
            return variables
    return ()


def _stale_steps(intermediate: str, directory: Path, depth: int = 0) -> List[tuple]:
    """`(rule key, produced file)` for built-in sources older than what uses them."""
    if depth > 8 or not intermediate:
        return []
    current = _mtime_ns(directory, intermediate)
    if current is None:
        return []
    for target_suffix, source_suffix, _variables in _BUILTIN_RULES:
        source = _builtin_source(intermediate, target_suffix, source_suffix)
        if not source or not _prereq_present(directory, source):
            continue
        nested = _stale_steps(source, directory, depth + 1)
        source_time = _mtime_ns(directory, source)
        if nested or (source_time is not None and source_time > current):
            return [*nested, ((target_suffix, source_suffix), intermediate)]
        return []
    return []


def _suffix_steps(target: str, directory: Path) -> List[tuple]:
    for target_suffix, source_suffix, _variables in _BUILTIN_RULES:
        source = _builtin_source(target, target_suffix, source_suffix)
        if source and _prereq_present(directory, source):
            return [*_stale_steps(source, directory), ((target_suffix, source_suffix), target)]
    return []


def _matched_steps(target: str, directory: Path) -> List[tuple]:
    """Built-in steps make would run for this target, including a stale source."""
    member = _archive_member(target)
    if member:
        if _prereq_present(directory, member):
            return [*_stale_steps(member, directory), (("archive", ""), target)]
        built = _suffix_steps(member, directory)
        if built:
            return [*built, (("archive", ""), target)]
        return []
    found = _suffix_steps(target, directory)
    if found:
        return found
    programs = _checkout_programs(target, directory)
    if programs:
        return [(("checkout", programs[0]), target)]
    return []


def _step_expands(key: tuple, produced: str, directory: Path) -> bool:
    """True when `-n` still expands this step because make would rebuild it."""
    if key == ("archive", ""):
        member = _archive_member(produced)
        archive = produced[: produced.rfind("(")] if member else ""
        if not archive or _mtime_ns(directory, archive) is None:
            return True
        member_time = _mtime_ns(directory, member)
        archive_time = _mtime_ns(directory, archive)
        return (
            member_time is not None
            and archive_time is not None
            and member_time > archive_time
        )
    if key[0] == "checkout":
        return True
    target_suffix, source_suffix = key
    source = _builtin_source(produced, target_suffix, source_suffix)
    if source and _stale_steps(source, directory):
        return True
    current = _mtime_ns(directory, produced)
    if current is None:
        return True
    source_time = _mtime_ns(directory, source) if source else None
    return source_time is not None and source_time > current


def _fragment_runs(key: tuple, label: str, text: str, *, runs: bool) -> bool:
    """Whether the whole fragment is started, not only a `$(shell)` inside it.

    `CHECKOUT,v` runs under `-n` only when the value starts with `+`. The
    default checkout recipe does, so `COFLAGS` does too. An ordinary flag is
    only started when the recipe itself is.
    """
    if key == ("checkout", "CO") and label == "CHECKOUT,v":
        return runs or text.lstrip().startswith("+")
    if key == ("checkout", "CO") and label == "COFLAGS":
        return True
    return runs


def _builtin_step_reason(
    key: tuple,
    produced: str,
    directory: Path,
    root: Path,
    command_line: Dict[str, str],
    variables: Dict[str, str],
    *,
    runs: bool,
) -> Optional[str]:
    """Refuse tools and spliced text for one built-in step.

    `runs` is false for `-n` and `-q`. The tool variables are not started
    then, except `CO`. Fragments are still expanded when this step is out
    of date, which is when `$(shell)` runs.
    """
    if not runs and not _step_expands(key, produced, directory):
        return None
    hidden = _hidden_tools(key, command_line, variables)
    check_tools = runs or key == ("checkout", "CO")
    if check_tools:
        for variable in _rule_tools(key):
            if variable in hidden:
                continue
            chosen = _command_value(command_line, variables, variable) or ""
            reason = _make_program_reason(chosen, directory, root, variable)
            if reason:
                return reason
    if runs:
        shell = _command_value(command_line, variables, "SHELL") or ""
        reason = _make_program_reason(shell, directory, root, "SHELL")
        if reason:
            return reason
    for label, text in _extra_fragments(key, command_line, variables):
        reason = _fragment_reason(
            text,
            directory,
            root,
            label,
            runs=_fragment_runs(key, label, text, runs=runs),
            as_command=label in _MACRO_DEFAULTS or label == "CHECKOUT,v",
        )
        if reason:
            return reason
    return None


def _builtin_target_reason(
    target: str,
    directory: Path,
    root: Path,
    command_line: Dict[str, str],
    variables: Dict[str, str],
    *,
    runs: bool,
) -> Optional[str]:
    for key, produced in _matched_steps(target, directory):
        reason = _builtin_step_reason(
            key, produced, directory, root, command_line, variables, runs=runs,
        )
        if reason:
            return reason
    return None


def _line_is_forced(line: str) -> bool:
    """True when the recipe prefix contains `+`, which runs under `-n`."""
    text = line.strip()
    forced = False
    while text and text[0] in "@+-":
        forced = forced or text[0] == "+"
        text = text[1:].lstrip()
    return forced


def _phonies(parsed: _MakeFile) -> set:
    rule = parsed.rules.get(".PHONY")
    if rule is None:
        return set()
    return set(rule.prereqs)


def _would_run_recipe(target: str, prereqs: Sequence[str], directory: Path, phonies: set) -> bool:
    """True when make would rebuild this target and therefore expand its recipe."""
    if target in phonies:
        return True
    current = _mtime_ns(directory, target)
    if current is None:
        return True
    for prereq in prereqs:
        if "%" in prereq:
            continue
        if prereq in phonies:
            return True
        stamp = _mtime_ns(directory, prereq)
        if stamp is None or stamp > current:
            return True
    return False


def _builtin_expands(target: str, directory: Path) -> bool:
    """True when a built-in step for this target is out of date."""
    return any(
        _step_expands(key, produced, directory)
        for key, produced in _matched_steps(target, directory)
    )


def _dry_graph_reason(
    parsed: _MakeFile,
    targets: Sequence[str],
    directory: Path,
    root: Path,
    command_line: Dict[str, str],
) -> Optional[str]:
    """`$(shell)` and `+` lines `-n` still runs. Ordinary recipe lines stay allowed.

    Make updates prerequisites before the target. An up-to-date recipe is
    not expanded. A missing target, a newer prerequisite, a `.PHONY` target,
    or a prerequisite that itself would be rebuilt still is. A built-in
    whose source is already newer is expanded even when the asked-for file
    looks current.
    """
    phonies = _phonies(parsed)
    seen: set = set()
    rebuilt: set = set()
    steps = 0

    def visit(target: str) -> Optional[str]:
        nonlocal steps
        if not target or "%" in target or steps >= 64:
            return None
        if target in seen:
            return None
        steps += 1
        seen.add(target)
        explicit = parsed.rules.get(target)
        recipe_rule = explicit if _has_recipe(explicit) else _pattern_rule(parsed, target)
        if recipe_rule is None:
            recipe_rule = _suffix_rule(parsed, target, directory)
        rule = explicit or recipe_rule
        prereqs = [item for item in (rule.prereqs if rule is not None else []) if "%" not in item]
        for prereq in prereqs:
            reason = visit(prereq)
            if reason:
                return reason
        child_rebuilt = any(item in rebuilt for item in prereqs)
        if recipe_rule is None:
            reason = _builtin_target_reason(
                target, directory, root, command_line, parsed.variables, runs=False,
            )
            if reason:
                return reason
            if (
                child_rebuilt
                or _builtin_expands(target, directory)
                or _would_run_recipe(target, prereqs, directory, phonies)
            ):
                rebuilt.add(target)
            return None
        if not (child_rebuilt or _would_run_recipe(target, prereqs, directory, phonies)):
            return None
        rebuilt.add(target)
        variables = {**parsed.variables, **(rule.local if rule else {}), **recipe_rule.local}
        recipe_runs = _shellflags_effect(
            _expand_make(_effective_shellflags(parsed, rule, command_line), variables)
        )[1]
        if not recipe_runs:
            # `-n` does not run the replacement script, and it does not expand
            # the recipe that is only `$0`.
            return None
        for recipe in recipe_rule.recipes:
            expanded = _expand_make(recipe, variables)
            reason = _fragment_reason(
                expanded,
                directory,
                root,
                f"目标 {target}",
                runs=_line_is_forced(recipe),
            )
            if reason:
                return reason
        return None

    for target in targets:
        reason = visit(target)
        if reason:
            return reason
    return None


def _archive_member(target: str) -> str:
    """The single member of `lib.a(foo.o)`. Empty when this is not that form.

    `lib.a(foo.o bar.o)` is not one archive rule on this make, which was proved.
    """
    if target.count("(") != 1 or not target.endswith(")"):
        return ""
    archive, _, member = target.partition("(")
    member = member[:-1]
    if not archive or not member or any(char.isspace() for char in member):
        return ""
    return member


def _checkout_programs(target: str, directory: Path) -> List[str]:
    """`CO` or `GET` for a missing target, or nothing.

    `file,v` wins over `s.file`. A target that already exists does not run
    either program. The archive lives next to the file: `sub/blob,v` and
    `sub/RCS/blob,v`, not `RCS/sub/blob,v`.
    """
    if not target or _prereq_present(directory, target):
        return []
    folder, _, name = target.rpartition("/")
    prefix = f"{folder}/" if folder else ""
    sources = (
        (prefix + name + ",v", "CO"),
        (prefix + "RCS/" + name + ",v", "CO"),
        (prefix + "RCS/" + name, "CO"),
        (prefix + "s." + name, "GET"),
        (prefix + "SCCS/s." + name, "GET"),
    )
    for source, variable in sources:
        if _prereq_present(directory, source):
            return [variable]
    return []


def _mtime_ns(directory: Path, name: str) -> Optional[int]:
    """The mtime make would compare. Unknown when this is not a regular file."""
    path = directory / name
    try:
        if not path.is_file():
            return None
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _builtin_source(target: str, target_suffix: str, source_suffix: str) -> str:
    """The prerequisite name for one built-in rule, or empty when it does not apply."""
    if target_suffix:
        if target == target_suffix or not target.endswith(target_suffix):
            return ""
        stem = target[: -len(target_suffix)]
        if not stem:
            return ""
        return stem + source_suffix
    if not target:
        return ""
    return target + source_suffix


def _expand_deferred_shells(parsed: _MakeFile) -> None:
    """Second expansion of explicit prerequisites, after every makefile is read.

    `$$(shell)` survives the first pass and runs on this one, including a
    target this command never builds. A pattern is not expanded here: make
    only second-expands a pattern it actually matches.
    """
    for _round in range(4):
        texts = list(parsed.second_texts)
        parsed.second_texts.clear()
        if not texts:
            return
        pending: List[str] = []
        for text in texts:
            _expand_read(text, parsed, pending)
        if not pending:
            return
        _parse_make_lines(pending, parsed)


@functools.lru_cache(maxsize=1)
def _gnu_make_version() -> Optional[Tuple[int, int]]:
    """`(major, minor)` from `make --version`, or None when it is not GNU make."""
    try:
        out = subprocess.run(
            ["make", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.match(r"GNU Make (\d+)\.(\d+)", (out.stdout or "").split("\n", 1)[0])
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _second_expands_every_rule() -> bool:
    """GNU make 4.3 second-expands rules the goal never builds. 4.4 does not."""
    version = _gnu_make_version()
    if version is None:
        return True
    return version < (4, 4)


def _export_all_includes_private() -> bool:
    """GNU make 4.3 exports a `private` variable, even after `export private`.

    Make 4.4 never exports a `private` name. An unknown make is treated as
    4.3, so the shell is refused where a make that still exports it would run.
    """
    version = _gnu_make_version()
    if version is None:
        return True
    return version < (4, 4)


def _second_pattern(parsed: _MakeFile, target: str) -> None:
    """One more expansion of a pattern that make matches.

    The text was expanded once while the file was read. This pass is what
    turns the remaining `$(shell ...)` into a command. Make uses the first
    pattern that has a recipe and does not expand a later one.
    """
    rule = _pattern_rule(parsed, target)
    if rule is None or not rule.second or not rule.prereq_text:
        return
    _expand_read(rule.prereq_text, parsed, [])


def _note_used_patterns(parsed: _MakeFile, targets: Sequence[str]) -> None:
    """Second expansion for a pattern the goal actually selects.

    The first `$(shell)` already ran at read time. `make -n` and an
    up-to-date file still take this second pass.
    """
    pending = [target for target in targets if target]
    seen: set = set()
    steps = 0
    while pending and steps < 64:
        steps += 1
        target = pending.pop(0)
        if not target or target in seen or "%" in target:
            continue
        seen.add(target)
        explicit = parsed.rules.get(target)
        if explicit is not None:
            pending.extend(item for item in explicit.prereqs if "%" not in item)
            if _has_recipe(explicit):
                continue
        _second_pattern(parsed, target)


def _note_considered_explicit(parsed: _MakeFile, targets: Sequence[str]) -> None:
    """Second expansion of explicit rules make 4.4 will actually update.

    The goal, its prerequisites, and the makefile being rebuilt count. A rule
    that none of those names is left alone: 4.4 does not expand it.
    """
    pending = [target for target in targets if target]
    seen: set = set()
    steps = 0
    while pending and steps < 64:
        steps += 1
        target = pending.pop(0)
        if not target or target in seen or "%" in target or "$" in target:
            continue
        seen.add(target)
        rule = parsed.rules.get(target)
        if rule is None:
            continue
        if rule.second and rule.prereq_text:
            _expand_read(rule.prereq_text, parsed, [])
            rule.second = False
        pending.extend(
            item for item in rule.prereqs if item and "%" not in item and "$" not in item
        )


def _note_makefile_patterns(parsed: _MakeFile) -> None:
    """Second expansion while make tries to rebuild the makefile.

    `make all` still matches `%.o` against `Makefile.o`, and `%.mk` against
    a makefile named `build.mk`. A pattern that matches none of these names
    is left alone.
    """
    for name in parsed.make_names:
        _second_pattern(parsed, name)
        for suffix in _MAKEFILE_REMAKE_SUFFIXES:
            _second_pattern(parsed, name + suffix)


def _scope_env(parsed: _MakeFile, rule: Optional[_Rule], extra: Optional[_Rule]) -> Dict[str, str]:
    """Variables a recipe exports. Command-line assignments win over the target."""
    env = dict(parsed.variables)
    if rule is not None:
        env.update(rule.local)
    if extra is not None:
        env.update(extra.local)
    env.update(parsed.command_line)
    return env


def _exported_names(
    parsed: _MakeFile, rule: Optional[_Rule], extra: Optional[_Rule], env: Dict[str, str]
) -> set:
    names: set = set()
    if parsed.export_all:
        names.update(parsed.variables)
        if rule is not None:
            names.update(rule.local)
        if extra is not None:
            names.update(extra.local)
    names.update(parsed.command_line)
    names.update(parsed.exported)
    for item in (rule, extra):
        if item is not None:
            names.update(item.exported)
    # Make 4.4 never exports `private`, even when the line also says `export`.
    # A command-line assignment is not private and still wins.
    if not _export_all_includes_private():
        hidden = set(parsed.private)
        for item in (rule, extra):
            if item is not None:
                hidden.update(item.private)
        hidden -= set(parsed.command_line)
        names -= hidden
    names -= parsed.unexported
    for item in (rule, extra):
        if item is not None:
            names -= item.unexported
    return {name for name in names if "$" in env.get(name, "")}


def _running_scopes(
    parsed: _MakeFile, targets: Sequence[str], directory: Path, *, execute: bool
) -> List[tuple]:
    """`(recipe rule, explicit rule)` for every recipe that actually starts.

    `execute` is false for `-n` and `-q`. A `+` line and the built-in checkout
    still start. An up-to-date file does not. `-t` does not reach this.
    """
    phonies = _phonies(parsed)
    seen: set = set()
    rebuilt: set = set()
    found: List[tuple] = []

    def visit(target: str) -> None:
        if not target or "%" in target or "$" in target or target in seen or len(seen) > 64:
            return
        seen.add(target)
        explicit = parsed.rules.get(target)
        recipe_rule = explicit if _has_recipe(explicit) else _pattern_rule(parsed, target)
        if recipe_rule is None:
            recipe_rule = _suffix_rule(parsed, target, directory)
        rule = explicit or recipe_rule
        prereqs = [
            item for item in (rule.prereqs if rule is not None else [])
            if "%" not in item and "$" not in item
        ]
        for prereq in prereqs:
            visit(prereq)
        child = any(item in rebuilt for item in prereqs)
        would = child or _would_run_recipe(target, prereqs, directory, phonies)
        if recipe_rule is None:
            checkout = bool(_checkout_programs(target, directory))
            if would and (checkout or _builtin_expands(target, directory)):
                rebuilt.add(target)
                if execute or checkout:
                    found.append((None, explicit))
            return
        if not would:
            return
        rebuilt.add(target)
        forced = any(_line_is_forced(line) for line in recipe_rule.recipes)
        if execute or forced:
            extra = explicit if explicit is not None and explicit is not recipe_rule else None
            found.append((recipe_rule, extra))

    for target in targets:
        visit(target)
    return found


def _exported_shell_reason(
    parsed: _MakeFile, targets: Sequence[str], directory: Path, *, execute: bool
) -> Optional[str]:
    """`$(shell)` in a variable make puts in the environment of a recipe it starts."""
    from tiancode.tools.execution import is_dangerous_command

    for rule, extra in _running_scopes(parsed, targets, directory, execute=execute):
        env = _scope_env(parsed, rule, extra)
        before = len(parsed.immediate_shells)
        for name in _exported_names(parsed, rule, extra, env):
            _expand_make(env.get(name, ""), env, read=True, parsed=parsed, pending=None)
        for _used, body in parsed.immediate_shells[before:]:
            if is_dangerous_command(body):
                return "Makefile 导出的变量会执行高危 $(shell)，已拒绝执行"
    return None


def _check_make_targets(
    parsed: _MakeFile,
    targets: Sequence[str],
    *,
    run_recipes: bool,
    directory: Path,
    root: Path,
    command_line: Dict[str, str],
    touch: bool = False,
) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command

    _note_makefile_patterns(parsed)
    _note_used_patterns(parsed, targets)
    if not _second_expands_every_rule():
        _note_considered_explicit(parsed, [*parsed.make_names, *targets])
    for used, body in parsed.immediate_shells:
        if is_dangerous_command(body):
            return "Makefile 在读取时会执行高危 $(shell)，已拒绝执行"
        shell = command_line["SHELL"] if "SHELL" in command_line else used
        reason = _make_program_reason(shell, directory, root, "SHELL")
        if reason:
            return reason
    if not touch:
        # A recipe that really starts expands exported variables. `-n` still
        # starts a `+` line. `-t` touches the file and does not.
        reason = _exported_shell_reason(
            parsed, targets, directory, execute=run_recipes,
        )
        if reason:
            return reason
    if not run_recipes:
        if touch:
            return None
        return _dry_graph_reason(parsed, targets, directory, root, command_line)
    pending = [target for target in targets if target]
    seen: set = set()
    steps = 0
    while pending and steps < 64:
        steps += 1
        target = pending.pop(0)
        if target in seen:
            continue
        seen.add(target)
        explicit = parsed.rules.get(target)
        recipe_rule = explicit if _has_recipe(explicit) else _pattern_rule(parsed, target)
        if recipe_rule is None:
            recipe_rule = _suffix_rule(parsed, target, directory)
        rule = explicit or recipe_rule
        if rule is None:
            reason = _builtin_target_reason(
                target, directory, root, command_line, parsed.variables, runs=True,
            )
            if reason:
                return reason
            continue
        if recipe_rule is not None:
            variables = {**parsed.variables, **rule.local, **recipe_rule.local}
            runs_shell = False
            flags = _expand_make(
                _effective_shellflags(parsed, rule, command_line), variables,
            )
            script, recipe_runs = _shellflags_effect(flags)
            reason = _fragment_reason(
                flags, directory, root, ".SHELLFLAGS", runs=False,
            )
            if reason:
                return reason
            if script:
                reason = _fragment_reason(
                    script, directory, root, ".SHELLFLAGS", runs=True,
                )
                if reason:
                    return reason
            for recipe in recipe_rule.recipes:
                if not recipe_runs:
                    # The recipe is `$0`, not the command. Make does not expand
                    # `$(shell)` in that text. The shell still starts.
                    if script or recipe.strip():
                        runs_shell = True
                    continue
                expanded = _expand_make(recipe, variables)
                if _dangerous_recipe(expanded):
                    return f"Makefile 目标 {target} 的配方含高危命令，已拒绝执行"
                reason = _fragment_reason(
                    expanded, directory, root, f"目标 {target}", runs=True,
                )
                if reason:
                    return reason
                if _recipe_text(expanded):
                    runs_shell = True
                for match in _MAKE_RECURSE.finditer(expanded):
                    pending.append(match.group(1))
            if runs_shell:
                shell = _command_value(command_line, variables, "SHELL") or ""
                reason = _make_program_reason(shell, directory, root, "SHELL")
                if reason:
                    return reason
        pending.extend(item for item in rule.prereqs if "%" not in item)
    return None


@dataclass
class _MakeInvoke:
    directory: Path
    files: List[str]
    targets: List[str]
    dry_run: bool
    evals: List[str]
    overrides: Dict[str, str]
    command_line: Dict[str, str]
    touch: bool = False


_STDIN_MAKEFILE = re.compile(r"^(?:-|/dev/stdin|/dev/fd/\d+|/proc/self/fd/\d+)$")


def _makefile_from_stdin(path: str) -> bool:
    """True when make will read the makefile from this process, not from a workspace file.

    `make -f -` was already refused. `make -f /dev/stdin` and `make -f /dev/fd/0`
    run the same way, which was proved with a recipe that created a marker.
    """
    return _STDIN_MAKEFILE.fullmatch(path) is not None


def _parse_make_argv(words: Sequence[str], cwd: Path, root: Path) -> tuple:
    directory = cwd
    files: List[str] = []
    targets: List[str] = []
    dry_run = False
    touch = False
    evals: List[str] = []
    overrides: Dict[str, str] = {}
    command_line: Dict[str, str] = {}
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            targets.extend(words[index + 1 :])
            break
        assigned = _command_assignment(word)
        if assigned is not None:
            name, op, value = assigned
            # The last command-line assignment wins over the makefile. `:=`
            # and `=` were both proved for SHELL.
            command_line[name] = value
            # `:=` and `!=` run while make reads the command line, before any
            # target. A recursive `=` is exported when a recipe starts, which
            # expands `$(shell)` even if the recipe never mentions the name.
            if op in {":=", "::=", "!="}:
                evals.append(f"{name}{op}{value}")
            else:
                overrides[name] = value
            index += 1
            continue
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            arg = value if eq else ""
            takes = name in {
                "--directory", "--file", "--makefile", "--include-dir", "--eval",
                "--old-file", "--assume-old", "--what-if", "--new-file", "--assume-new",
            }
            if takes and not eq:
                index += 1
                arg = words[index] if index < len(words) else ""
            if name in {"--directory"}:
                dest = _inside(root, arg, directory)
                if dest is None:
                    return None, "make 的 -C 或 -f 越出工作区，已拒绝执行"
                directory = dest
            elif name in {"--file", "--makefile"}:
                if _makefile_from_stdin(arg):
                    return None, "Makefile 来自标准输入，已拒绝执行"
                files.append(arg)
            elif name == "--eval":
                evals.append(_unquote_make_word(arg))
            elif name == "--touch":
                dry_run = True
                touch = True
            elif name in {"--just-print", "--dry-run", "--recon", "--question"}:
                dry_run = True
            index += 1
            continue
        if word.startswith("-") and word != "-":
            cluster = word[1:]
            cursor = 0
            while cursor < len(cluster):
                flag = cluster[cursor]
                rest = cluster[cursor + 1 :]
                if flag in "CfoWEIj":
                    arg = rest
                    if not arg and flag != "j":
                        index += 1
                        arg = words[index] if index < len(words) else ""
                    arg = _unquote_make_word(arg)
                    if flag == "C":
                        dest = _inside(root, arg, directory)
                        if dest is None:
                            return None, "make 的 -C 或 -f 越出工作区，已拒绝执行"
                        directory = dest
                    elif flag == "f":
                        if _makefile_from_stdin(arg):
                            return None, "Makefile 来自标准输入，已拒绝执行"
                        files.append(arg)
                    elif flag == "E":
                        evals.append(arg)
                    elif flag == "j" and arg and not arg.isdigit() and not rest:
                        pass
                    break
                if flag == "t":
                    dry_run = True
                    touch = True
                elif flag in "nq":
                    dry_run = True
                cursor += 1
            index += 1
            continue
        targets.append(word)
        index += 1
    return _MakeInvoke(
        directory, files, targets, dry_run, evals, overrides, command_line, touch
    ), None


def _command_assignment(word: str) -> Optional[tuple]:
    """`(name, operator, value)` for `X=`, `X:=`, `X::=`, `X!=`, `X+=`, or `X?=`."""
    if word.startswith("-"):
        return None
    for op in ("::=", ":=", "!=", "?=", "+=", "="):
        slot = word.find(op)
        if slot <= 0:
            continue
        name = word[:slot]
        if _MAKE_NAME.fullmatch(name):
            return name, op, word[slot + len(op) :]
    return None


def _unquote_make_word(word: str) -> str:
    if len(word) >= 2 and word[0] == word[-1] and word[0] in "'\"":
        return word[1:-1]
    return word


def _split_make_flag_words(text: str) -> List[str]:
    """Split MAKEFLAGS without cutting a `$(...)` that contains spaces."""
    words: List[str] = []
    buf: List[str] = []
    depth = 0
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
        if char == "$" and not quote:
            buf.append(char)
            continue
        if char in "({" and buf and buf[-1] == "$":
            depth += 1
            buf.append(char)
            continue
        if char in ")}" and depth:
            depth -= 1
            buf.append(char)
            continue
        if char.isspace() and depth == 0:
            if buf:
                words.append(_unquote_make_word("".join(buf)))
                buf = []
            continue
        buf.append(char)
    if buf:
        words.append(_unquote_make_word("".join(buf)))
    return words


def _assignment_word(word: str) -> bool:
    return _command_assignment(word) is not None


def _make_env_assignment(word: str, literal) -> Optional[tuple]:
    """`(name, value)` for a prefix assignment make will inherit.

    A value with `$(...)` is not a shell assignment the rest of the command
    expands, but make still reads `MAKEFLAGS` and `MAKEFILES` from it.
    """
    parsed = literal(word)
    if parsed is not None:
        return parsed
    name, sep, raw = word.partition("=")
    if not sep or name not in {"MAKEFLAGS", "GNUMAKEFLAGS", "MAKEFILES"}:
        return None
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        raw = raw[1:-1]
    return name, raw


def _env_workdir(words: Sequence[str], cwd: Path, root: Path) -> tuple:
    """Directory `env -C` / `--chdir` uses for the command that follows.

    `(cwd, None)` when env does not change directory. An outside directory
    is refused, the same way `make -C /tmp` is. `-u` and `-S` take a value,
    so `env -u FOO -C build make` still sees `build`.
    """
    from tiancode.tools.execution import _is_assignment_word

    index = 0
    while index < len(words) and _is_assignment_word(words[index]):
        index += 1
    if index >= len(words) or _basename(words[index]) != "env":
        return cwd, None
    index += 1
    found: Optional[str] = None
    while index < len(words):
        word = words[index]
        if word == "--":
            break
        name, eq, value = word.partition("=")
        glued_dir = word.startswith("-C") and not word.startswith("--") and word != "-C"
        if name in {"-C", "--chdir"} or glued_dir:
            if glued_dir:
                found = word[2:]
            elif eq:
                found = value
            elif index + 1 < len(words):
                index += 1
                found = words[index]
            else:
                found = ""
            index += 1
            continue
        glued_split = word.startswith("-S") and not word.startswith("--") and word != "-S"
        if name in {"-u", "--unset", "-S", "--split-string"} or glued_split:
            if not eq and not glued_split and index + 1 < len(words):
                index += 1
            index += 1
            continue
        if not word.startswith("-"):
            break
        index += 1
    if found is None:
        return cwd, None
    dest = _inside(root, _unquote_make_word(found), cwd)
    if dest is None:
        return cwd, "env -C 越出工作区，已拒绝执行"
    return dest, None


def _absorb_make_flags(text: str, invoke: _MakeInvoke, cwd: Path, root: Path) -> Optional[str]:
    """Merge options from MAKEFLAGS. A nested MAKEFLAGS value is not read again."""
    words = _split_make_flag_words(text)
    if not words:
        return None
    extra, reason = _parse_make_argv(["make", *words], cwd, root)
    if reason:
        return reason
    if extra is None:
        return None
    invoke.evals.extend(extra.evals)
    for name, value in extra.command_line.items():
        invoke.command_line.setdefault(name, value)
    for name, value in extra.overrides.items():
        if name in {"MAKEFLAGS", "GNUMAKEFLAGS", "MAKEFILES"}:
            continue
        invoke.overrides.setdefault(name, value)
    for raw in extra.files:
        if raw not in invoke.files:
            invoke.files.append(raw)
    if extra.dry_run:
        invoke.dry_run = True
    if extra.targets:
        invoke.targets.extend(target for target in extra.targets if target not in invoke.targets)
    return None


def _make_block(
    words: Sequence[str],
    cwd: Path,
    root: Path,
    inherited: str = "",
    makeflags: str = "",
    gnumakeflags: str = "",
) -> Optional[str]:
    invoke, reason = _parse_make_argv(words, cwd, root)
    if reason:
        return reason
    if invoke is None:
        return None
    # GNU make reads GNUMAKEFLAGS and then MAKEFLAGS before the makefile.
    # `--eval=$(shell ...)` in either one runs even when no target exists.
    for text in (gnumakeflags, makeflags):
        reason = _absorb_make_flags(text, invoke, cwd, root)
        if reason:
            return reason
    # A command-line `make MAKEFILES=b.mk` replaces the environment value,
    # including when the command-line value is empty.
    extra = invoke.overrides["MAKEFILES"] if "MAKEFILES" in invoke.overrides else inherited
    chosen: List[Path] = []
    if invoke.files:
        for raw in invoke.files:
            dest = _inside(root, raw, invoke.directory)
            if dest is None:
                return "make 的 -C 或 -f 越出工作区，已拒绝执行"
            chosen.append(dest)
    else:
        for name in _MAKE_NAMES:
            candidate = invoke.directory / name
            if candidate.exists() or candidate.is_symlink():
                chosen.append(candidate)
                break
    parsed = _MakeFile()
    parsed.variables.update(invoke.overrides)
    parsed.command_line = dict(invoke.command_line)
    if ".RECIPEPREFIX" in parsed.command_line:
        parsed.recipe_prefix = _recipe_prefix_char(parsed.command_line[".RECIPEPREFIX"])
        parsed.prefix_from_cli = True
    if invoke.evals:
        _parse_make_lines(invoke.evals, parsed, from_file=False)
    # Not the same set as the main makefile: `MAKEFILES=Makefile` is read
    # again below, and that second read is what sets the default goal.
    extra_seen: set = set()
    for raw in extra.split():
        if not raw:
            continue
        path, error = _stated_path(root, raw, invoke.directory)
        if error:
            return error
        if path is None or (not path.exists() and not path.is_symlink()):
            continue
        reason = _load_make(path, root, extra_seen, parsed, keep_goal=True)
        if reason:
            return reason
    # A recipe in the main makefile replaces one from MAKEFILES. Make runs
    # the later recipe and warns about the earlier one.
    prior = {name: len(rule.recipes) for name, rule in parsed.rules.items()}
    seen: set = set()
    for path in chosen:
        reason = _load_make(path, root, seen, parsed)
        if reason:
            return reason
    for name, rule in parsed.rules.items():
        old = prior.get(name, 0)
        if old and len(rule.recipes) > old:
            rule.recipes = rule.recipes[old:]
    _expand_deferred_shells(parsed)
    if not chosen and not parsed.immediate_shells and not any(rule.recipes for rule in parsed.rules.values()):
        if not invoke.targets:
            return None
    targets = invoke.targets or ([parsed.default_goal] if parsed.default_goal else [])
    return _check_make_targets(
        parsed,
        targets,
        run_recipes=not invoke.dry_run,
        directory=invoke.directory,
        root=root,
        command_line=invoke.command_line,
        touch=invoke.touch,
    )


@dataclass
class _JustRecipe:
    deps: List[str]
    lines: List[str]


def _parse_just(text: str) -> tuple:
    recipes: Dict[str, _JustRecipe] = {}
    variables: Dict[str, str] = {}
    imports: List[str] = []
    default = ""
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        raw = lines[index]
        stripped = raw.split("#", 1)[0].rstrip() if not raw.startswith((" ", "\t")) else raw.rstrip()
        if not stripped.strip() or stripped.strip().startswith("#") or stripped.strip().startswith("["):
            index += 1
            continue
        header = stripped.strip()
        if header.startswith("import ") or header.startswith("mod "):
            match = re.search(r"""['"]([^'"]+)['"]""", header)
            if match:
                imports.append(match.group(1))
            index += 1
            continue
        if ":=" in header and not header.split(":=")[0].strip().endswith(":"):
            name, _, value = header.partition(":=")
            variables[name.strip().split()[-1]] = value.strip().strip("'\"")
            index += 1
            continue
        if ":" not in header:
            index += 1
            continue
        left, _, right = header.partition(":")
        name = left.split()[0]
        deps = re.findall(r"[A-Za-z_][A-Za-z0-9_-]*", right)
        body: List[str] = []
        index += 1
        while index < len(lines) and (lines[index].startswith((" ", "\t")) or not lines[index].strip()):
            if lines[index].strip():
                body.append(lines[index].strip())
            index += 1
        recipes[name] = _JustRecipe(deps, body)
        if not default:
            default = name
    return recipes, variables, imports, default


def _expand_just(text: str, variables: Dict[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        return variables.get(match.group(1), match.group(0))

    return re.sub(r"\{\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s*\}\}", repl, text)


def _merge_just(
    path: Path,
    root: Path,
    seen: set,
    recipes: Dict[str, _JustRecipe],
    variables: Dict[str, str],
) -> tuple:
    """Load one justfile and its in-workspace imports. Returns (default, error)."""
    if len(seen) > 8:
        return "", "justfile 引用过多，无法在执行前检查配方，已拒绝执行"
    key = str(path.resolve()) if path.exists() else str(path)
    if key in seen:
        return "", None
    seen.add(key)
    from tiancode.core.path_safety import is_shared_hardlink

    if path.is_symlink() or is_shared_hardlink(path):
        return "", "justfile 是符号链接或硬链接，已拒绝执行"
    text = _owned_text(path)
    if text is None:
        return "", "justfile 无法作为普通文件读取，已拒绝执行"
    if len(text) > _MAX_TEXT:
        return "", "justfile 过大，无法在执行前检查配方，已拒绝执行"
    found, assigns, imports, default = _parse_just(text)
    for name, value in assigns.items():
        variables.setdefault(name, value)
    for name, item in found.items():
        recipes.setdefault(name, item)
    for raw in imports:
        dest = _inside(root, raw, path.parent)
        if dest is None:
            return "", "justfile 引入了工作区外的文件，已拒绝执行"
        if not dest.exists() and not dest.is_symlink():
            continue
        _imported_default, reason = _merge_just(dest, root, seen, recipes, variables)
        if reason:
            return "", reason
        if not default:
            default = _imported_default
    return default, None


def _just_block(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command

    directory = cwd
    chosen = ""
    recipe = ""
    query = False
    sets: Dict[str, str] = {}
    index = 1
    while index < len(words):
        word = words[index]
        if word in {"--list", "-l", "--summary", "--show", "--dump", "--edit", "--variables",
                    "--groups", "--completions", "--help", "-h", "--fmt", "--changelog", "--choose"}:
            query = True
        if word in {"-f", "--justfile"}:
            index += 1
            chosen = words[index] if index < len(words) else ""
        elif word.startswith("--justfile="):
            chosen = word.split("=", 1)[1]
        elif word in {"-d", "--working-directory"}:
            index += 1
            arg = words[index] if index < len(words) else ""
            dest = _inside(root, arg, directory)
            if dest is None:
                return "just 的工作目录越出工作区，已拒绝执行"
            directory = dest
        elif word.startswith("--working-directory="):
            dest = _inside(root, word.split("=", 1)[1], directory)
            if dest is None:
                return "just 的工作目录越出工作区，已拒绝执行"
            directory = dest
        elif word == "--set" and index + 2 < len(words):
            sets[words[index + 1]] = words[index + 2]
            index += 2
        elif word == "--":
            if not recipe and index + 1 < len(words):
                recipe = words[index + 1]
            break
        elif not word.startswith("-") and not recipe:
            recipe = word
        index += 1
    if query:
        return None
    path = directory / chosen if chosen else None
    if path is None:
        for name in _JUST_NAMES:
            candidate = directory / name
            if candidate.exists() or candidate.is_symlink():
                path = candidate
                break
    else:
        dest = _inside(root, chosen, directory)
        if dest is None:
            return "justfile 越出工作区，已拒绝执行"
        path = dest
    if path is None:
        return None
    recipes: Dict[str, _JustRecipe] = {}
    variables = dict(sets)
    default, reason = _merge_just(path, root, set(), recipes, variables)
    if reason:
        return reason
    names = [recipe] if recipe else ([default] if default else [])
    if recipe and recipe not in recipes:
        names = list(recipes)
    seen: set = set()
    pending = list(names)
    while pending:
        name = pending.pop(0)
        if name in seen:
            continue
        seen.add(name)
        item = recipes.get(name)
        if item is None:
            continue
        for line in item.lines:
            expanded = _expand_just(line, variables)
            if expanded.startswith("#!"):
                continue
            if is_dangerous_command(expanded):
                return f"just 配方 {name} 含高危命令，已拒绝执行"
        pending.extend(item.deps)
    return None


def _split_tox_commands(value: str) -> List[str]:
    commands = []
    for line in value.splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text.startswith("- "):
            text = text[2:].strip()
        elif text[:1] == "-" and not text.startswith("--"):
            text = text[1:].strip()
        if text:
            commands.append(text)
    return commands


def _tox_commands(parser: configparser.ConfigParser, env: str) -> List[str]:
    section = "testenv" if env in {"testenv", ""} else f"testenv:{env}"
    commands: List[str] = []
    for key in ("commands_pre", "commands", "commands_post"):
        source = section if parser.has_section(section) and parser.has_option(section, key) else "testenv"
        if parser.has_section(source) and parser.has_option(source, key):
            commands.extend(_split_tox_commands(parser.get(source, key)))
    return commands


def _read_tox_parser(path: Path) -> tuple:
    if path.suffix == ".toml" or path.name == "pyproject.toml":
        return _tox_from_toml(path)
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read_string(_owned_text(path) or "")
    except configparser.Error:
        return None, "tox 配置无法解析，已拒绝执行"
    return parser, None


def _tox_from_toml(path: Path) -> tuple:
    import tomllib

    raw = _owned_text(path)
    if raw is None:
        return None, "tox 配置无法作为普通文件读取，已拒绝执行"
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError:
        return None, "tox 配置无法解析，已拒绝执行"
    tool = data.get("tool", {}).get("tox", {}) if isinstance(data, dict) else {}
    if not isinstance(tool, dict):
        return None, None
    legacy = tool.get("legacy_tox_ini")
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    if isinstance(legacy, str) and legacy.strip():
        try:
            parser.read_string(legacy)
        except configparser.Error:
            return None, "tox 配置无法解析，已拒绝执行"
        return parser, None
    parser.add_section("tox")
    env_list = tool.get("env_list") or tool.get("envlist") or []
    if isinstance(env_list, list):
        parser.set("tox", "envlist", " ".join(str(item) for item in env_list))
    envs = tool.get("env") if isinstance(tool.get("env"), dict) else {}
    base = tool.get("env_run_base") if isinstance(tool.get("env_run_base"), dict) else {}
    if base:
        parser.add_section("testenv")
        for key in ("commands", "commands_pre", "commands_post"):
            if key in base:
                parser.set("testenv", key, "\n".join(_toml_commands(base[key])))
    if isinstance(envs, dict):
        for name, table in envs.items():
            if not isinstance(table, dict):
                continue
            section = f"testenv:{name}"
            parser.add_section(section)
            for key in ("commands", "commands_pre", "commands_post"):
                if key in table:
                    parser.set(section, key, "\n".join(_toml_commands(table[key])))
    return parser, None


def _toml_commands(value: object) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, str):
                lines.append(item)
            elif isinstance(item, list):
                lines.append(" ".join(str(part) for part in item))
        return lines
    return []


def _tox_block(words: Sequence[str], cwd: Path, root: Path) -> Optional[str]:
    from tiancode.tools.execution import is_dangerous_command

    if any(word in {"-h", "--help", "--version", "--showconfig", "--help-ini"} for word in words):
        return None
    positionals = [word for word in words[1:] if not word.startswith("-")]
    if positionals and positionals[0] in {
        "exec", "list", "config", "depends", "quickstart", "devenv", "legacy", "schema",
    }:
        return None
    if "--notest" in words:
        return None
    config_raw = ""
    envs: List[str] = []
    index = 1
    while index < len(words):
        word = words[index]
        if word in {"-c", "--conf"}:
            index += 1
            config_raw = words[index] if index < len(words) else ""
        elif word.startswith("--conf="):
            config_raw = word.split("=", 1)[1]
        elif word in {"-e", "--env"}:
            index += 1
            if index < len(words):
                envs.extend(part for part in words[index].split(",") if part)
        elif word.startswith("--env=") or word.startswith("-e"):
            raw = word.split("=", 1)[1] if "=" in word else word[2:]
            envs.extend(part for part in raw.split(",") if part)
        index += 1
    if config_raw:
        path = _inside(root, config_raw, cwd)
        if path is None:
            return "tox 配置越出工作区，已拒绝执行"
    else:
        path = None
        for name in ("tox.ini", "setup.cfg", "pyproject.toml"):
            candidate = cwd / name
            if not candidate.exists() and not candidate.is_symlink():
                continue
            if name == "setup.cfg":
                text = _owned_text(candidate) if not candidate.is_symlink() else None
                if text is None or "[tox" not in text:
                    continue
            if name == "pyproject.toml":
                text = _owned_text(candidate) if not candidate.is_symlink() else None
                if text is None or "[tool.tox" not in text and "legacy_tox_ini" not in text:
                    continue
            path = candidate
            break
    if path is None:
        return None
    if path.is_symlink():
        return "tox 配置是符号链接或硬链接，已拒绝执行"
    from tiancode.core.path_safety import is_shared_hardlink

    if is_shared_hardlink(path):
        return "tox 配置是符号链接或硬链接，已拒绝执行"
    text = _owned_text(path)
    if text is None:
        return "tox 配置无法作为普通文件读取，已拒绝执行"
    if len(text) > _MAX_TEXT:
        return "tox 配置过大，无法在执行前检查命令，已拒绝执行"
    parser, reason = _read_tox_parser(path)
    if reason:
        return reason
    if parser is None or not any(
        parser.has_option(section, key)
        for section in parser.sections()
        for key in ("commands", "commands_pre", "commands_post")
        if parser.has_section(section)
    ):
        return None
    if not envs:
        listed = ""
        for section in ("tox", "tox:tox"):
            if parser.has_section(section) and parser.has_option(section, "envlist"):
                listed = parser.get(section, "envlist")
                break
        envs = [part for part in re.split(r"[\s,]+", listed) if part and part != "testenv"]
        if not envs:
            envs = ["testenv"]
            envs.extend(
                section.split(":", 1)[1]
                for section in parser.sections()
                if section.startswith("testenv:")
            )
    for env in envs:
        for command in _tox_commands(parser, env):
            if is_dangerous_command(command):
                return f"tox 环境 {env} 的命令含高危命令，已拒绝执行"
    return None


def recipe_block_reason(command: str, work_dir: Path) -> Optional[str]:
    """Why make, just, or tox must not start, or None when the recipes are safe.

    `echo make test` does not match: the program word has to be make, just, or
    tox. `make -n` still refuses a `$(shell ...)` that runs while the file is
    read, and does not refuse a recipe that dry-run would skip. A leading
    `MAKEFILES=evil.mk`, `export MAKEFILES=evil.mk`, or `env MAKEFILES=evil.mk`
    is the file make reads before the makefile. The parent environment is
    used when this command does not set that name. `MAKEFLAGS` and
    `GNUMAKEFLAGS` are read the same way. The command is split without
    stripping `$(...)`, so `make -E '$(shell ...)'` still has its shell text.
    """
    from tiancode.tools.execution import (
        _INVISIBLE_CHARS,
        _directory_inside,
        _expand_dollars,
        _literal_assignment,
        _peel_prefixes,
        _pipe_parts,
        _quote_aware_segments,
        _split_words,
        _unquote_shell_word,
        get_sanitized_env,
    )

    text = _INVISIBLE_CHARS.sub("", str(command)).replace("\x00", "")
    if not text.strip():
        return None
    root = work_dir.resolve()
    cwd = root
    parent = get_sanitized_env()
    values: Dict[str, str] = {}
    exported: set = set()
    for segment in _quote_aware_segments(text):
        # `printf 'recipe' | make -f /dev/stdin` is one segment. make is the
        # program after the pipe, and it still reads the recipe.
        for part in _pipe_parts(segment):
            if not part.strip():
                continue
            words = [_unquote_shell_word(word) for word in _split_words(part)]
            peeled = _peel_prefixes(words)
            if peeled is None:
                continue
            assignments, command_words = peeled
            local = {key: values[key] for key in exported}
            assigned: set = set()
            for word in assignments:
                parsed = _make_env_assignment(word, _literal_assignment)
                if parsed is None:
                    continue
                name, value = parsed
                local[name] = value
                assigned.add(name)
            command_words = [_expand_dollars(word, {**values, **local}) for word in command_words]
            if not command_words:
                values.update(local)
                exported.update(assigned)
                continue
            program = _basename(command_words[0])
            if program == "export":
                for word in command_words[1:]:
                    parsed = _make_env_assignment(word, _literal_assignment)
                    if parsed is None:
                        continue
                    name, value = parsed
                    values[name] = value
                    exported.add(name)
                continue
            if program == "cd":
                target = command_words[1] if len(command_words) > 1 else ""
                nxt = _directory_inside(cwd, target, root)
                cwd = nxt or cwd
                if nxt is None:
                    return "配方命令在越出工作区的目录中运行，已拒绝执行"
                continue

            def _taken(name: str) -> str:
                if name in assigned or name in exported:
                    return local.get(name, "")
                return parent.get(name, "")

            inherited = _taken("MAKEFILES")
            run_cwd = cwd
            if program in _MAKE_BINS or program in {"just", "tox"}:
                run_cwd, chdir_error = _env_workdir(words, cwd, root)
                if chdir_error:
                    return chdir_error
            if program in _MAKE_BINS:
                reason = _make_block(
                    command_words,
                    run_cwd,
                    root,
                    inherited,
                    _taken("MAKEFLAGS"),
                    _taken("GNUMAKEFLAGS"),
                )
            elif program == "just":
                reason = _just_block(command_words, run_cwd, root)
            elif program == "tox":
                reason = _tox_block(command_words, run_cwd, root)
            else:
                reason = None
            if reason:
                return reason
    return None
