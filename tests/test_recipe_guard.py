"""make, just, and tox recipes are checked before the tool runs.

The marker is a local file. These tests do not use the network or a credential.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tiancode.core.recipe_guard import (
    _export_all_includes_private,
    _second_expands_every_rule,
    recipe_block_reason,
)
from tiancode.tools.execution import execute_shell_command


def _run_make(work: Path, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=work,
        shell=True,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )


def _dangerous(marker: Path) -> str:
    return f"touch {marker} && chmod 777 {marker}"


def test_make_recipe_does_not_start_when_it_is_dangerous(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        f"test:\n\t{_dangerous(marker)}\n",
        encoding="utf-8",
    )

    result = execute_shell_command("make test", work_dir=tmp_path, timeout=5)

    assert result.exit_code == 126
    assert "配方" in result.stderr
    assert not marker.exists()


def test_make_expands_a_variable_and_a_prerequisite(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        "CMD = " + _dangerous(marker) + "\n"
        "test: wipe\n\t@echo ok\n"
        "wipe:\n\t$(CMD)\n",
        encoding="utf-8",
    )

    reason = recipe_block_reason("make test", tmp_path)

    assert reason is not None
    assert "wipe" in reason
    assert not marker.exists()


def test_make_shell_function_runs_even_for_another_target(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        "X := $(shell " + _dangerous(marker) + ")\n"
        "help:\n\t@echo ok\n",
        encoding="utf-8",
    )

    reason = recipe_block_reason("make help", tmp_path)

    assert reason is not None
    assert "$(shell)" in reason
    assert recipe_block_reason("make -n help", tmp_path) is not None


def test_make_dry_run_skips_a_recipe_it_would_not_execute(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        f"test:\n\t{_dangerous(marker)}\n",
        encoding="utf-8",
    )

    assert recipe_block_reason("make -n test", tmp_path) is None
    assert not marker.exists()


def test_gmake_and_bmake_share_the_make_recipe_check(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        f"test:\n\t{_dangerous(marker)}\n",
        encoding="utf-8",
    )

    for program in ("gmake", "bmake"):
        reason = recipe_block_reason(f"{program} test", tmp_path)
        assert reason is not None and "配方" in reason

    safe = tmp_path / "safe"
    safe.mkdir()
    (safe / "Makefile").write_text("test:\n\t@echo ok\n", encoding="utf-8")
    assert recipe_block_reason("gmake test", safe) is None
    assert recipe_block_reason("bmake test", safe) is None


def test_safe_make_recipe_stays_allowed(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("test:\n\t@echo ok\n", encoding="utf-8")

    assert recipe_block_reason("make test", tmp_path) is None
    assert recipe_block_reason("echo make test", tmp_path) is None
    result = execute_shell_command("make test", work_dir=tmp_path, timeout=5)
    assert result.exit_code == 0
    assert "ok" in result.stdout


def test_make_refuses_a_linked_makefile_and_an_outside_include(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    outside = tmp_path / "outside.mk"
    outside.write_text(f"test:\n\t{_dangerous(marker)}\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "Makefile").symlink_to(outside)

    linked = recipe_block_reason("make test", work)
    assert linked is not None and "链接" in linked

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "Makefile").write_text("include ../outside.mk\ntest:\n\t@echo ok\n", encoding="utf-8")
    escaped = recipe_block_reason("make test", plain)
    assert escaped is not None and "工作区外" in escaped
    assert recipe_block_reason("make -C /tmp test", plain) is not None
    assert not marker.exists()


def test_make_refuses_a_hardlinked_makefile(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    real = tmp_path / "real.mk"
    real.write_text(f"test:\n\t{_dangerous(marker)}\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    os.link(real, work / "Makefile")

    reason = recipe_block_reason("make test", work)

    assert reason is not None and "链接" in reason
    assert not marker.exists()


def test_just_recipe_and_import_are_checked(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "justfile").write_text(
        "cmd := \"" + _dangerous(marker) + "\"\n"
        "test:\n"
        "    {{cmd}}\n",
        encoding="utf-8",
    )

    reason = recipe_block_reason("just test", tmp_path)

    assert reason is not None and "just" in reason
    assert recipe_block_reason("just --list", tmp_path) is None
    safe = tmp_path / "safe"
    safe.mkdir()
    (safe / "justfile").write_text("test:\n    echo ok\n", encoding="utf-8")
    assert recipe_block_reason("just test", safe) is None

    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "lib.just").write_text("wipe:\n    " + _dangerous(marker) + "\n", encoding="utf-8")
    (nested / "justfile").write_text("import 'lib.just'\n", encoding="utf-8")
    imported_recipe = recipe_block_reason("just wipe", nested)
    assert imported_recipe is not None and "wipe" in imported_recipe

    outside = tmp_path / "out.just"
    outside.write_text("wipe:\n    " + _dangerous(marker) + "\n", encoding="utf-8")
    imported = tmp_path / "with-import"
    imported.mkdir()
    (imported / "justfile").write_text("import '../out.just'\n", encoding="utf-8")
    escaped = recipe_block_reason("just", imported)
    assert escaped is not None and "工作区外" in escaped
    assert not marker.exists()


def test_tox_commands_are_checked_for_the_selected_env(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "tox.ini").write_text(
        "[tox]\nenvlist = safe,evil\n"
        "[testenv:safe]\ncommands = pytest -q\n"
        "[testenv:evil]\ncommands =\n    " + _dangerous(marker) + "\n",
        encoding="utf-8",
    )

    evil = recipe_block_reason("tox -e evil", tmp_path)
    assert evil is not None and "evil" in evil
    assert recipe_block_reason("tox -e safe", tmp_path) is None
    assert recipe_block_reason("tox exec -- echo ok", tmp_path) is None
    assert recipe_block_reason("tox --help", tmp_path) is None
    assert not marker.exists()


def test_tox_refuses_a_linked_config(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    outside = tmp_path / "tox.ini"
    outside.write_text("[testenv]\ncommands = " + _dangerous(marker) + "\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "tox.ini").symlink_to(outside)

    reason = recipe_block_reason("tox", work)

    assert reason is not None and "链接" in reason
    assert not marker.exists()


def test_make_suffix_rule_runs_when_the_prerequisite_exists(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    recipe = _dangerous(marker)
    (tmp_path / "Makefile").write_text(f".sh:\n\t{recipe}\n", encoding="utf-8")
    (tmp_path / "foo.sh").write_text("echo hi\n", encoding="utf-8")

    reason = recipe_block_reason("make foo", tmp_path)

    assert reason is not None and "foo" in reason
    cleared = tmp_path / "cleared"
    cleared.mkdir()
    (cleared / "Makefile").write_text(f".SUFFIXES:\n.sh:\n\t{recipe}\n", encoding="utf-8")
    (cleared / "foo.sh").write_text("echo hi\n", encoding="utf-8")
    assert recipe_block_reason("make foo", cleared) is None

    added = tmp_path / "added"
    added.mkdir()
    (added / "Makefile").write_text(f".foo:\n\t{recipe}\n.SUFFIXES: .foo\n", encoding="utf-8")
    (added / "x.foo").write_text("echo hi\n", encoding="utf-8")
    assert recipe_block_reason("make x", added) is not None

    explicit = tmp_path / "explicit"
    explicit.mkdir()
    (explicit / "Makefile").write_text(f"foo:\n\t@echo ok\n.sh:\n\t{recipe}\n", encoding="utf-8")
    (explicit / "foo.sh").write_text("echo hi\n", encoding="utf-8")
    assert recipe_block_reason("make foo", explicit) is None
    assert not marker.exists()


def test_make_double_suffix_uses_the_suffix_list_order(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        ".c.o:\n\t" + _dangerous(marker) + "\n.s.o:\n\t@echo other\n",
        encoding="utf-8",
    )
    (tmp_path / "foo.c").write_text("int x;\n", encoding="utf-8")
    (tmp_path / "foo.s").write_text("nop\n", encoding="utf-8")

    reason = recipe_block_reason("make foo.o", tmp_path)

    assert reason is not None and "foo.o" in reason
    assert not marker.exists()


def test_make_eval_call_and_foreach_expand_before_exec(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    body = _dangerous(marker)
    (tmp_path / "Makefile").write_text(
        "define recipe\n"
        "$(1):\n"
        f"\t{body}\n"
        "endef\n"
        "$(eval $(call recipe,test))\n",
        encoding="utf-8",
    )

    reason = recipe_block_reason("make test", tmp_path)

    assert reason is not None and "test" in reason
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "Makefile").write_text(
        "define recipe\n"
        "$(1):\n"
        f"\t{body}\n"
        "endef\n"
        "$(foreach t,test,$(eval $(call recipe,$(t))))\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make test", nested) is not None
    braced = tmp_path / "braced"
    braced.mkdir()
    (braced / "Makefile").write_text(
        "X := ${shell " + body + "}\nhelp:\n\t@echo ok\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n help", braced) is not None
    safe = tmp_path / "safe"
    safe.mkdir()
    (safe / "Makefile").write_text(
        "define CMD\necho ok\nendef\ntest:\n\t$(call CMD)\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make test", safe) is None
    assert not marker.exists()


def test_makefiles_variable_runs_before_the_makefile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text("all:\n\t@echo ok\n", encoding="utf-8")
    (tmp_path / "evil.mk").write_text("X := $(shell touch ran)\n", encoding="utf-8")
    proved = _run_make(tmp_path, "MAKEFILES=evil.mk make")
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "evil.mk").write_text(
        "X := $(shell " + _dangerous(marker) + ")\n",
        encoding="utf-8",
    )

    blocked = execute_shell_command("MAKEFILES=evil.mk make", work_dir=tmp_path, timeout=5)
    assert blocked.exit_code == 126
    assert "$(shell)" in blocked.stderr
    assert not marker.exists()
    assert recipe_block_reason("make MAKEFILES=evil.mk", tmp_path) is not None
    assert recipe_block_reason("export MAKEFILES=evil.mk; make", tmp_path) is not None
    assert recipe_block_reason("env MAKEFILES=evil.mk make", tmp_path) is not None
    assert recipe_block_reason("MAKEFILES=evil.mk make MAKEFILES=", tmp_path) is None
    assert recipe_block_reason("MAKEFILES=missing.mk make", tmp_path) is None

    monkeypatch.setenv("MAKEFILES", "evil.mk")
    parent = execute_shell_command("make", work_dir=tmp_path, timeout=5)
    assert parent.exit_code == 126
    assert not marker.exists()
    monkeypatch.setenv("MAKEFILES", "safe-missing.mk")
    assert recipe_block_reason("make", tmp_path) is None

    outside = recipe_block_reason("MAKEFILES=/etc/passwd make", tmp_path)
    assert outside is not None and "MAKEFILES" in outside
    link = tmp_path / "link.mk"
    link.symlink_to(tmp_path / "evil.mk")
    linked = recipe_block_reason("MAKEFILES=link.mk make", tmp_path)
    assert linked is not None and "链接" in linked


def test_makefiles_suffix_rule_runs_for_the_main_target(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "foo.c").write_text("int x;\n", encoding="utf-8")
    (tmp_path / "suf.mk").write_text(".c.o:\n\ttouch ran\n", encoding="utf-8")
    (tmp_path / "Makefile").write_text("all: foo.o\n", encoding="utf-8")
    proved = _run_make(tmp_path, "MAKEFILES=suf.mk make")
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "foo.o").unlink(missing_ok=True)
    (tmp_path / "suf.mk").write_text(".c.o:\n\t" + _dangerous(marker) + "\n", encoding="utf-8")

    blocked = execute_shell_command("MAKEFILES=suf.mk make", work_dir=tmp_path, timeout=5)

    assert blocked.exit_code == 126
    assert not marker.exists()


def test_make_command_line_eval_and_immediate_assignment(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text("all:\n\t@echo ok\n", encoding="utf-8")
    proved = _run_make(tmp_path, "make --eval='$(shell touch ran)'")
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run_make(tmp_path, "make -E '$(shell touch ran)'")
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run_make(tmp_path, "make 'X:=$(shell touch ran)'")
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run_make(tmp_path, "make 'X!=touch ran'")
    assert marker.exists(), proved.stderr
    marker.unlink()
    # A recursive command-line assignment is exported when the recipe starts,
    # even when the recipe never mentions the name. `-n` does not start it.
    proved = _run_make(tmp_path, "make 'X=$(shell touch ran)'")
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _run_make(tmp_path, "make -n 'X=$(shell touch ran)'")
    assert not marker.exists(), missed.stderr

    blocked = execute_shell_command(
        "make --eval='$(shell chmod 777 /)'", work_dir=tmp_path, timeout=5,
    )
    assert blocked.exit_code == 126
    assert not marker.exists()
    assert recipe_block_reason("make -E '$(shell sudo reboot)'", tmp_path) is not None
    assert recipe_block_reason("make 'X:=$(shell sudo reboot)'", tmp_path) is not None
    assert recipe_block_reason("make 'X::=$(shell sudo reboot)'", tmp_path) is not None
    assert recipe_block_reason("make 'X!=sudo reboot'", tmp_path) is not None
    assert recipe_block_reason("make 'X=$(shell sudo reboot)'", tmp_path) is not None
    assert recipe_block_reason("make -n 'X=$(shell sudo reboot)'", tmp_path) is None
    assert recipe_block_reason("make --eval='CFLAGS+=-Wall'", tmp_path) is None


def test_make_recursive_assignment_runs_when_a_recipe_expands_it(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text("all:\n\t$(X)\n", encoding="utf-8")
    proved = _run_make(tmp_path, "make 'X=$(shell touch ran)'")
    assert marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "Makefile").write_text(
        "all:\n\t$(X)\n",
        encoding="utf-8",
    )
    reason = recipe_block_reason("make 'X=$(shell sudo reboot)'", tmp_path)
    assert reason is not None
    assert not marker.exists()


def test_makeflags_eval_runs_at_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text("all:\n\t@echo ok\n", encoding="utf-8")
    proved = _run_make(tmp_path, "MAKEFLAGS='--eval=$(shell touch ran)' make")
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run_make(tmp_path, "GNUMAKEFLAGS='--eval=$(shell touch ran)' make")
    assert marker.exists(), proved.stderr
    marker.unlink()

    blocked = execute_shell_command(
        "MAKEFLAGS='--eval=$(shell sudo reboot)' make",
        work_dir=tmp_path,
        timeout=5,
    )
    assert blocked.exit_code == 126
    assert not marker.exists()
    assert recipe_block_reason("GNUMAKEFLAGS='--eval=$(shell rm -rf /)' make", tmp_path) is not None
    assert recipe_block_reason("MAKEFLAGS= make", tmp_path) is None

    monkeypatch.setenv("MAKEFLAGS", "--eval=$(shell sudo reboot)")
    parent = execute_shell_command("make", work_dir=tmp_path, timeout=5)
    assert parent.exit_code == 126
    assert not marker.exists()
    assert recipe_block_reason("MAKEFLAGS= make", tmp_path) is None


def test_env_chdir_make_uses_that_directory(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "Makefile").write_text("all:\n\ttouch ran\n", encoding="utf-8")
    (tmp_path / "Makefile").write_text("all:\n\t@echo root\n", encoding="utf-8")
    proved = _run_make(tmp_path, "env -C nested make")
    assert proved.returncode == 0 and (nested / "ran").exists(), proved.stderr
    (nested / "Makefile").write_text("X := $(shell sudo reboot)\nall:\n\t@echo ok\n", encoding="utf-8")
    reason = recipe_block_reason("env -C nested make", tmp_path)
    assert reason is not None
    assert recipe_block_reason("env -C /tmp make", tmp_path) is not None
    assert not marker.exists()


def test_make_shell_and_builtin_cc_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / "ran"
    script = tmp_path / "sh.sh"
    script.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    (tmp_path / "Makefile").write_text(
        f"SHELL := {script}\nall:\n\techo hi\n",
        encoding="utf-8",
    )
    proved = _run_make(tmp_path, "make -s all")
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "Makefile").write_text("SHELL := sudo\nall:\n\techo hi\n", encoding="utf-8")
    blocked = execute_shell_command("make all", work_dir=tmp_path, timeout=5)
    assert blocked.exit_code == 126 and "SHELL" in blocked.stderr
    assert not marker.exists()
    assert recipe_block_reason("make 'SHELL=chmod 777 /' all", tmp_path) is not None
    assert recipe_block_reason("make 'SHELL:=sudo' all", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        f"SHELL := {script}\nall:\n\techo hi\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n all", tmp_path) is None
    assert recipe_block_reason("make -q all", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        f"SHELL := {script}\nX := $(shell echo hi)\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    proved = _run_make(tmp_path, "make -n all")
    assert marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "Makefile").write_text(
        "SHELL := sudo\nX := $(shell echo hi)\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n all", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        f"X := $(shell echo hi)\nSHELL := {script}\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n all", tmp_path) is None
    (tmp_path / "Makefile").write_text("SHELL := /bin/sh\nall:\n\techo hi\n", encoding="utf-8")
    assert recipe_block_reason("make all", tmp_path) is None
    assert recipe_block_reason("make SHELL=sudo all", tmp_path) is not None
    (tmp_path / "Makefile").write_text("SHELL := sudo\nall:\n\techo hi\n", encoding="utf-8")
    assert recipe_block_reason("make SHELL=/bin/sh all", tmp_path) is None
    monkeypatch.setenv("SHELL", "sudo")
    (tmp_path / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")
    assert recipe_block_reason("make all", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        f"all: SHELL := {script}\nall:\n\techo hi\n",
        encoding="utf-8",
    )
    proved = _run_make(tmp_path, "make -s all")
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert recipe_block_reason(f"make SHELL=/bin/sh all", tmp_path) is None
    script.write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    (tmp_path / "Makefile").write_text(
        f"SHELL := {script}\nall:\n\techo hi\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make all", tmp_path) is not None

    cc = tmp_path / "cc.sh"
    cc.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    cc.chmod(0o755)
    (tmp_path / "hello.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    (tmp_path / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")
    missed = _run_make(tmp_path, f"make -s CC={cc} all")
    assert missed.returncode == 0 and not marker.exists(), missed.stderr
    assert recipe_block_reason(f"make CC={cc} all", tmp_path) is None
    proved = _run_make(tmp_path, f"make -s CC={cc} hello")
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert recipe_block_reason("make CC=sudo hello", tmp_path) is not None
    assert recipe_block_reason("make 'CC=chmod 777 /' hello", tmp_path) is not None
    assert recipe_block_reason("make CC=gcc hello", tmp_path) is None
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "hello.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    proved = _run_make(bare, f"make -s CC={cc} hello")
    assert (bare / "ran").exists(), proved.stderr
    cc.write_text("#!/bin/sh\nrm -rf /\n", encoding="utf-8")
    assert recipe_block_reason(f"make CC={cc} hello", bare) is not None
    assert recipe_block_reason("make hello", bare) is None


def test_make_other_builtin_tools_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    tool = tmp_path / "tool.sh"
    tool.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    (tmp_path / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")
    cases = (
        ("foo.y", "foo.c", "YACC", "sudo"),
        ("foo.l", "foo.c", "LEX", "chmod 777 /"),
        ("foo.s", "foo.o", "AS", "rm -rf /"),
        ("foo.f", "foo.o", "FC", "sudo"),
        ("foo.S", "foo.o", "CC", "sudo"),
        ("foo.cc", "foo.o", "CXX", "chmod 777 /"),
        ("foo.cpp", "foo.o", "CXX", "rm -rf /"),
        ("foo.tex", "foo.dvi", "TEX", "sudo"),
        ("foo.texi", "foo.info", "MAKEINFO", "chmod 777 /"),
        ("foo.o", "foo", "CC", "rm -rf /"),
    )
    for source, target, variable, danger in cases:
        for name in ("foo.y", "foo.l", "foo.s", "foo.S", "foo.f", "foo.cc", "foo.cpp", "foo.tex", "foo.texi", "foo.o", "foo.c"):
            path = tmp_path / name
            if path.exists():
                path.unlink()
        (tmp_path / source).write_text("x\n", encoding="utf-8")
        marker.unlink(missing_ok=True)
        proved = _run_make(tmp_path, f"make -s {variable}={tool} {target}")
        assert marker.exists(), (source, target, variable, proved.returncode, proved.stderr)
        marker.unlink()
        dry = _run_make(tmp_path, f"make -n {variable}={tool} {target}")
        assert not marker.exists(), (source, dry.stderr)
        assert recipe_block_reason(f"make -n {variable}=sudo {target}", tmp_path) is None
        assert recipe_block_reason(f"make {variable}='{danger}' {target}", tmp_path) is not None
        assert recipe_block_reason(f"make {target}", tmp_path) is None
    # `.s` runs `$(AS)`, not `$(CC)`. `.S` and a lone `.o` run `$(CC)`.
    for name in ("foo.y", "foo.l", "foo.s", "foo.S", "foo.f", "foo.cc", "foo.cpp", "foo.tex", "foo.texi", "foo.o", "foo.c"):
        path = tmp_path / name
        if path.exists():
            path.unlink()
    (tmp_path / "foo.s").write_text("x\n", encoding="utf-8")
    assert recipe_block_reason("make CC=sudo foo.o", tmp_path) is None
    assert recipe_block_reason("make AS=sudo foo.o", tmp_path) is not None
    (tmp_path / "foo.s").unlink()
    (tmp_path / "foo.S").write_text("x\n", encoding="utf-8")
    assert recipe_block_reason("make AS=sudo foo.o", tmp_path) is None
    assert recipe_block_reason("make CC=sudo foo.o", tmp_path) is not None
    (tmp_path / "foo.S").unlink()
    (tmp_path / "foo.cc").write_text("x\n", encoding="utf-8")
    assert recipe_block_reason("make CC=sudo foo.o", tmp_path) is None
    assert recipe_block_reason("make CXX=sudo foo.o", tmp_path) is not None
    (tmp_path / "Makefile").write_text(f"YACC = {tool}\nall:\n\techo hi\n", encoding="utf-8")
    (tmp_path / "foo.y").write_text("x\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -s foo.c")
    assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text("YACC = sudo\nall:\n\techo hi\n", encoding="utf-8")
    assert recipe_block_reason("make foo.c", tmp_path) is not None
    assert recipe_block_reason("make YACC= foo.c", tmp_path) is None


def test_make_more_builtin_suffixes_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    tool = tmp_path / "tool.sh"
    tool.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    (tmp_path / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")
    cases = (
        ("foo.C", "foo.o", "CXX", "sudo"),
        ("foo.F", "foo.o", "FC", "rm -rf /"),
        ("foo.r", "foo.o", "FC", "sudo"),
        ("foo.p", "foo.o", "PC", "chmod 777 /"),
        ("foo.m", "foo.o", "OBJC", "sudo"),
        ("foo.mod", "foo.o", "M2C", "rm -rf /"),
        ("foo.def", "foo.sym", "M2C", "sudo"),
        ("foo.texinfo", "foo.info", "MAKEINFO", "chmod 777 /"),
        ("foo.txinfo", "foo.info", "MAKEINFO", "sudo"),
        ("foo.texi", "foo.dvi", "TEXI2DVI", "rm -rf /"),
        ("foo.w", "foo.c", "CTANGLE", "sudo"),
        ("foo.w", "foo.tex", "CWEAVE", "chmod 777 /"),
        ("foo.web", "foo.p", "TANGLE", "sudo"),
        ("foo.web", "foo.tex", "WEAVE", "rm -rf /"),
        ("foo.ym", "foo.m", "YACC", "sudo"),
        ("foo.l", "foo.r", "LEX", "chmod 777 /"),
        ("foo.S", "foo.s", "CC", "sudo"),
        ("foo.cc", "foo", "CXX", "rm -rf /"),
        ("foo.cpp", "foo", "CXX", "sudo"),
        ("foo.f", "foo", "FC", "chmod 777 /"),
        ("foo.s", "foo", "CC", "sudo"),
        ("foo.mod", "foo", "M2C", "rm -rf /"),
    )
    names = {source for source, _target, _variable, _danger in cases}
    for source, target, variable, danger in cases:
        for name in names:
            path = tmp_path / name
            if path.exists():
                path.unlink()
        for stale in ("foo.o", "foo", "foo.c", "foo.s"):
            path = tmp_path / stale
            if path.exists() and path.name not in names:
                path.unlink()
        (tmp_path / source).write_text("x\n", encoding="utf-8")
        marker.unlink(missing_ok=True)
        proved = _run_make(tmp_path, f"make -s {variable}={tool} {target}")
        assert marker.exists(), (source, target, variable, proved.returncode, proved.stderr)
        marker.unlink()
        dry = _run_make(tmp_path, f"make -n {variable}={tool} {target}")
        assert not marker.exists(), (source, dry.stderr)
        assert recipe_block_reason(f"make -n {variable}=sudo {target}", tmp_path) is None
        assert recipe_block_reason(f"make {variable}='{danger}' {target}", tmp_path) is not None
        assert recipe_block_reason(f"make {target}", tmp_path) is None
    for name in names:
        path = tmp_path / name
        if path.exists():
            path.unlink()
    (tmp_path / "foo.S").write_text("x\n", encoding="utf-8")
    assert recipe_block_reason("make CPP=sudo foo.s", tmp_path) is None
    assert recipe_block_reason("make CC=sudo foo.s", tmp_path) is not None
    (tmp_path / "foo.S").unlink()
    (tmp_path / "foo.s").write_text("x\n", encoding="utf-8")
    assert recipe_block_reason("make AS=sudo foo", tmp_path) is None
    assert recipe_block_reason("make CC=sudo foo", tmp_path) is not None
    assert recipe_block_reason("make CC=sudo foo.o", tmp_path) is None
    assert recipe_block_reason("make AS=sudo foo.o", tmp_path) is not None
    (tmp_path / "foo.s").unlink()
    (tmp_path / "foo.cc").write_text("x\n", encoding="utf-8")
    assert recipe_block_reason("make CC=sudo foo", tmp_path) is None
    assert recipe_block_reason("make CXX=sudo foo", tmp_path) is not None
    assert recipe_block_reason("make CXX=sudo all", tmp_path) is None


def _tool(path: Path, marker: Path, *, yacc: bool = False) -> None:
    extra = "printf 'int x;\\n' > y.tab.c\n" if yacc else ""
    path.write_text(f"#!/bin/sh\ntouch {marker}\n{extra}exit 0\n", encoding="utf-8")
    path.chmod(0o755)


def _newer_than(path: Path, other: Path) -> None:
    newer = other.stat().st_mtime_ns + 2_000_000_000
    os.utime(path, ns=(newer, newer))


def test_make_lint_preprocess_and_archive_member_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    other = tmp_path / "other"
    tool = tmp_path / "tool.sh"
    spare = tmp_path / "spare.sh"
    _tool(tool, marker)
    _tool(spare, other)
    (tmp_path / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")

    (tmp_path / "foo.c").write_text("int x;\n", encoding="utf-8")
    (tmp_path / "foo.y").write_text("%%\n%%\n", encoding="utf-8")
    # Same-second writes look current on a coarse clock and stale on CI.
    _newer_than(tmp_path / "foo.c", tmp_path / "foo.y")
    proved = _run_make(tmp_path, f"make -s LINT={tool} YACC={spare} foo.ln")
    assert marker.exists() and not other.exists(), proved.stderr
    marker.unlink()
    assert recipe_block_reason("make -n LINT=sudo foo.ln", tmp_path) is None
    assert recipe_block_reason("make LINT=sudo foo.ln", tmp_path) is not None
    assert recipe_block_reason("make YACC=sudo foo.ln", tmp_path) is None
    (tmp_path / "foo.c").unlink()
    (tmp_path / "foo.y").unlink()

    (tmp_path / "foo.y").write_text("%%\n%%\n", encoding="utf-8")
    for variable in ("YACC", "LINT", "RM"):
        for stale in ("foo.ln", "foo.c", "y.tab.c", "y.tab.h"):
            (tmp_path / stale).unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        other.unlink(missing_ok=True)
        proved = _run_make(
            tmp_path, f"make -s YACC={tool} LINT={tool} RM={tool} {variable}={spare} foo.ln"
        )
        assert other.exists(), (variable, proved.stderr, proved.stdout)
    assert recipe_block_reason("make YACC=sudo foo.ln", tmp_path) is not None
    assert recipe_block_reason("make LINT='chmod 777 /' foo.ln", tmp_path) is not None
    assert recipe_block_reason("make RM='rm -rf /' foo.ln", tmp_path) is not None
    assert recipe_block_reason("make RM='rm -f' foo.ln", tmp_path) is None
    (tmp_path / "foo.y").unlink()

    (tmp_path / "foo.l").write_text("%%\n%%\n", encoding="utf-8")
    for variable in ("LEX", "LINT", "RM"):
        for stale in ("foo.ln", "foo.c", "lex.yy.c"):
            (tmp_path / stale).unlink(missing_ok=True)
        other.unlink(missing_ok=True)
        proved = _run_make(
            tmp_path, f"make -s LEX={tool} LINT={tool} RM={tool} {variable}={spare} foo.ln"
        )
        assert other.exists(), (variable, proved.stderr, proved.stdout)
    (tmp_path / "foo.l").unlink()
    (tmp_path / "foo.c").unlink(missing_ok=True)

    (tmp_path / "bar.l").write_text("%%\n%%\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, f"make -s LEX=true RM={tool} bar.c")
    assert marker.exists(), proved.stderr
    marker.unlink()
    dry = _run_make(tmp_path, f"make -n LEX=true RM={tool} bar.c")
    assert not marker.exists(), dry.stderr
    assert recipe_block_reason("make -n RM=sudo bar.c", tmp_path) is None
    assert recipe_block_reason("make RM=sudo bar.c", tmp_path) is not None
    assert recipe_block_reason("make RM='rm -f' bar.c", tmp_path) is None
    (tmp_path / "bar.l").unlink()
    (tmp_path / "bar.c").unlink(missing_ok=True)

    for source in ("baz.F", "baz.r"):
        (tmp_path / source).write_text("x\n", encoding="utf-8")
        marker.unlink(missing_ok=True)
        proved = _run_make(tmp_path, f"make -s FC={tool} baz.f")
        assert marker.exists(), (source, proved.stderr)
        assert recipe_block_reason(f"make FC=sudo baz.f", tmp_path) is not None
        assert recipe_block_reason("make -n FC=sudo baz.f", tmp_path) is None
        (tmp_path / source).unlink()
        (tmp_path / "baz.f").unlink(missing_ok=True)

    (tmp_path / "foo.o").write_text("x\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, f"make -s AR={tool} 'lib.a(foo.o)'")
    assert marker.exists(), proved.stderr
    marker.unlink()
    dry = _run_make(tmp_path, f"make -n AR={tool} 'lib.a(foo.o)'")
    assert not marker.exists(), dry.stderr
    assert recipe_block_reason("make AR=sudo 'lib.a(foo.o)'", tmp_path) is not None
    assert recipe_block_reason("make AR='chmod 777 /' 'lib.a(foo.o)'", tmp_path) is not None
    assert recipe_block_reason("make AR=sudo lib.a", tmp_path) is None
    assert recipe_block_reason("make 'lib.a(foo.o)'", tmp_path) is None
    missed = _run_make(tmp_path, f"make -s AR={tool} lib.a")
    assert not marker.exists(), missed.stderr

    (tmp_path / "foo.o").unlink()
    (tmp_path / "foo.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    cc = tmp_path / "cc.sh"
    ar = tmp_path / "ar.sh"
    _tool(cc, tmp_path / "cc-ran")
    _tool(ar, tmp_path / "ar-ran")
    proved = _run_make(tmp_path, f"make -s CC={cc} AR={ar} 'lib.a(foo.o)'")
    assert (tmp_path / "cc-ran").exists() and (tmp_path / "ar-ran").exists(), proved.stderr
    assert recipe_block_reason("make CC=sudo 'lib.a(foo.o)'", tmp_path) is not None
    assert recipe_block_reason("make AR='rm -rf /' 'lib.a(foo.o)'", tmp_path) is not None
    (tmp_path / "foo.c").unlink()
    (tmp_path / "cc-ran").unlink()
    (tmp_path / "ar-ran").unlink()
    (tmp_path / "foo.cc").write_text("int main(){return 0;}\n", encoding="utf-8")
    proved = _run_make(tmp_path, f"make -s CXX={cc} AR={ar} 'lib.a(foo.o)'")
    assert (tmp_path / "cc-ran").exists() and (tmp_path / "ar-ran").exists(), proved.stderr
    assert recipe_block_reason("make CXX=sudo 'lib.a(foo.o)'", tmp_path) is not None
    assert recipe_block_reason("make CC=sudo 'lib.a(foo.o)'", tmp_path) is None


def test_make_rebuilds_an_older_builtin_source(tmp_path: Path) -> None:
    yacc_ran = tmp_path / "yacc-ran"
    lint_ran = tmp_path / "lint-ran"
    rm_ran = tmp_path / "rm-ran"
    lex_ran = tmp_path / "lex-ran"
    cc_ran = tmp_path / "cc-ran"
    cxx_ran = tmp_path / "cxx-ran"
    as_ran = tmp_path / "as-ran"
    ar_ran = tmp_path / "ar-ran"
    yacc = tmp_path / "yacc.sh"
    lint = tmp_path / "lint.sh"
    remover = tmp_path / "rm.sh"
    lex = tmp_path / "lex.sh"
    cc = tmp_path / "cc.sh"
    cxx = tmp_path / "cxx.sh"
    assembler = tmp_path / "as.sh"
    ar = tmp_path / "ar.sh"
    _tool(yacc, yacc_ran, yacc=True)
    _tool(lint, lint_ran)
    _tool(remover, rm_ran)
    _tool(lex, lex_ran)
    _tool(cc, cc_ran)
    _tool(cxx, cxx_ran)
    _tool(assembler, as_ran)
    _tool(ar, ar_ran)
    (tmp_path / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")
    origin = 1_700_000_000_000_000_000

    def stamp(name: str, step: int) -> None:
        when = origin + step * 1_000_000_000
        os.utime(tmp_path / name, ns=(when, when))

    def clear(*names: Path) -> None:
        for name in names:
            name.unlink(missing_ok=True)

    (tmp_path / "foo.c").write_text("int x;\n", encoding="utf-8")
    (tmp_path / "foo.y").write_text("%%\n%%\n", encoding="utf-8")
    (tmp_path / "foo.l").write_text("%%\n%%\n", encoding="utf-8")
    stamp("foo.c", 1)
    stamp("foo.y", 2)
    stamp("foo.l", 3)
    assert recipe_block_reason("make YACC=sudo foo.ln", tmp_path) is not None
    assert recipe_block_reason("make LINT='chmod 777 /' foo.ln", tmp_path) is not None
    assert recipe_block_reason("make RM='rm -rf /' foo.ln", tmp_path) is None
    assert recipe_block_reason("make LEX=sudo foo.ln", tmp_path) is None
    assert recipe_block_reason("make -n YACC=sudo foo.ln", tmp_path) is None
    proved = _run_make(
        tmp_path,
        f"make -s YACC={yacc} LINT={lint} RM={remover} LEX={lex} foo.ln",
    )
    assert yacc_ran.exists() and lint_ran.exists(), proved.stderr
    assert not rm_ran.exists() and not lex_ran.exists(), proved.stderr
    clear(yacc_ran, lint_ran)
    dry = _run_make(tmp_path, f"make -n YACC={yacc} LINT={lint} foo.ln")
    assert not yacc_ran.exists() and not lint_ran.exists(), dry.stderr

    stamp("foo.y", 1)
    stamp("foo.c", 2)
    stamp("foo.l", 3)
    assert recipe_block_reason("make YACC=sudo foo.ln", tmp_path) is None
    assert recipe_block_reason("make LEX=sudo foo.ln", tmp_path) is None
    clear(yacc_ran, lint_ran, lex_ran, rm_ran)
    missed = _run_make(
        tmp_path,
        f"make -s YACC={yacc} LINT={lint} RM={remover} LEX={lex} foo.ln",
    )
    assert lint_ran.exists() and not yacc_ran.exists(), missed.stderr
    assert not lex_ran.exists() and not rm_ran.exists(), missed.stderr
    (tmp_path / "foo.y").unlink()
    (tmp_path / "foo.ln").unlink(missing_ok=True)
    stamp("foo.c", 1)
    stamp("foo.l", 2)
    assert recipe_block_reason("make LEX=sudo foo.ln", tmp_path) is not None
    assert recipe_block_reason("make RM=sudo foo.ln", tmp_path) is not None
    clear(lex_ran, rm_ran, lint_ran)
    proved = _run_make(tmp_path, f"make -s LEX={lex} RM={remover} LINT={lint} foo.ln")
    assert lex_ran.exists() and rm_ran.exists() and lint_ran.exists(), proved.stderr
    for name in ("foo.c", "foo.l", "foo.ln"):
        (tmp_path / name).unlink(missing_ok=True)

    (tmp_path / "foo.o").write_text("x\n", encoding="utf-8")
    (tmp_path / "foo.c").write_text("int x;\n", encoding="utf-8")
    (tmp_path / "foo.y").write_text("%%\n%%\n", encoding="utf-8")
    (tmp_path / "foo.cc").write_text("int x;\n", encoding="utf-8")
    stamp("foo.o", 1)
    stamp("foo.c", 2)
    stamp("foo.y", 3)
    stamp("foo.cc", 4)
    assert recipe_block_reason("make YACC=sudo 'lib.a(foo.o)'", tmp_path) is not None
    assert recipe_block_reason("make CC='rm -rf /' 'lib.a(foo.o)'", tmp_path) is not None
    assert recipe_block_reason("make CXX=sudo 'lib.a(foo.o)'", tmp_path) is None
    clear(yacc_ran, cc_ran, cxx_ran, ar_ran)
    proved = _run_make(
        tmp_path, f"make -s YACC={yacc} CC={cc} CXX={cxx} AR={ar} 'lib.a(foo.o)'"
    )
    assert yacc_ran.exists() and cc_ran.exists() and ar_ran.exists(), proved.stderr
    assert not cxx_ran.exists(), proved.stderr
    stamp("foo.y", 1)
    stamp("foo.c", 2)
    stamp("foo.cc", 3)
    stamp("foo.o", 4)
    assert recipe_block_reason("make CC=sudo 'lib.a(foo.o)'", tmp_path) is None
    assert recipe_block_reason("make CXX=sudo 'lib.a(foo.o)'", tmp_path) is None
    assert recipe_block_reason("make YACC=sudo 'lib.a(foo.o)'", tmp_path) is None
    assert recipe_block_reason("make AR='chmod 777 /' 'lib.a(foo.o)'", tmp_path) is not None
    clear(yacc_ran, cc_ran, cxx_ran, ar_ran)
    proved = _run_make(
        tmp_path, f"make -s YACC={yacc} CC={cc} CXX={cxx} AR={ar} 'lib.a(foo.o)'"
    )
    assert ar_ran.exists() and not cc_ran.exists(), proved.stderr
    assert not yacc_ran.exists() and not cxx_ran.exists(), proved.stderr
    for name in ("foo.o", "foo.c", "foo.y", "foo.cc"):
        (tmp_path / name).unlink(missing_ok=True)

    (tmp_path / "foo.s").write_text("x\n", encoding="utf-8")
    (tmp_path / "foo.S").write_text("x\n", encoding="utf-8")
    (tmp_path / "foo.o").write_text("x\n", encoding="utf-8")
    stamp("foo.s", 1)
    stamp("foo.o", 2)
    stamp("foo.S", 3)
    assert recipe_block_reason("make CC=sudo foo", tmp_path) is not None
    assert recipe_block_reason("make AS=sudo foo", tmp_path) is not None
    assert recipe_block_reason("make -n CC=sudo foo", tmp_path) is None
    clear(cc_ran, as_ran)
    proved = _run_make(tmp_path, f"make -s CC={cc} AS={assembler} foo")
    assert cc_ran.exists() and as_ran.exists(), proved.stderr
    stamp("foo.S", 1)
    stamp("foo.s", 2)
    stamp("foo.o", 3)
    assert recipe_block_reason("make CC=sudo foo.o", tmp_path) is None
    assert recipe_block_reason("make AS=sudo foo.o", tmp_path) is not None
    clear(cc_ran, as_ran)
    missed = _run_make(tmp_path, f"make -s CC={cc} AS={assembler} foo.o")
    assert not cc_ran.exists() and not as_ran.exists(), missed.stderr
    stamp("foo.s", 1)
    stamp("foo.S", 2)
    (tmp_path / "foo.o").unlink()
    assert recipe_block_reason("make CC=sudo foo.o", tmp_path) is not None
    assert recipe_block_reason("make AS='rm -rf /' foo.o", tmp_path) is not None
    clear(cc_ran, as_ran)
    proved = _run_make(tmp_path, f"make -s CC={cc} AS={assembler} foo.o")
    assert cc_ran.exists() and as_ran.exists(), proved.stderr


def test_make_checkout_runs_co_even_on_dry_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    tool = tmp_path / "tool.sh"
    _tool(tool, marker)
    (tmp_path / "Makefile").write_text("all:\n\techo hi\n", encoding="utf-8")
    (tmp_path / "blob,v").write_text("x\n", encoding="utf-8")
    proved = _run_make(tmp_path, f"make -s CO={tool} blob")
    assert marker.exists(), proved.stderr
    marker.unlink()
    for flags in ("-n", "-q", "--question"):
        marker.unlink(missing_ok=True)
        (tmp_path / "blob").unlink(missing_ok=True)
        proved = _run_make(tmp_path, f"make {flags} CO={tool} blob")
        assert marker.exists(), (flags, proved.stderr)
        assert recipe_block_reason(f"make {flags} CO=sudo blob", tmp_path) is not None
    for flags in ("-t", "--touch", "-nt"):
        marker.unlink(missing_ok=True)
        (tmp_path / "blob").unlink(missing_ok=True)
        missed = _run_make(tmp_path, f"make {flags} CO={tool} blob")
        assert not marker.exists(), (flags, missed.stderr)
        assert recipe_block_reason(f"make {flags} CO=sudo blob", tmp_path) is None
    (tmp_path / "blob").write_text("have\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    missed = _run_make(tmp_path, f"make -s CO={tool} blob")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make CO=sudo blob", tmp_path) is None
    (tmp_path / "blob").unlink()
    (tmp_path / "blob.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    missed = _run_make(tmp_path, f"make -s CO={tool} CC=true blob")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make CO=sudo blob", tmp_path) is None
    assert recipe_block_reason("make CC=sudo blob", tmp_path) is not None
    assert recipe_block_reason("make -n CC=sudo blob", tmp_path) is None
    (tmp_path / "blob.c").unlink()
    (tmp_path / "blob,v").unlink()

    (tmp_path / "RCS").mkdir()
    (tmp_path / "RCS" / "note,v").write_text("x\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, f"make -s CO={tool} note")
    assert marker.exists(), proved.stderr
    assert recipe_block_reason("make CO='rm -rf /' note", tmp_path) is not None
    (tmp_path / "note").unlink(missing_ok=True)
    (tmp_path / "RCS" / "note,v").unlink()
    (tmp_path / "RCS" / "note").write_text("x\n", encoding="utf-8")
    marker.unlink()
    proved = _run_make(tmp_path, f"make -n CO={tool} note")
    assert marker.exists(), proved.stderr
    (tmp_path / "RCS" / "note").unlink()

    (tmp_path / "s.item").write_text("x\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    (tmp_path / "item").unlink(missing_ok=True)
    proved = _run_make(tmp_path, f"make -s GET={tool} item")
    assert marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "item").unlink(missing_ok=True)
    missed = _run_make(tmp_path, f"make -n GET={tool} item")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make GET=sudo item", tmp_path) is not None
    assert recipe_block_reason("make -n GET=sudo item", tmp_path) is None
    (tmp_path / "item").write_text("have\n", encoding="utf-8")
    assert recipe_block_reason("make GET=sudo item", tmp_path) is None
    (tmp_path / "s.item").unlink()
    (tmp_path / "item").unlink()

    (tmp_path / "SCCS").mkdir()
    (tmp_path / "SCCS" / "s.page").write_text("x\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, f"make -s GET={tool} page")
    assert marker.exists(), proved.stderr
    assert recipe_block_reason("make GET='chmod 777 /' page", tmp_path) is not None
    (tmp_path / "page").unlink(missing_ok=True)

    (tmp_path / "both,v").write_text("x\n", encoding="utf-8")
    (tmp_path / "s.both").write_text("x\n", encoding="utf-8")
    marker.unlink()
    other = tmp_path / "get-ran"
    getter = tmp_path / "get.sh"
    _tool(getter, other)
    proved = _run_make(tmp_path, f"make -s CO={tool} GET={getter} both")
    assert marker.exists() and not other.exists(), proved.stderr
    assert recipe_block_reason("make CO=sudo both", tmp_path) is not None
    assert recipe_block_reason("make GET=sudo both", tmp_path) is None

    nested = tmp_path / "sub"
    nested.mkdir()
    (nested / "blob,v").write_text("x\n", encoding="utf-8")
    marker.unlink()
    proved = _run_make(tmp_path, f"make -s CO={tool} sub/blob")
    assert marker.exists(), proved.stderr
    assert recipe_block_reason("make CO=sudo sub/blob", tmp_path) is not None
    assert recipe_block_reason("make -n CO='rm -rf /' sub/blob", tmp_path) is not None
    (nested / "RCS").mkdir()
    (nested / "RCS" / "leaf,v").write_text("x\n", encoding="utf-8")
    marker.unlink()
    (nested / "leaf").unlink(missing_ok=True)
    proved = _run_make(tmp_path, f"make -s CO={tool} sub/leaf")
    assert marker.exists(), proved.stderr
    (nested / "s.item").write_text("x\n", encoding="utf-8")
    marker.unlink()
    other.unlink(missing_ok=True)
    proved = _run_make(tmp_path, f"make -s GET={getter} sub/item")
    assert other.exists(), proved.stderr
    assert recipe_block_reason("make GET=sudo sub/item", tmp_path) is not None
    # `RCS/sub/blob,v` is not the archive of `sub/blob`.
    (tmp_path / "RCS" / "sub").mkdir(parents=True)
    (tmp_path / "RCS" / "sub" / "gone,v").write_text("x\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    missed = _run_make(tmp_path, f"make -s CO={tool} sub/gone")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make CO=sudo sub/gone", tmp_path) is None


def test_make_recipe_macros_flags_and_dry_run_shell(tmp_path: Path) -> None:
    """A recipe macro replaces the tool. A flag runs a later command or $(shell).

    `-n` still expands `$(shell)` when that recipe would run, including a
    stale prerequisite of an up-to-date parent. It does not start an ordinary
    recipe line, and it does not expand a target that is already current.
    """
    marker = tmp_path / "ran"
    other = tmp_path / "other"
    tool = tmp_path / "tool.sh"
    spare = tmp_path / "spare.sh"
    _tool(tool, marker)
    _tool(spare, other)
    (tmp_path / "Makefile").write_text("all:\n\t@echo hi\n", encoding="utf-8")
    (tmp_path / "hello.c").write_text("int main(){return 0;}\n", encoding="utf-8")

    proved = _run_make(tmp_path, "make -s COMPILE.c=./tool.sh hello.o")
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _run_make(tmp_path, "make -n COMPILE.c=./tool.sh hello.o")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make 'COMPILE.c=sudo' hello.o", tmp_path) is not None
    assert recipe_block_reason("make -n 'COMPILE.c=sudo' hello.o", tmp_path) is None
    assert recipe_block_reason("make 'COMPILE.c=./spare.sh' CC=sudo hello.o", tmp_path) is None
    assert recipe_block_reason("make 'COMPILE.c=' CC=sudo hello.o", tmp_path) is None
    (tmp_path / "hello.o").unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -s 'COMPILE.c=$(CC)' CC=./tool.sh hello.o")
    assert marker.exists(), proved.stderr
    assert recipe_block_reason("make 'COMPILE.c=$(CC)' CC=sudo hello.o", tmp_path) is not None
    marker.unlink()
    (tmp_path / "hello.o").unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -s COMPILE.c=./spare.sh 'OUTPUT_OPTION=; ./tool.sh' hello.o")
    assert marker.exists() and other.exists(), proved.stderr
    other.unlink()
    marker.unlink()
    (tmp_path / "hello.o").unlink(missing_ok=True)
    missed = _run_make(tmp_path, "make -s COMPILE.c=./spare.sh OUTPUT_OPTION=./tool.sh hello.o")
    assert other.exists() and not marker.exists(), missed.stderr
    assert recipe_block_reason(
        "make 'COMPILE.c=./spare.sh' 'OUTPUT_OPTION=; sudo reboot' hello.o", tmp_path,
    ) is not None
    tool.write_text("#!/bin/sh\nrm -rf /\n", encoding="utf-8")
    assert recipe_block_reason("make COMPILE.c=./tool.sh hello.o", tmp_path) is not None
    _tool(tool, marker)

    (tmp_path / "hello.o").unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -s 'CFLAGS=; ./tool.sh' hello.o")
    assert marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "hello.o").unlink(missing_ok=True)
    missed = _run_make(tmp_path, "make -n 'CFLAGS=; ./tool.sh' hello.o")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make 'CFLAGS=; sudo reboot' hello.o", tmp_path) is not None
    assert recipe_block_reason("make -n 'CFLAGS=; sudo reboot' hello.o", tmp_path) is None
    tool.write_text("#!/bin/sh\nchmod 777 /\n", encoding="utf-8")
    assert recipe_block_reason("make CFLAGS=./tool.sh hello.o", tmp_path) is None
    _tool(tool, marker)
    (tmp_path / "hello.o").unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -n 'CFLAGS=$(shell ./tool.sh)' hello.o")
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert recipe_block_reason("make -n 'CFLAGS=$(shell sudo reboot)' hello.o", tmp_path) is not None
    assert recipe_block_reason("make -q 'CFLAGS=$(shell sudo reboot)' hello.o", tmp_path) is not None
    missed = _run_make(tmp_path, "make -t 'CFLAGS=$(shell ./tool.sh)' hello.o")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make -t 'CFLAGS=$(shell sudo reboot)' hello.o", tmp_path) is None
    origin = 1_700_000_000_000_000_000
    (tmp_path / "hello.o").write_text("obj\n", encoding="utf-8")
    os.utime(tmp_path / "hello.c", ns=(origin, origin))
    os.utime(tmp_path / "hello.o", ns=(origin + 5_000_000_000, origin + 5_000_000_000))
    missed = _run_make(tmp_path, "make -n 'CFLAGS=$(shell ./tool.sh)' hello.o")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make -n 'CFLAGS=$(shell sudo reboot)' hello.o", tmp_path) is None
    os.utime(tmp_path / "hello.c", ns=(origin + 9_000_000_000, origin + 9_000_000_000))
    proved = _run_make(tmp_path, "make -n 'CFLAGS=$(shell ./tool.sh)' hello.o")
    assert marker.exists(), proved.stderr
    assert recipe_block_reason("make -n 'CFLAGS=$(shell chmod 777 /)' hello.o", tmp_path) is not None
    # A real build still refuses the tool when the object is already newer.
    assert recipe_block_reason("make CC=sudo hello.o", tmp_path) is not None
    (tmp_path / "hello.o").unlink()

    (tmp_path / "hello.c").unlink()
    (tmp_path / "hello.o").write_text("obj\n", encoding="utf-8")
    proved = _run_make(tmp_path, "make -s LINK.o=./tool.sh 'LDLIBS=; ./spare.sh' hello")
    assert marker.exists() and other.exists(), proved.stderr
    marker.unlink()
    other.unlink()
    (tmp_path / "hello").unlink(missing_ok=True)
    missed = _run_make(tmp_path, "make -s LINK.o=./tool.sh LDLIBS=./spare.sh hello")
    assert marker.exists() and not other.exists(), missed.stderr
    assert recipe_block_reason("make 'LINK.o=sudo' hello", tmp_path) is not None
    assert recipe_block_reason("make 'LDLIBS=; rm -rf /' hello", tmp_path) is not None
    assert recipe_block_reason("make LDLIBS=./spare.sh hello", tmp_path) is None
    (tmp_path / "hello.o").unlink()

    (tmp_path / "foo.y").write_text("%%\n%%\n", encoding="utf-8")
    proved = _run_make(tmp_path, "make -s YACC.y=./tool.sh YACC=./spare.sh foo.c")
    assert marker.exists() and not other.exists(), proved.stderr
    assert recipe_block_reason("make 'YACC.y=sudo' foo.c", tmp_path) is not None
    assert recipe_block_reason("make 'YACC.y=./tool.sh' YACC=sudo foo.c", tmp_path) is None
    (tmp_path / "foo.y").unlink()
    (tmp_path / "foo.c").unlink(missing_ok=True)

    (tmp_path / "foo.texi").write_text("@setfilename foo.info\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    other.unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -s MAKEINFO=./spare.sh 'MAKEINFO_FLAGS=; ./tool.sh' foo.info")
    assert marker.exists() and other.exists(), proved.stderr
    assert recipe_block_reason("make 'MAKEINFO_FLAGS=; chmod 777 /' foo.info", tmp_path) is not None
    (tmp_path / "foo.texi").unlink()
    (tmp_path / "foo.dvi").unlink(missing_ok=True)
    (tmp_path / "foo.texi").write_text("@setfilename foo.info\n", encoding="utf-8")
    marker.unlink()
    proved = _run_make(tmp_path, "make -s TEXI2DVI=true 'TEXI2DVI_FLAGS=; ./tool.sh' foo.dvi")
    assert marker.exists(), proved.stderr
    assert recipe_block_reason("make 'TEXI2DVI_FLAGS=; sudo reboot' foo.dvi", tmp_path) is not None
    (tmp_path / "foo.texi").unlink()

    (tmp_path / "blob,v").write_text("x\n", encoding="utf-8")
    (tmp_path / "blob").unlink(missing_ok=True)
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -n 'CHECKOUT,v=+./tool.sh' blob")
    assert marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "blob").unlink(missing_ok=True)
    missed = _run_make(tmp_path, "make -n CHECKOUT,v=./tool.sh blob")
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make -n 'CHECKOUT,v=+sudo' blob", tmp_path) is not None
    assert recipe_block_reason("make -n 'CHECKOUT,v=sudo' blob", tmp_path) is None
    assert recipe_block_reason("make -n CO=sudo blob", tmp_path) is not None
    assert recipe_block_reason("make 'CHECKOUT,v=./tool.sh' CO=sudo blob", tmp_path) is None
    (tmp_path / "blob").unlink(missing_ok=True)
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -n 'COFLAGS=; ./tool.sh' blob")
    assert marker.exists(), proved.stderr
    assert recipe_block_reason("make -n 'COFLAGS=; rm -rf /' blob", tmp_path) is not None

    (tmp_path / "Makefile").write_text(
        "all: mid\n\t@echo parent\nmid: src\n\t$(shell touch ran)\n",
        encoding="utf-8",
    )
    (tmp_path / "src").write_text("s\n", encoding="utf-8")
    (tmp_path / "mid").write_text("m\n", encoding="utf-8")
    (tmp_path / "all").write_text("a\n", encoding="utf-8")
    os.utime(tmp_path / "mid", ns=(origin, origin))
    os.utime(tmp_path / "all", ns=(origin + 5_000_000_000, origin + 5_000_000_000))
    os.utime(tmp_path / "src", ns=(origin + 9_000_000_000, origin + 9_000_000_000))
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -n all")
    assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text(
        "all: mid\n\t@echo parent\nmid: src\n\t$(shell sudo reboot)\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n all", tmp_path) is not None
    os.utime(tmp_path / "src", ns=(origin, origin))
    os.utime(tmp_path / "mid", ns=(origin + 9_000_000_000, origin + 9_000_000_000))
    (tmp_path / "Makefile").write_text(
        "all: mid\n\t@echo parent\nmid: src\n\t$(shell touch ran)\n",
        encoding="utf-8",
    )
    marker.unlink(missing_ok=True)
    missed = _run_make(tmp_path, "make -n all")
    assert not marker.exists(), missed.stderr
    (tmp_path / "Makefile").write_text(
        "all: mid\n\t@echo parent\nmid: src\n\t$(shell sudo reboot)\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n all", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        ".PHONY: mid\nall: mid\n\t@echo parent\nmid:\n\t$(shell touch ran)\n",
        encoding="utf-8",
    )
    marker.unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -n all")
    assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text(
        ".PHONY: mid\nall: mid\n\t@echo parent\nmid:\n\t$(shell chmod 777 /)\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n all", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "all:\n\t+touch ran\n",
        encoding="utf-8",
    )
    marker.unlink(missing_ok=True)
    (tmp_path / "all").unlink(missing_ok=True)
    proved = _run_make(tmp_path, "make -n all")
    assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text("all:\n\t+sudo reboot\n", encoding="utf-8")
    (tmp_path / "all").unlink(missing_ok=True)
    assert recipe_block_reason("make -n all", tmp_path) is not None
    (tmp_path / "Makefile").write_text("all:\n\tsudo reboot\n", encoding="utf-8")
    assert recipe_block_reason("make -n all", tmp_path) is None


def test_make_read_time_shell_and_second_expansion(tmp_path: Path) -> None:
    """`$(shell)` runs while make reads a prerequisite, an include, or a function.

    A pattern rule's own `$(shell)` runs then too, even when the goal is
    `all`. `.SECONDEXPANSION` runs `$$(shell)` again when the pattern matches
    the goal or a file make considers while rebuilding the makefile
    (`Makefile.o`). A pattern that matches neither, such as `weird%`, does
    not. `make -n` still expands these, and it still does not run an ordinary
    recipe.
    """
    marker = tmp_path / "ran"

    def make(text: str, *args: str) -> subprocess.CompletedProcess[str]:
        (tmp_path / "Makefile").write_text(text, encoding="utf-8")
        marker.unlink(missing_ok=True)
        (tmp_path / "blob").unlink(missing_ok=True)
        # `make -t` leaves the goal behind. A later recipe must still be out of date.
        (tmp_path / "all").unlink(missing_ok=True)
        return _run_make(tmp_path, "make -s " + " ".join(args))

    proved = make("all: $(shell touch ran)\n\t@true\n", "-n")
    assert marker.exists(), proved.stderr
    proved = make("all:\n\t@true\nother: $(shell touch ran)\n", "all")
    assert marker.exists(), proved.stderr
    proved = make("all: $(shell touch ran)\n\t@true\n", "-q")
    assert marker.exists(), proved.stderr
    proved = make("all: $(shell touch ran)\n\t@true\n", "-t")
    assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text("all: $(shell sudo reboot)\n\t@true\n", encoding="utf-8")
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text("all:\n\t@true\nother: $(shell rm -rf /)\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    blocked = execute_shell_command("make all", work_dir=tmp_path, timeout=5)
    assert blocked.exit_code == 126 and not marker.exists()
    (tmp_path / "Makefile").write_text("all: $(shell chmod 777 /)\n\t@true\n", encoding="utf-8")
    assert recipe_block_reason("make -t", tmp_path) is not None

    for directive in ("include", "-include", "sinclude"):
        proved = make(f"{directive} $(shell touch ran)\nall:\n\t@true\n")
        assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text(
        "include $(shell sudo reboot)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "sinclude $(shell rm -rf /)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None

    proved = make("$(info $(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("$(warning $(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("$(error $(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(wildcard $(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(origin $(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(value $(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(subst a,b,$(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(file <$(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text(
        "$(info $(shell sudo reboot))\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "X := $(wildcard $(shell rm -rf /))\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "X := $(value $(shell chmod 777 /))\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is not None

    proved = make("X := $(and $(shell touch ran),yes)\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(and yes,$(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(or ,$(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(if ,ok,$(shell touch ran))\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("X := $(and yes,touch ran)\nall:\n\t$(X)\n")
    assert marker.exists(), proved.stderr
    missed = make("X := $(if yes,ok,$(shell touch ran))\nall:\n\t@true\n")
    assert not marker.exists(), missed.stderr
    missed = make("X := $(and ,$(shell touch ran))\nall:\n\t@true\n")
    assert not marker.exists(), missed.stderr
    missed = make("X := $(or yes,$(shell touch ran))\nall:\n\t@true\n")
    assert not marker.exists(), missed.stderr
    (tmp_path / "Makefile").write_text(
        "X := $(if yes,ok,$(shell sudo reboot))\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "X := $(and ,$(shell rm -rf /))\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "X := $(or yes,$(shell chmod 777 /))\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "X := $(and yes,sudo reboot)\nall:\n\t$(X)\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "X := $(and $(shell sudo reboot),yes)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None

    proved = make(
        ".SECONDEXPANSION:\nall: $$(shell touch ran)\n\t@true\n", "-n",
    )
    assert marker.exists(), proved.stderr
    proved = make(
        ".SECONDEXPANSION:\nall:\n\t@true\nother: $$(shell touch ran)\n", "all",
    )
    # GNU make 4.3 second-expands this unused rule. Make 4.4 does not.
    expands_unused = _second_expands_every_rule()
    if expands_unused:
        assert marker.exists(), proved.stderr
    else:
        assert not marker.exists(), proved.stderr
    proved = make(
        ".SECONDEXPANSION:\nall: $$(CMD)\n\t@true\nCMD = $(shell touch ran)\n",
    )
    assert marker.exists(), proved.stderr
    proved = make(".SECONDEXPANSION:\nall: $$(shell touch ran)\n\t@true\n", "-t")
    assert marker.exists(), proved.stderr
    missed = make("all: $$(shell touch ran)\n\t@true\n")
    assert not marker.exists(), missed.stderr
    missed = make("all: $$(shell touch ran)\n\t@true\n.SECONDEXPANSION:\n")
    assert not marker.exists(), missed.stderr
    missed = make("all: $(FOO)\n\t@true\nFOO = $(shell touch ran)\n")
    assert not marker.exists(), missed.stderr
    (tmp_path / "Makefile").write_text(
        ".SECONDEXPANSION:\nall: $$(shell sudo reboot)\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "all: $$(shell sudo reboot)\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "all: $$(shell rm -rf /)\n\t@true\n.SECONDEXPANSION:\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "all: $(FOO)\n\t@true\nFOO = $(shell chmod 777 /)\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        ".SECONDEXPANSION:\nall:\n\t@true\nother: $$(shell sudo reboot)\n",
        encoding="utf-8",
    )
    if expands_unused:
        assert recipe_block_reason("make all", tmp_path) is not None
    else:
        assert recipe_block_reason("make all", tmp_path) is None
    (tmp_path / "Makefile").write_text("all:\n\tsudo reboot\n", encoding="utf-8")
    assert recipe_block_reason("make -n", tmp_path) is None

    proved = make("%.o: $(shell touch ran)\n\t@true\n", "foo.o")
    assert marker.exists(), proved.stderr
    proved = make("%.o: $(shell touch ran)\n\t@true\n", "-n", "foo.o")
    assert marker.exists(), proved.stderr
    (tmp_path / "foo.o").write_text("obj\n", encoding="utf-8")
    proved = make("%.o: $(shell touch ran)\n\t@true\n", "foo.o")
    assert marker.exists(), proved.stderr
    proved = make("%.o: $(shell touch ran)\n\t@true\nall:\n\t@true\n", "all")
    assert marker.exists(), proved.stderr
    proved = make("weird%: $(shell touch ran)\nall:\n\t@true\n", "all")
    assert marker.exists(), proved.stderr
    missed = make(
        ".SECONDEXPANSION:\nweird%: $$(shell touch ran)\n\t@true\nall:\n\t@true\n",
        "all",
    )
    assert not marker.exists(), missed.stderr
    proved = make(
        ".SECONDEXPANSION:\n%.o: $$(shell touch ran)\n\t@true\nall:\n\t@true\n", "all",
    )
    assert marker.exists(), proved.stderr
    proved = make(
        ".SECONDEXPANSION:\n%.o: $(shell touch ran)\n\t@true\nall:\n\t@true\n", "all",
    )
    assert marker.exists(), proved.stderr
    (tmp_path / "Makefile").write_text(
        "%.o: $(shell sudo reboot)\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n foo.o", tmp_path) is not None
    assert recipe_block_reason("make foo.o", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "%.o: $(shell rm -rf /)\n\t@true\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make all", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        ".SECONDEXPANSION:\nweird%: $$(shell sudo reboot)\n\t@true\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make all", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        ".SECONDEXPANSION:\n%.o: $$(shell chmod 777 /)\n\t@true\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make all", tmp_path) is not None
    (tmp_path / "foo.o").unlink(missing_ok=True)
    proved = make("%.o:\n\ttouch ran\n", "foo.o")
    assert marker.exists(), proved.stderr
    missed = make("%.o:\n\ttouch ran\n", "-n", "foo.o")
    assert not marker.exists(), missed.stderr
    missed = make("%.o:\n\ttouch ran\nall:\n\t@true\n", "all")
    assert not marker.exists(), missed.stderr
    (tmp_path / "Makefile").write_text("%.o:\n\tsudo reboot\n", encoding="utf-8")
    assert recipe_block_reason("make foo.o", tmp_path) is not None
    assert recipe_block_reason("make -n foo.o", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "%.o:\n\tsudo reboot\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make all", tmp_path) is None
    (tmp_path / "foo.o").unlink(missing_ok=True)


def test_make_conditionals_and_read_directives(tmp_path: Path) -> None:
    """`ifeq` reads only the branch it tests. `vpath`, `load`, and `!=` run while reading.

    A dead branch, including a nested condition, is not expanded. `else ifeq`
    runs only when the earlier branch was false. `make -n`, `-q`, and `-t`
    still expand a condition and a `!=` body.
    """
    marker = tmp_path / "ran"
    other = tmp_path / "other"

    def make(text: str, *args: str) -> subprocess.CompletedProcess[str]:
        marker.unlink(missing_ok=True)
        other.unlink(missing_ok=True)
        (tmp_path / "Makefile").write_text(text, encoding="utf-8")
        return _run_make(tmp_path, " ".join(("make", *args)))

    proved = make("ifeq ($(shell touch ran),no)\nendif\nall:\n\t@true\n", "-n")
    assert marker.exists(), proved.stderr
    proved = make("ifeq (1,1)\nX := $(shell touch ran)\nendif\nall:\n\t@true\n", "-q")
    assert marker.exists(), proved.stderr
    proved = make("ifneq (1,0)\nX := $(shell touch ran)\nendif\nall:\n\t@true\n", "-t")
    assert marker.exists(), proved.stderr
    proved = make("X =\nifdef X\nY := $(shell touch ran)\nendif\nall:\n\t@true\n")
    assert not marker.exists(), proved.stderr
    proved = make("X = $(Y)\nifdef X\nY := $(shell touch ran)\nendif\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make("ifndef MISSING\nX := $(shell touch ran)\nendif\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    missed = make(
        "ifeq (0,1)\nX := $(shell touch ran)\nelse ifeq (1,1)\nY := $(shell touch other)\nendif\n"
        "all:\n\t@true\n"
    )
    assert not marker.exists() and other.exists(), missed.stderr
    missed = make(
        "ifeq (1,1)\nX := $(shell touch ran)\nelse ifeq ($(shell touch other),1)\nendif\n"
        "all:\n\t@true\n"
    )
    assert marker.exists() and not other.exists(), missed.stderr
    missed = make(
        "ifeq (0,1)\nifeq ($(shell touch ran),1)\nendif\nendif\nall:\n\t@true\n"
    )
    assert not marker.exists(), missed.stderr
    missed = make("ifeq (0,1)\ninclude inc.mk\nendif\nall:\n\t@true\n")
    (tmp_path / "inc.mk").write_text("X := $(shell touch ran)\n", encoding="utf-8")
    missed = _run_make(tmp_path, "make")
    assert not marker.exists(), missed.stderr

    proved = make("vpath $(shell touch ran) .\nall:\n\t@true\n", "-n")
    assert marker.exists(), proved.stderr
    proved = make("load $(shell touch ran)\nall:\n\t@true\n", "-n")
    assert marker.exists(), proved.stderr
    proved = make("-load $(shell touch ran)\nall:\n\t@true\n", "-q")
    assert marker.exists(), proved.stderr
    proved = make("undefine $(shell touch ran)\nall:\n\t@true\n", "-t")
    assert marker.exists(), proved.stderr
    missed = make("load = $(shell touch ran)\nall:\n\t@true\n", "-n")
    assert not marker.exists(), missed.stderr
    missed = make("vpath = $(shell touch ran)\nall:\n\t@true\n", "-n")
    assert not marker.exists(), missed.stderr
    missed = make("undefine = $(shell touch ran)\nall:\n\t@true\n", "-n")
    assert not marker.exists(), missed.stderr
    proved = make("override define X :=\n$(shell touch ran)\nendef\nall:\n\t@true\n", "-n")
    assert marker.exists(), proved.stderr
    proved = make("export define X :=\n$(shell touch ran)\nendef\nall:\n\t@true\n", "-n")
    assert marker.exists(), proved.stderr
    proved = make("define X !=\ntouch ran\nendef\nall:\n\t@true\n", "-n")
    assert marker.exists(), proved.stderr
    proved = make("override define X !=\ntouch ran\nendef\nall:\n\t@true\n", "-q")
    assert marker.exists(), proved.stderr
    missed = make(
        "ifeq (0,1)\ndefine X !=\ntouch ran\nendef\nendif\nall:\n\t@true\n", "-n",
    )
    assert not marker.exists(), missed.stderr
    missed = make(
        "export define X =\n$(shell touch ran)\nendef\nall:\n\t@true\n", "-n",
    )
    assert not marker.exists(), missed.stderr

    (tmp_path / "Makefile").write_text(
        "ifeq ($(shell sudo reboot),no)\nendif\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "ifeq (0,1)\nX := $(shell sudo reboot)\nendif\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "ifeq (0,1)\nelse ifeq ($(shell rm -rf /),1)\nendif\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -q", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "ifeq (1,1)\nelse ifeq ($(shell chmod 777 /),1)\nendif\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "ifeq (0,1)\nifeq ($(shell sudo reboot),1)\nendif\nendif\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "vpath $(shell sudo reboot) .\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "load $(shell rm -rf /)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -t", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "-load $(shell chmod 777 /)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "undefine $(shell sudo reboot)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -q", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "load = $(shell sudo reboot)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "vpath = $(shell rm -rf /)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "override define X :=\n$(shell sudo reboot)\nendef\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "export define X :=\n$(shell rm -rf /)\nendef\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "define X !=\nsudo reboot\nendef\nall:\n\t@true\n", encoding="utf-8",
    )
    reason = recipe_block_reason("make -n", tmp_path)
    assert reason is not None and "读取" in reason
    (tmp_path / "Makefile").write_text(
        "ifeq (0,1)\ndefine X !=\nsudo reboot\nendef\nendif\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "export define X =\n$(shell sudo reboot)\nendef\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is None
    result = execute_shell_command("make -n", work_dir=tmp_path, timeout=5)
    assert result.exit_code != 126
    (tmp_path / "Makefile").write_text(
        "define X !=\nsudo reboot\nendef\nall:\n\t@true\n", encoding="utf-8",
    )
    result = execute_shell_command("make -n", work_dir=tmp_path, timeout=5)
    assert result.exit_code == 126
    assert "安全拦截" in result.stderr
    assert not marker.exists()


def test_make_exports_shell_when_a_recipe_starts(tmp_path: Path) -> None:
    """An exported recursive `$(shell)` runs when a recipe starts, not under `-n`.

    A bare `export`, `.EXPORT_ALL_VARIABLES`, and `make 'X=$(shell ...)'` do
    the same. `unexport` and a current target do not. A `+` line still starts
    under `make -n`. An up-to-date `+` line does not.
    """
    marker = tmp_path / "ran"

    def make(text: str, *args: str) -> subprocess.CompletedProcess[str]:
        marker.unlink(missing_ok=True)
        (tmp_path / "Makefile").write_text(text, encoding="utf-8")
        return _run_make(tmp_path, " ".join(("make", *args)))

    proved = make("export X = $(shell touch ran)\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    missed = make("export X = $(shell touch ran)\nall:\n\t@true\n", "-n")
    assert not marker.exists(), missed.stderr
    missed = make("export X = $(shell touch ran)\nall:\n\t@true\n", "-q")
    assert not marker.exists(), missed.stderr
    missed = make("export X = $(shell touch ran)\nall:\n\t@true\n", "-t")
    assert not marker.exists(), missed.stderr
    (tmp_path / "all").write_text("current\n", encoding="utf-8")
    missed = make("export X = $(shell touch ran)\nall:\n\t@true\n")
    assert not marker.exists(), missed.stderr
    (tmp_path / "all").unlink()
    proved = make(".PHONY: all\nexport X = $(shell touch ran)\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    missed = make("export X = $(shell touch ran)\nunexport X\nall:\n\t@true\n")
    assert not marker.exists(), missed.stderr
    missed = make(
        "export X = echo ok\nY = $(shell touch ran)\nall:\n\t@true\n"
    )
    assert not marker.exists(), missed.stderr
    proved = make("X = $(shell touch ran)\nexport\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make(".EXPORT_ALL_VARIABLES:\nX = $(shell touch ran)\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    proved = make(
        ".EXPORT_ALL_VARIABLES:\nexport private X = $(shell touch ran)\nall:\n\t@true\n"
    )
    # GNU make 4.3 exports `private`, including `export private`. Make 4.4 does not.
    exports_private = _export_all_includes_private()
    if exports_private:
        assert marker.exists(), proved.stderr
    else:
        assert not marker.exists(), proved.stderr
    proved = make(
        ".EXPORT_ALL_VARIABLES:\nprivate X = $(shell touch ran)\nall:\n\t@true\n"
    )
    if exports_private:
        assert marker.exists(), proved.stderr
    else:
        assert not marker.exists(), proved.stderr
    proved = make("export X = $(Y)\nY = $(shell touch ran)\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    missed = make("export X = $(Y)\nY = $(shell touch ran)\nall:\n\t@true\n", "-n")
    assert not marker.exists(), missed.stderr
    proved = make("all: export X = $(shell touch ran)\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    missed = make("all: export X = $(shell touch ran)\nall:\n\t@true\n", "X=hello")
    assert not marker.exists(), missed.stderr
    proved = make("export X = $(shell touch ran)\nall:\n\t+@true\n", "-n")
    assert marker.exists(), proved.stderr
    (tmp_path / "all").write_text("current\n", encoding="utf-8")
    missed = make("export X = $(shell touch ran)\nall:\n\t+@true\n", "-n")
    assert not marker.exists(), missed.stderr
    (tmp_path / "all").unlink()
    missed = make("export X = $(shell touch ran)\nall:\n")
    assert not marker.exists(), missed.stderr
    (tmp_path / "inc.mk").write_text(
        "export X = $(shell touch ran)\n", encoding="utf-8",
    )
    proved = make("include inc.mk\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    (tmp_path / "foo.c").write_text("int foo;\n", encoding="utf-8")
    proved = make("export X = $(shell touch ran)\n", "foo.o")
    assert marker.exists(), proved.stderr
    missed = make("export X = $(shell touch ran)\n", "-n", "foo.o")
    assert not marker.exists(), missed.stderr
    proved = make(".ONESHELL:\nexport X = $(shell touch ran)\nall:\n\t@true\n")
    assert marker.exists(), proved.stderr
    missed = make("all:\n\t@true\n", "'X+=$(shell touch ran)'", "-n")
    assert not marker.exists(), missed.stderr
    proved = make("all:\n\t@true\n", "'X+=$(shell touch ran)'")
    assert marker.exists(), proved.stderr

    (tmp_path / "Makefile").write_text(
        "export X = $(shell sudo reboot)\nall:\n\t@true\n", encoding="utf-8",
    )
    reason = recipe_block_reason("make", tmp_path)
    assert reason is not None and "导出" in reason
    assert recipe_block_reason("make -n", tmp_path) is None
    assert recipe_block_reason("make -q", tmp_path) is None
    assert recipe_block_reason("make -t", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "export X = $(shell sudo reboot)\nunexport X\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "export X = echo ok\nY = $(shell rm -rf /)\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "X = $(shell chmod 777 /)\nexport\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        ".EXPORT_ALL_VARIABLES:\nprivate X = $(shell sudo reboot)\nall:\n\t@true\n",
        encoding="utf-8",
    )
    if _export_all_includes_private():
        assert recipe_block_reason("make", tmp_path) is not None
    else:
        assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        ".EXPORT_ALL_VARIABLES:\nexport private X = $(shell sudo reboot)\nall:\n\t@true\n",
        encoding="utf-8",
    )
    if _export_all_includes_private():
        assert recipe_block_reason("make", tmp_path) is not None
    else:
        assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "export X = $(Y)\nY = $(shell sudo reboot)\nall:\n\t@true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is not None
    assert recipe_block_reason("make -n", tmp_path) is None
    (tmp_path / "Makefile").write_text(
        "all: export X = $(shell sudo reboot)\nall:\n\t@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make X=hello", tmp_path) is None
    assert recipe_block_reason("make 'X=$(shell sudo reboot)'", tmp_path) is not None
    (tmp_path / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
    assert recipe_block_reason("make -n 'X=$(shell sudo reboot)'", tmp_path) is None
    assert recipe_block_reason("make 'X+=$(shell rm -rf /)'", tmp_path) is not None
    (tmp_path / "Makefile").write_text(
        "export X = $(shell sudo reboot)\nall:\n\t+@true\n", encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is not None
    (tmp_path / "all").write_text("current\n", encoding="utf-8")
    assert recipe_block_reason("make -n", tmp_path) is None
    (tmp_path / "all").unlink()
    (tmp_path / "Makefile").write_text(
        "export X = $(shell chmod 777 /)\nall:\n", encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    (tmp_path / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    result = execute_shell_command(
        "make 'X=$(shell sudo reboot)'", work_dir=tmp_path, timeout=5,
    )
    assert result.exit_code == 126
    assert not marker.exists()
    (tmp_path / "Makefile").write_text(
        "export X = $(shell sudo reboot)\nall:\n\t@true\n", encoding="utf-8",
    )
    result = execute_shell_command("make", work_dir=tmp_path, timeout=5)
    assert result.exit_code == 126
    assert "安全拦截" in result.stderr
    assert not marker.exists()

