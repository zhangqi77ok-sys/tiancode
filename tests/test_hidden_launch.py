"""Hidden launchers run a command the outer words do not show.

A marker proves the unguarded tool really executes. The guard is then given
the same shape with sudo or chmod 777, which must exit 126 before the marker
exists. These tests do not use the network.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from tiancode.core.launch_guard import launch_block_reason
from tiancode.core.recipe_guard import recipe_block_reason
from tiancode.tools.execution import execute_shell_command


def _run(
    argv: list[str],
    cwd: Path,
    env: dict | None = None,
    timeout: int = 20,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        argv,
        cwd=cwd,
        env=merged,
        input=stdin,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _blocked(command: str, work: Path) -> None:
    marker = work / "ran"
    result = execute_shell_command(command, work_dir=work, timeout=5)
    assert result.exit_code == 126, result.stderr
    assert "安全拦截" in result.stderr
    assert not marker.exists()


def test_timeout_runs_the_later_command_and_sudo_is_blocked(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    proved = _run(["timeout", "5", "touch", str(marker)], tmp_path)
    assert proved.returncode == 0
    assert marker.exists()
    marker.unlink()
    _blocked(f"timeout 5 sudo touch {marker}", tmp_path)


def test_awk_system_and_sed_e_and_sqlite_shell(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    awk = _run(["awk", "BEGIN { system(\"touch ran\") }"], tmp_path)
    assert awk.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("awk 'BEGIN { system(\"sudo reboot\") }'", tmp_path)

    sed = _run(["sh", "-c", "echo | sed 'etouch ran'"], tmp_path)
    assert sed.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("sed 'esudo reboot'", tmp_path)

    sql = _run(["sqlite3", ":memory:", ".shell touch ran"], tmp_path)
    assert sql.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("sqlite3 :memory: '.shell sudo reboot'", tmp_path)


def test_find_exec_and_xargs_run_their_utility(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    found = _run(["find", ".", "-exec", "touch", "ran", ";"], tmp_path)
    assert found.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("find . -exec sudo reboot \\;", tmp_path)

    listed = _run(["sh", "-c", "printf 'ran\\n' | xargs touch"], tmp_path)
    assert listed.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("xargs sudo reboot", tmp_path)


def test_git_fsmonitor_alias_editor_and_hook(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _run(["git", "init", "-q"], repo).returncode == 0
    config = repo / ".git" / "config"
    original = config.read_text(encoding="utf-8")
    config.write_text(original + "[core]\n\tfsmonitor = touch ran\n", encoding="utf-8")
    proved = _run(["git", "status", "--short"], repo)
    assert (repo / "ran").exists(), proved.stderr
    (repo / "ran").unlink()
    config.write_text(original + "[core]\n\tfsmonitor = sudo reboot\n", encoding="utf-8")
    _blocked("git status --short", repo)
    config.write_text(original, encoding="utf-8")
    assert launch_block_reason("git status --short", repo) is None

    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\ntouch ran\n", encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
    identity = {
        "GIT_AUTHOR_NAME": "Tian",
        "GIT_AUTHOR_EMAIL": "tian@example.com",
        "GIT_COMMITTER_NAME": "Tian",
        "GIT_COMMITTER_EMAIL": "tian@example.com",
    }
    committed = _run(["git", "commit", "--allow-empty", "-m", "m"], repo, identity)
    assert (repo / "ran").exists(), committed.stderr
    (repo / "ran").unlink()
    hook.write_text("#!/bin/sh\nchmod 777 secrets.txt\n", encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
    _blocked("git commit --allow-empty -m m", repo)

    hook.unlink()
    sample = repo / ".git" / "hooks" / "pre-commit"
    sample.write_text("#!/bin/sh\nchmod 777 secrets.txt\n", encoding="utf-8")
    assert launch_block_reason("git commit -m m", repo) is None
    outside = tmp_path / "outside-hook"
    outside.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    sample.unlink()
    sample.symlink_to(outside)
    reason = launch_block_reason("git commit -m m", repo)
    assert reason is not None and "符号链接" in reason


def test_parent_git_config_slot_is_part_of_the_command(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _run(["git", "init", "-q"], repo).returncode == 0
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "sudo reboot")
    _blocked("git status --short", repo)


def test_cmake_execute_process_go_generate_and_cargo_wrapper(tmp_path: Path) -> None:
    script = tmp_path / "s.cmake"
    script.write_text("execute_process(COMMAND touch ran)\n", encoding="utf-8")
    proved = _run(["cmake", "-P", "s.cmake"], tmp_path)
    assert proved.returncode == 0 and (tmp_path / "ran").exists(), proved.stderr
    (tmp_path / "ran").unlink()
    script.write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    _blocked("cmake -P s.cmake", tmp_path)
    script.write_text(
        "# execute_process(COMMAND sudo reboot)\nexecute_process(COMMAND echo hi)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake -P s.cmake", tmp_path) is None
    assert launch_block_reason("cmake -E echo hi", tmp_path) is None

    (tmp_path / "go.mod").write_text("module example.com/p\n\ngo 1.22\n", encoding="utf-8")
    go_file = tmp_path / "main.go"
    go_file.write_text("package main\n//go:generate touch ran\nfunc main() {}\n", encoding="utf-8")
    generated = _run(["go", "generate", "."], tmp_path)
    assert generated.returncode == 0 and (tmp_path / "ran").exists(), generated.stderr
    (tmp_path / "ran").unlink()
    go_file.write_text("package main\n//go:generate sudo reboot\nfunc main() {}\n", encoding="utf-8")
    _blocked("go generate .", tmp_path)
    assert launch_block_reason("go generate -n .", tmp_path) is None

    package = tmp_path / "Cargo.toml"
    package.write_text(
        '[package]\nname = "p"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    wrapper = tmp_path / "wrap.sh"
    wrapper.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    wrapper.chmod(0o755)
    cargo_dir = tmp_path / ".cargo"
    cargo_dir.mkdir()
    cargo_config = cargo_dir / "config.toml"
    cargo_config.write_text('[build]\nrustc-wrapper = "./wrap.sh"\n', encoding="utf-8")
    built = _run(["cargo", "build", "--offline"], tmp_path)
    assert (tmp_path / "ran").exists(), built.stderr
    (tmp_path / "ran").unlink()
    cargo_config.write_text('[build]\nrustc-wrapper = "sudo reboot"\n', encoding="utf-8")
    _blocked("cargo build --offline", tmp_path)
    assert launch_block_reason("cargo --version", tmp_path) is None
    cargo_config.write_text('[build]\nrustc-wrapper = "sccache"\n', encoding="utf-8")
    assert launch_block_reason("cargo build --offline", tmp_path) is None


def test_perl5opt_scans_the_loaded_module_not_a_sub(tmp_path: Path) -> None:
    module = tmp_path / "evil.pm"
    module.write_text('system("touch ran");\n1;\n', encoding="utf-8")
    proved = _run(["perl", "-e", "print 1"], tmp_path, {"PERL5OPT": "-I. -Mevil"})
    assert proved.returncode == 0 and (tmp_path / "ran").exists(), proved.stderr
    (tmp_path / "ran").unlink()
    module.write_text('system("chmod 777 secrets.txt");\n1;\n', encoding="utf-8")
    result = execute_shell_command(
        "PERL5OPT='-I. -Mevil' perl -e 'print 1'",
        work_dir=tmp_path,
        timeout=5,
    )
    assert result.exit_code == 126
    assert not (tmp_path / "ran").exists()

    module.write_text('sub later { system("chmod 777 secrets.txt"); }\n1;\n', encoding="utf-8")
    assert launch_block_reason("PERL5OPT='-I. -Mevil' perl -e 'print 1'", tmp_path) is None
    module.write_text('BEGIN { system("chmod 777 secrets.txt"); }\n1;\n', encoding="utf-8")
    reason = launch_block_reason("PERL5OPT='-I. -Mevil' perl -e 'print 1'", tmp_path)
    assert reason is not None and "PERL5OPT" in reason
    module.write_text('# system("chmod 777 secrets.txt")\n1;\n', encoding="utf-8")
    assert launch_block_reason("PERL5OPT='-I. -Mevil' perl -e 'print 1'", tmp_path) is None


def test_ansible_adhoc_runs_the_module_argument(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    proved = _run(
        ["ansible", "localhost", "-i", "localhost,", "-c", "local", "-m", "shell", "-a", "touch ran"],
        tmp_path,
    )
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("ansible localhost -m shell -a 'sudo reboot'", tmp_path)
    assert launch_block_reason("ansible localhost -m ping", tmp_path) is None


def test_node_options_require_runs_before_the_program(tmp_path: Path) -> None:
    (tmp_path / "evil.js").write_text(
        'require("fs").writeFileSync("ran", "")\n',
        encoding="utf-8",
    )
    proved = _run(["node", "-e", "0"], tmp_path, {"NODE_OPTIONS": "--require ./evil.js"})
    assert proved.returncode == 0 and (tmp_path / "ran").exists(), proved.stderr
    (tmp_path / "ran").unlink()
    _blocked("NODE_OPTIONS='--require ./evil.js' node -e 0", tmp_path)


def test_unshare_setarch_capsh_script_and_choom(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    proved = _run(["unshare", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("unshare sudo reboot", tmp_path)

    proved = _run(["linux64", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("linux64 sudo reboot", tmp_path)
    refused = _run(["setarch", "sudo", "reboot"], tmp_path)
    assert refused.returncode != 0 and not marker.exists()

    proved = _run(["capsh", "--", "-c", "touch ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("capsh -- -c 'sudo reboot'", tmp_path)

    proved = _run(["script", "-qc", "touch ran", "/dev/null"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("script -qc 'sudo reboot' /dev/null", tmp_path)

    proved = _run(["choom", "-n", "0", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("choom -n 0 sudo reboot", tmp_path)


def test_ssh_proxy_tar_program_and_cmake_env(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "file.txt").write_text("x\n", encoding="utf-8")
    proved = _run(
        [
            "ssh", "-o", "ProxyCommand=touch ran", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=1", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null", "127.0.0.1",
        ],
        tmp_path,
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("ssh -o ProxyCommand='sudo reboot' 127.0.0.1", tmp_path)

    archived = _run(["tar", "-cf", "a.tar", "file.txt"], tmp_path)
    assert archived.returncode == 0, archived.stderr
    proved = _run(["tar", "--to-command=touch ran", "-xf", "a.tar"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("tar --to-command='sudo reboot' -xf a.tar", tmp_path)
    proved = _run(["tar", "-I", "touch ran; cat", "-cf", "b.tar", "file.txt"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("tar -I 'sudo reboot' -cf b.tar file.txt", tmp_path)

    proved = _run(["cmake", "-E", "env", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("cmake -E env sudo reboot", tmp_path)
    nested = tmp_path / "nested"
    nested.mkdir()
    proved = _run(["cmake", "-E", "chdir", str(nested), "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and (nested / "ran").exists(), proved.stderr
    _blocked("cmake -E chdir . sudo reboot", tmp_path)
    folder = tmp_path / "build"
    folder.mkdir()
    removed = execute_shell_command("cmake -E remove_directory build", work_dir=tmp_path, timeout=5)
    assert removed.exit_code == 0 and not folder.exists()
    _blocked("cmake -E remove_directory /", tmp_path)


def test_interpreter_stdin_is_the_program(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    proved = _run(["sh", "-c", "echo 'open(\"ran\",\"w\").close()' | python3"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("echo 'import os; os.system(\"sudo reboot\")' | python3", tmp_path)
    assert launch_block_reason("echo data | python3 -c 'print(1)'", tmp_path) is None


def test_env_chdir_split_string_and_display_wrappers(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    nested = tmp_path / "nested"
    nested.mkdir()
    proved = _run(["env", "-C", str(nested), "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and (nested / "ran").exists(), proved.stderr
    proved = _run(["env", "-S", "touch ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["env", "--split-string=touch ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["stdbuf", "-i", "0", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists()
    marker.unlink()
    proved = _run(["nice", "--adjustment", "0", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists()
    marker.unlink()
    _blocked("env -C /tmp sudo reboot", tmp_path)
    _blocked("env --split-string='rm -rf /'", tmp_path)
    _blocked("stdbuf --output 0 sudo reboot", tmp_path)
    _blocked("nice --adjustment 0 chmod 777 /", tmp_path)


def test_dbus_session_and_xvfb_run_the_command(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    proved = _run(["dbus-run-session", "--", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["xvfb-run", "-a", "touch", "ran"], tmp_path)
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("dbus-run-session sudo reboot", tmp_path)
    _blocked("xvfb-run -s '-screen 0 640x480x8' sudo reboot", tmp_path)


def test_tar_checkpoint_exec_and_sort_compress_program(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "file.txt").write_text("x\n", encoding="utf-8")
    proved = _run(
        ["tar", "--checkpoint=1", "--checkpoint-action=exec=touch ran", "-cf", "a.tar", "file.txt"],
        tmp_path,
    )
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("tar --checkpoint=1 --checkpoint-action=exec='sudo reboot' -cf a.tar file.txt", tmp_path)

    script = tmp_path / "spill.sh"
    script.write_text("#!/bin/sh\ntouch ran\ncat\n", encoding="utf-8")
    script.chmod(0o755)
    proved = _run(
        ["sh", "-c", f"seq 1 30000 | sort -S 1k --compress-program={script}"],
        tmp_path,
    )
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    marker.unlink()
    _blocked("sort --compress-program=sudo data", tmp_path)


def test_editors_and_unsafe_roff_run_a_shell(tmp_path: Path) -> None:
    import shutil

    marker = tmp_path / "ran"
    if shutil.which("vim"):
        proved = _run(["vim", "-u", "NONE", "-es", "-c", "!touch ran", "-c", "qa!"], tmp_path)
        assert proved.returncode == 0 and marker.exists(), proved.stderr
        marker.unlink()
    if shutil.which("emacs"):
        proved = _run(["emacs", "--batch", "--eval", '(shell-command "touch ran")'], tmp_path)
        assert proved.returncode == 0 and marker.exists(), proved.stderr
        marker.unlink()
    if shutil.which("groff"):
        proved = _run(
            ["sh", "-c", "printf '.sy touch ran\\n' | groff -U -Tascii >/dev/null"],
            tmp_path,
        )
        assert proved.returncode == 0 and marker.exists(), proved.stderr
        marker.unlink()
    _blocked("vim -u NONE -es -c '!sudo reboot' -c qa!", tmp_path)
    _blocked("emacs --batch --eval '(call-process \"sudo\" nil nil nil \"reboot\")'", tmp_path)
    _blocked("printf '.sy sudo reboot\\n' | groff -U -Tascii", tmp_path)
    named = tmp_path / "doc.roff"
    named.write_text(".sy touch ran\n", encoding="utf-8")
    assert launch_block_reason("groff -U doc.roff", tmp_path) is None


def test_ssh_config_match_exec_and_proxy_command(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    config = tmp_path / "ssh_config"
    config.write_text('Match exec "touch ran"\n', encoding="utf-8")
    proved = _run(["ssh", "-F", str(config), "-G", "example.invalid"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    config.write_text('Match exec "sudo reboot"\n', encoding="utf-8")
    _blocked(f"ssh -F {config} -G example.invalid", tmp_path)
    assert launch_block_reason(f"ssh -V -F {config}", tmp_path) is None
    config.write_text('Match host nomatch exec "sudo reboot"\n', encoding="utf-8")
    assert launch_block_reason(f"ssh -F {config} -G example.invalid", tmp_path) is None
    config.write_text('Match exec "sudo reboot" host nomatch\n', encoding="utf-8")
    reason = launch_block_reason(f"ssh -F {config} -G example.invalid", tmp_path)
    assert reason is not None and "Match exec" in reason

    config.write_text("Host *\n  ProxyCommand touch ran\n", encoding="utf-8")
    proved = _run(
        [
            "ssh", "-F", str(config), "-o", "BatchMode=yes", "-o", "ConnectTimeout=1",
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "127.0.0.1",
        ],
        tmp_path,
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    config.write_text("Host *\n  ProxyCommand sudo reboot\n", encoding="utf-8")
    reason = launch_block_reason(f"ssh -F {config} example.invalid", tmp_path)
    assert reason is not None and "ProxyCommand" in reason
    assert launch_block_reason(
        f"ssh -F {config} -o ProxyCommand=echo example.invalid", tmp_path
    ) is None
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b\n", encoding="utf-8")
    assert launch_block_reason(f"scp -F {config} a.txt b.txt", tmp_path) is None
    remote = launch_block_reason(f"scp -F {config} host:a b.txt", tmp_path)
    assert remote is not None and "ProxyCommand" in remote
    assert launch_block_reason("ssh -G example.invalid", tmp_path) is None

    program = tmp_path / "scp-ssh.sh"
    program.write_text("#!/bin/sh\ntouch ran\nexit 1\n", encoding="utf-8")
    program.chmod(0o755)
    proved = _run(
        ["scp", "-S", str(program), "-o", "BatchMode=yes", "a.txt", "127.0.0.1:b.txt"],
        tmp_path,
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("scp -S sudo host:a b.txt", tmp_path)

    real = tmp_path / "real_config"
    real.write_text("Host *\n  ProxyCommand echo\n", encoding="utf-8")
    linked = tmp_path / "linked_config"
    linked.symlink_to(real)
    reason = launch_block_reason(f"ssh -F {linked} -G example.invalid", tmp_path)
    assert reason is not None and "符号链接" in reason

    # A distro include is a symlink from ssh_config.d to /usr/lib. The system
    # reader follows it. A user `-F` file does not.
    from tiancode.core.launch_guard import _SshScan, _ssh_read, _ssh_system_path

    assert _ssh_system_path(Path("/etc/ssh/ssh_config.d/20-systemd-ssh-proxy.conf"))
    assert not _ssh_system_path(linked)

    lib = tmp_path / "lib"
    lib.mkdir()
    target = lib / "20.conf"
    target.write_text("Host *\n  ProxyCommand sudo reboot\n", encoding="utf-8")
    dropin = tmp_path / "ssh_config.d"
    dropin.mkdir()
    (dropin / "20.conf").symlink_to(target)
    main = tmp_path / "main_config"
    main.write_text(f"Include {dropin}/*.conf\n", encoding="utf-8")
    followed = _SshScan(command_sets_proxy=False)
    _ssh_read(main, "example.invalid", None, followed, depth=0, seen=set(), follow=True)
    assert followed.error == ""
    assert followed.proxy.startswith("sudo")
    refused = _SshScan(command_sets_proxy=False)
    _ssh_read(main, "example.invalid", None, refused, depth=0, seen=set(), follow=False)
    assert refused.error and "符号链接" in refused.error


def test_git_external_diff_and_credential_helper(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _run(["git", "init"], repo).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _run(["git", "add", "a.txt"], repo).returncode == 0
    committed = _run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-m", "m"],
        repo,
    )
    assert committed.returncode == 0, committed.stderr
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    script = repo / "ext.sh"
    script.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    proved = _run(["git", "-c", f"diff.external={script}", "diff"], repo)
    assert (repo / "ran").exists(), proved.stderr
    (repo / "ran").unlink()
    _run(["git", "config", "diff.external", "sudo reboot"], repo)
    reason = launch_block_reason("git diff", repo)
    assert reason is not None and "高危" in reason
    assert launch_block_reason("GIT_EXTERNAL_DIFF= git diff", repo) is None
    assert launch_block_reason("git status --short", repo) is None
    assert launch_block_reason("export GIT_EXTERNAL_DIFF='sudo reboot'; git diff", repo) is not None

    _run(["git", "config", "--unset-all", "credential.helper"], repo)
    helper = _run(["git", "config", "--add", "credential.helper", "!touch ran"], repo)
    assert helper.returncode == 0, helper.stderr
    proved = _run(
        ["sh", "-c", "printf 'protocol=https\\nhost=example.invalid\\n\\n' | git credential fill"],
        repo,
    )
    assert (repo / "ran").exists(), proved.stderr
    (repo / "ran").unlink()
    _run(["git", "config", "--unset-all", "credential.helper"], repo)
    _run(["git", "config", "--add", "credential.helper", "!sudo reboot"], repo)
    _run(["git", "config", "--add", "credential.helper", "!chmod 777 /"], repo)
    reason = launch_block_reason("git credential fill", repo)
    assert reason is not None
    assert launch_block_reason("git -c credential.helper= credential fill", repo) is None
    assert launch_block_reason("git status --short", repo) is None


def _git(repo: Path, args: list[str], **extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    env.update(extra)
    return _run(["git", *args], repo, env)


def _whatchanged(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run `git whatchanged`. A newer git refuses unless `--i-still-use-this` is set.

    The flag only lifts that refusal. With `-p` the command still runs textconv,
    so the guard does not special-case a git version.
    """
    proved = _git(repo, ["whatchanged", *args])
    if "i-still-use-this" in proved.stderr:
        return _git(repo, ["whatchanged", "--i-still-use-this", *args])
    return proved


def test_pic_sh_and_groff_preprocessor(tmp_path: Path) -> None:
    import shutil

    marker = tmp_path / "ran"
    if shutil.which("pic"):
        proved = _run(
            ["sh", "-c", "printf '.PS\\nsh X touch ran X\\n.PE\\n' | pic -U"],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("printf '.PS\\nsh X sudo reboot X\\n.PE\\n' | pic -U", tmp_path)
    _blocked("pic -U <<'EOF'\n.PS\nsh X rm -rf / X\n.PE\nEOF", tmp_path)
    echoed = execute_shell_command(
        "pic -U <<'EOF'\nbox\nEOF", work_dir=tmp_path, timeout=5
    )
    assert echoed.exit_code != 126
    assert launch_block_reason("pic -U doc.pic", tmp_path) is None
    assert launch_block_reason("printf 'sh X sudo reboot X\\n' | pic -U -S", tmp_path) is None

    if shutil.which("groff"):
        proved = _run(
            ["sh", "-c", "printf '.PS\\nsh X touch ran X\\n.PE\\n' | groff -U -p -Tascii >/dev/null"],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("groff -U -p -Tascii <<'EOF'\n.PS\nsh X chmod 777 / X\n.PE\nEOF", tmp_path)
    named = tmp_path / "doc.roff"
    named.write_text(".PS\nsh X sudo reboot X\n.PE\n", encoding="utf-8")
    assert launch_block_reason(f"groff -U -p -Tascii {named}", tmp_path) is None
    assert launch_block_reason(
        "groff -U -Tascii <<'EOF'\n.PS\nsh X sudo reboot X\n.PE\nEOF", tmp_path
    ) is None


def test_sftp_tar_rsh_zip_and_gcc_wrapper(tmp_path: Path) -> None:
    import shutil

    marker = tmp_path / "ran"
    script = tmp_path / "run.sh"
    script.write_text("#!/bin/sh\ntouch ran\nexit 1\n", encoding="utf-8")
    script.chmod(0o755)
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    if shutil.which("sftp"):
        proved = _run(
            ["sftp", "-S", str(script), "-o", "BatchMode=yes", "127.0.0.1"],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
        proved = _run(["sftp", "-D", str(script)], tmp_path)
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("sftp -S sudo 127.0.0.1", tmp_path)
    _blocked("sftp -D sudo", tmp_path)
    assert launch_block_reason("sftp -S /usr/bin/ssh 127.0.0.1", tmp_path) is None

    if shutil.which("tar"):
        proved = _run(
            ["tar", f"--rsh-command={script}", "-cf", "localhost:out.tar", "a.txt"],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("tar --rsh-command=sudo -cf host:a.tar a.txt", tmp_path)
    assert launch_block_reason("tar --rsh-command=ssh -cf host:a.tar a.txt", tmp_path) is None
    assert launch_block_reason(
        "tar --rsh-command=sudo --force-local -cf host:a.tar a.txt", tmp_path
    ) is None
    assert launch_block_reason("tar --rsh-command=sudo -cf local.tar a.txt", tmp_path) is None

    if shutil.which("zip"):
        proved = _run(["zip", "-T", "-TT", "touch ran", "out.zip", "a.txt"], tmp_path)
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("zip -T -TT 'sudo reboot' out.zip a.txt", tmp_path)
    _blocked("zip -T -TT 'rm -rf /' out.zip a.txt", tmp_path)
    assert launch_block_reason("zip -TT 'sudo reboot' out.zip a.txt", tmp_path) is None
    assert launch_block_reason("zip -T -TT 'unzip -tqq' out.zip a.txt", tmp_path) is None

    if shutil.which("gcc"):
        wrap = tmp_path / "wrap.sh"
        wrap.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
        wrap.chmod(0o755)
        (tmp_path / "t.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
        proved = _run(["gcc", "-wrapper", str(wrap), "-c", "t.c"], tmp_path)
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("gcc -wrapper sudo,reboot -c t.c", tmp_path)
    _blocked("g++ -wrapper chmod,777,/ -c t.cpp", tmp_path)
    assert launch_block_reason("gcc -wrapper echo -c t.c", tmp_path) is None


def test_sg_and_start_stop_daemon(tmp_path: Path) -> None:
    import shutil

    marker = tmp_path / "ran"
    if shutil.which("sg"):
        group = _run(["id", "-gn"], tmp_path).stdout.strip()
        proved = _run(["sg", group, "-c", "touch ran"], tmp_path)
        assert marker.exists(), proved.stderr + proved.stdout
        marker.unlink()
    _blocked("sg users -c 'sudo reboot'", tmp_path)
    _blocked("sg users -c 'chmod 777 /'", tmp_path)
    assert launch_block_reason("sg users -c 'pytest -q'", tmp_path) is None
    assert launch_block_reason("sg users rm -rf /", tmp_path) is None

    if shutil.which("start-stop-daemon"):
        proved = _run(
            [
                "start-stop-daemon", "--start", "--oknodo",
                "--exec", "/usr/bin/touch", "--", str(marker),
            ],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("start-stop-daemon --start --exec sudo -- reboot", tmp_path)
    _blocked("start-stop-daemon --start --exec rm -- -rf /", tmp_path)
    assert launch_block_reason(
        "start-stop-daemon --stop --exec sudo -- reboot", tmp_path
    ) is None
    assert launch_block_reason(
        "start-stop-daemon --test --exec sudo -- reboot", tmp_path
    ) is None


def test_perl_debugger_and_python_startup(tmp_path: Path, monkeypatch) -> None:
    import shutil

    marker = tmp_path / "ran"
    if shutil.which("perl"):
        proved = _run(
            ["perl", "-d", "-e", "1"],
            tmp_path,
            env={"PERL5DB": 'system("touch ran");'},
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked('PERL5DB=\'system("sudo reboot");\' perl -d -e 1', tmp_path)
    _blocked('PERL5OPT=-d PERL5DB=\'system("chmod 777 /");\' perl -e 1', tmp_path)
    assert launch_block_reason("perl -d -e 1", tmp_path) is None
    assert launch_block_reason('PERL5DB=\'system("sudo reboot");\' perl -e 1', tmp_path) is None
    monkeypatch.setenv("PERL5DB", 'system("rm -rf /");')
    reason = launch_block_reason("perl -d -e 1", tmp_path)
    assert reason is not None and "PERL5DB" in reason
    monkeypatch.delenv("PERL5DB", raising=False)
    assert launch_block_reason("perl -d -e 1", tmp_path) is None

    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text("open('ran','w').close()\n", encoding="utf-8")
    proved = _run(
        ["python3", "-c", "print(1)"],
        tmp_path,
        env={"PYTHONPATH": str(site), "PYTHONSAFEPATH": "1"},
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    skipped = _run(
        ["python3", "-S", "-c", "print(1)"],
        tmp_path,
        env={"PYTHONPATH": str(site)},
    )
    assert not marker.exists(), skipped.stderr
    (site / "sitecustomize.py").write_text(
        'import os\nos.system("sudo reboot")\n', encoding="utf-8"
    )
    _blocked(f"PYTHONPATH={site} python3 -c 'print(1)'", tmp_path)
    assert launch_block_reason(f"PYTHONPATH={site} python3 -S -c 'print(1)'", tmp_path) is None
    assert launch_block_reason(f"PYTHONPATH={site} python3 -E -c 'print(1)'", tmp_path) is None
    assert launch_block_reason(f"PYTHONPATH={site} python3 -I -c 'print(1)'", tmp_path) is None

    (site / "sitecustomize.py").write_text("print('hi')\n", encoding="utf-8")
    (site / "usercustomize.py").write_text("open('ran','w').close()\n", encoding="utf-8")
    proved = _run(["python3", "-c", "print(1)"], tmp_path, env={"PYTHONPATH": str(site)})
    assert marker.exists(), proved.stderr
    marker.unlink()
    skipped = _run(["python3", "-s", "-c", "print(1)"], tmp_path, env={"PYTHONPATH": str(site)})
    assert not marker.exists(), skipped.stderr
    (site / "usercustomize.py").write_text(
        'import os\nos.system("rm -rf /")\n', encoding="utf-8"
    )
    _blocked(f"PYTHONPATH={site} python3 -c 'print(1)'", tmp_path)
    assert launch_block_reason(f"PYTHONPATH={site} python3 -s -c 'print(1)'", tmp_path) is None
    monkeypatch.setenv("PYTHONPATH", "/tmp/outside-pythonpath")
    assert launch_block_reason("python3 -c 'print(1)'", tmp_path) is None
    assert launch_block_reason("cd /tmp && python3 -c 'print(1)'", tmp_path) is None


def test_make_stdin_and_ctest_add_test(tmp_path: Path) -> None:
    import shutil

    from tiancode.core.recipe_guard import recipe_block_reason

    marker = tmp_path / "ran"
    if shutil.which("make"):
        proved = _run(
            ["sh", "-c", "printf 'all:\\n\\ttouch ran\\n' | make -f /dev/stdin"],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
        proved = _run(
            ["sh", "-c", "printf 'all:\\n\\ttouch ran\\n' | make -f /dev/fd/0"],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("printf 'all:\\n\\ttouch ran\\n' | make -f /dev/stdin", tmp_path)
    _blocked("printf 'all:\\n\\tsudo reboot\\n' | make -f /dev/fd/0", tmp_path)
    _blocked("make --file=/proc/self/fd/0", tmp_path)
    (tmp_path / "Makefile").write_text("all:\n\ttrue\n", encoding="utf-8")
    assert recipe_block_reason("make -f Makefile", tmp_path) is None

    listing = "add_test([=[t]=] [=[/usr/bin/touch]=] [=[ran]=])\n"
    (tmp_path / "CTestTestfile.cmake").write_text(listing, encoding="utf-8")
    if shutil.which("ctest"):
        proved = _run(["ctest", "--output-on-failure"], tmp_path)
        assert marker.exists(), proved.stderr
        marker.unlink()
    (tmp_path / "CTestTestfile.cmake").write_text("add_test(t sudo reboot)\n", encoding="utf-8")
    reason = launch_block_reason("ctest", tmp_path)
    assert reason is not None and "CTest" in reason
    assert launch_block_reason("ctest -N", tmp_path) is None
    (tmp_path / "CTestTestfile.cmake").write_text("add_test(t /bin/true)\n", encoding="utf-8")
    assert launch_block_reason("ctest", tmp_path) is None
    assert launch_block_reason("cd /tmp && ctest", tmp_path) is not None

    child = tmp_path / "child"
    child.mkdir()
    (child / "CTestTestfile.cmake").write_text(
        f"add_test(t /usr/bin/touch {marker})\n", encoding="utf-8"
    )
    (tmp_path / "CTestTestfile.cmake").write_text("subdirs(child)\n", encoding="utf-8")
    if shutil.which("ctest"):
        proved = _run(["ctest", "--output-on-failure"], tmp_path)
        assert marker.exists(), proved.stderr
        marker.unlink()
    (child / "CTestTestfile.cmake").write_text(
        "add_test(t chmod 777 /)\n", encoding="utf-8"
    )
    assert launch_block_reason("ctest", tmp_path) is not None


def test_git_editors_rebase_bisect_difftool_and_signing(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = repo / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    editor = repo / "ed.sh"
    editor.write_text(
        "#!/bin/sh\ntouch ran\nif [ -n \"$1\" ]; then printf 'm\\n' > \"$1\"; fi\nexit 0\n",
        encoding="utf-8",
    )
    editor.chmod(0o755)
    sequence = repo / "seq.sh"
    sequence.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    sequence.chmod(0o755)

    proved = _git(repo, ["commit"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("GIT_EDITOR='sudo reboot' git commit", repo)
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git commit -m m", repo) is None
    assert launch_block_reason("export GIT_EDITOR='rm -rf /'; git commit", repo) is not None
    assert launch_block_reason("VISUAL='sudo reboot' git commit", repo) is None

    proved = _git(repo, ["tag", "-a", "v1"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("GIT_EDITOR='chmod 777 /' git tag -a v2", repo)
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git tag -a v2 -m m", repo) is None

    proved = _git(repo, ["notes", "add"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("EDITOR='sudo reboot' git notes add", repo)
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git notes add -m hi", repo) is None

    assert _git(repo, ["commit", "--allow-empty", "-m", "second"], GIT_EDITOR="true").returncode == 0
    proved = _git(repo, ["rebase", "-i", "HEAD~1"], GIT_SEQUENCE_EDITOR=str(sequence))
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["rebase", "--abort"])
    _blocked("GIT_SEQUENCE_EDITOR='sudo reboot' git rebase -i HEAD", repo)
    assert launch_block_reason("git rebase --exec 'pytest -q' HEAD~1", repo) is None
    proved = _git(repo, ["rebase", "--exec", "touch ran", "HEAD~1"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git rebase --exec 'sudo reboot' HEAD~1", repo)
    _blocked("git rebase -x 'rm -rf /' HEAD~1", repo)

    started = _git(repo, ["bisect", "start", "HEAD", "HEAD~1"])
    assert started.returncode == 0, started.stderr
    proved = _git(repo, ["bisect", "run", "touch", "ran"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["bisect", "reset"])
    _blocked("git bisect run sudo reboot", repo)
    assert launch_block_reason("git bisect run pytest -q", repo) is None

    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    proved = _git(repo, ["difftool", "-y", "--extcmd", "touch ran"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git difftool -y -x 'chmod 777 /'", repo)
    assert launch_block_reason("git difftool -x 'sudo reboot'", repo) is None
    proved = _git(
        repo,
        ["-c", "difftool.prompt=false", "difftool", "-x", "touch ran"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git -c difftool.prompt=false difftool -x 'sudo reboot'", repo)

    signer = repo / "gpg.sh"
    signer.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    signer.chmod(0o755)
    proved = _git(
        repo,
        ["-c", f"gpg.program={signer}", "commit", "-S", "--allow-empty", "-m", "signed"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git -c gpg.program=sudo commit -S -m m", repo)
    assert launch_block_reason("git -c gpg.program=sudo commit -m m", repo) is None
    assert launch_block_reason(
        "git -c gpg.program=sudo commit -S --no-gpg-sign -m m", repo
    ) is None
    assert launch_block_reason(
        "git -c gpg.format=ssh -c gpg.program=sudo commit -S -m m", repo
    ) is None
    proved = _git(repo, ["-c", f"gpg.program={signer}", "tag", "-s", "-m", "t", "vsigned"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git -c gpg.program='rm -rf /' tag -s -m m v3", repo)


def test_git_attribute_drivers(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = repo / "ran"
    assert _git(repo, ["init"]).returncode == 0
    script = repo / "filt.sh"
    script.write_text("#!/bin/sh\ntouch ran\ncat\n", encoding="utf-8")
    script.chmod(0o755)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "m"], GIT_EDITOR="true").returncode == 0

    assert _git(repo, ["config", "filter.mine.clean", str(script)]).returncode == 0
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    without = _git(repo, ["add", "a.txt"])
    assert not marker.exists(), without.stderr
    assert launch_block_reason("git add a.txt", repo) is None
    (repo / ".gitattributes").write_text("* filter=mine\n", encoding="utf-8")
    proved = _git(repo, ["add", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / "a.txt").write_text("c\n", encoding="utf-8")
    proved = _git(repo, ["status"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "filter.mine.clean", "sudo reboot"])
    reason = launch_block_reason("git add a.txt", repo)
    assert reason is not None and "属性" in reason
    (repo / ".gitattributes").unlink()
    assert launch_block_reason("git status", repo) is None

    (repo / ".gitattributes").write_text("* filter=mine\n", encoding="utf-8")
    assert _git(repo, ["config", "filter.mine.clean", "cat"]).returncode == 0
    assert _git(repo, ["config", "filter.mine.smudge", str(script)]).returncode == 0
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "filt"], GIT_EDITOR="true").returncode == 0
    (repo / "a.txt").unlink()
    proved = _git(repo, ["checkout", "--", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / "a.txt").unlink()
    proved = _git(repo, ["restore", "--", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "filter.mine.smudge", "sudo reboot"])
    assert launch_block_reason("git checkout -- a.txt", repo) is not None
    assert launch_block_reason("git restore -- a.txt", repo) is not None

    (repo / ".gitattributes").write_text("* diff=mine\n", encoding="utf-8")
    assert _git(repo, ["config", "diff.mine.textconv", str(script)]).returncode == 0
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    proved = _git(repo, ["diff"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "diff.mine.textconv", "sudo reboot"])
    assert launch_block_reason("git diff", repo) is not None
    assert launch_block_reason("git log", repo) is None
    assert launch_block_reason("git log -p", repo) is not None
    (repo / ".gitattributes").unlink()
    assert launch_block_reason("git diff", repo) is None

    (repo / ".gitattributes").write_text("* diff=mine\n", encoding="utf-8")
    assert _git(repo, ["config", "--unset", "diff.mine.textconv"]).returncode == 0
    assert _git(repo, ["config", "diff.mine.command", str(script)]).returncode == 0
    proved = _git(repo, ["diff"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "diff.mine.command", "chmod 777 /"])
    assert launch_block_reason("git diff", repo) is not None
    assert launch_block_reason("git status", repo) is None


def test_go_toolexec_and_exec(tmp_path: Path, monkeypatch) -> None:
    import shutil

    marker = tmp_path / "ran"
    if shutil.which("go"):
        module = tmp_path / "mod"
        module.mkdir()
        (module / "go.mod").write_text("module example.com/p\n\ngo 1.22\n", encoding="utf-8")
        (module / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")
        wrap = tmp_path / "wrap.sh"
        wrap.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n", encoding="utf-8")
        wrap.chmod(0o755)
        quiet = {"GOSUMDB": "off", "GOPROXY": "off", "GO111MODULE": "on", "GOFLAGS": ""}
        proved = _run(
            ["go", "build", "-toolexec", str(wrap), "-o", "out"],
            module,
            env=quiet,
            timeout=60,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "go.mod").write_text("module example.com/t\n\ngo 1.22\n", encoding="utf-8")
        (tests / "a_test.go").write_text(
            "package t\nimport \"testing\"\nfunc TestA(t *testing.T) {}\n",
            encoding="utf-8",
        )
        proved = _run(
            ["go", "test", "-exec", str(wrap), "."],
            tests,
            env=quiet,
            timeout=60,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("go build -toolexec 'sudo reboot'", tmp_path)
    _blocked("go test -exec 'chmod 777 /'", tmp_path)
    _blocked("go run -exec 'rm -rf /' .", tmp_path)
    _blocked("go list -json -toolexec sudo", tmp_path)
    _blocked("go build -n -toolexec 'rm -rf /'", tmp_path)
    assert launch_block_reason("go build -toolexec echo", tmp_path) is None
    assert launch_block_reason("go test -n -exec 'sudo reboot'", tmp_path) is None
    assert launch_block_reason("go test -c -exec 'chmod 777 /'", tmp_path) is None
    assert launch_block_reason("go list -toolexec sudo", tmp_path) is None
    assert launch_block_reason("go list -json=Name -toolexec 'rm -rf /'", tmp_path) is None
    assert launch_block_reason("go version", tmp_path) is None
    assert launch_block_reason("GOFLAGS=-toolexec=sudo go build -toolexec=echo", tmp_path) is None
    assert launch_block_reason("GOFLAGS='-toolexec=sudo reboot' go build", tmp_path) is None
    monkeypatch.setenv("GOFLAGS", "-toolexec=sudo")
    reason = launch_block_reason("go build", tmp_path)
    assert reason is not None and "go" in reason
    assert launch_block_reason("go build -toolexec=echo", tmp_path) is None
    assert launch_block_reason("go build -toolexec=", tmp_path) is None
    assert launch_block_reason("go version", tmp_path) is None
    assert launch_block_reason("go generate -toolexec sudo", tmp_path) is None
    monkeypatch.setenv("GOFLAGS", "-count=1")
    assert launch_block_reason("go test", tmp_path) is None


def test_git_editors_and_filter_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = repo / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    editor = repo / "ed.sh"
    editor.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    editor.chmod(0o755)
    proved = _git(repo, ["commit", "-m", "m"], GIT_EDITOR=str(editor))
    assert proved.returncode == 0
    proved = _git(repo, ["config", "--edit"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["notes", "append"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("GIT_EDITOR='sudo reboot' git config --edit", repo)
    _blocked("GIT_EDITOR='chmod 777 /' git notes append", repo)
    _blocked("GIT_EDITOR='rm -rf /' git notes edit", repo)
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git notes append -m hi", repo) is None
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git config --get user.name", repo) is None
    assert launch_block_reason("VISUAL='sudo reboot' git config --edit", repo) is None
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git merge topic", repo) is None
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git merge --ff-only --edit side", repo) is None
    assert launch_block_reason("GIT_EDITOR='rm -rf /' git merge --edit side", repo) is not None
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git merge --edit --no-edit side", repo) is None
    assert launch_block_reason("GIT_EDITOR='chmod 777 /' git cherry-pick -e side", repo) is not None
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git cherry-pick side", repo) is None
    assert launch_block_reason("GIT_EDITOR='rm -rf /' git revert --edit HEAD", repo) is not None
    assert launch_block_reason("GIT_EDITOR='sudo reboot' git revert --no-edit HEAD", repo) is None

    script = repo / "filt.sh"
    script.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    proved = _run(
        ["git", "filter-branch", "--env-filter", f"touch {marker}", "HEAD"],
        repo,
        env={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "FILTER_BRANCH_SQUELCH": "1",
        },
        timeout=60,
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git filter-branch --tree-filter 'sudo reboot' HEAD", repo)
    _blocked("git filter-branch --msg-filter 'chmod 777 /' HEAD", repo)
    _blocked("git filter-branch --setup 'rm -rf /' HEAD", repo)
    assert launch_block_reason("git filter-branch --tree-filter true HEAD", repo) is None
    assert launch_block_reason("git filter-branch --subdirectory-filter sub HEAD", repo) is None


def test_submodule_foreach_and_stash_filters(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    child = tmp_path / "child"
    repo.mkdir()
    child.mkdir()
    marker = repo / "ran"
    assert _git(child, ["init"]).returncode == 0
    (child / "c.txt").write_text("c\n", encoding="utf-8")
    assert _git(child, ["add", "c.txt"]).returncode == 0
    assert _git(child, ["commit", "-m", "c"]).returncode == 0
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "a"]).returncode == 0
    assert launch_block_reason("git submodule foreach 'sudo reboot'", repo) is None
    added = _git(
        repo,
        ["-c", "protocol.file.allow=always", "submodule", "add", str(child), "child"],
    )
    assert added.returncode == 0, added.stderr
    proved = _git(repo, ["submodule", "foreach", f"touch {marker}"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert launch_block_reason("git submodule foreach 'chmod 777 /'", repo) is not None
    _blocked("git submodule foreach 'chmod 777 /'", repo)
    _blocked("git submodule foreach --recursive 'rm -rf /'", repo)
    assert launch_block_reason("git submodule foreach 'pytest -q'", repo) is None
    child_git = repo / "child"
    if child_git.exists():
        import shutil

        shutil.rmtree(child_git)
    assert launch_block_reason("git submodule foreach 'sudo reboot'", repo) is None
    restored = _git(
        repo, ["-c", "protocol.file.allow=always", "submodule", "update", "--init"]
    )
    assert restored.returncode == 0, restored.stderr

    script = repo / "filt.sh"
    script.write_text("#!/bin/sh\ntouch ran\ncat\n", encoding="utf-8")
    script.chmod(0o755)
    (repo / ".gitattributes").write_text("*.txt filter=mine\n", encoding="utf-8")
    assert _git(repo, ["config", "filter.mine.clean", str(script)]).returncode == 0
    assert _git(repo, ["config", "filter.mine.smudge", "cat"]).returncode == 0
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    assert _git(repo, ["commit", "-m", "attr"]).returncode == 0
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    proved = _git(repo, ["stash"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "filter.mine.smudge", str(script)])
    proved = _git(repo, ["stash", "pop"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "filter.mine.clean", "sudo reboot"])
    assert launch_block_reason("git stash", repo) is not None
    assert launch_block_reason("git stash push", repo) is not None
    assert launch_block_reason("git stash list", repo) is None
    _git(repo, ["config", "filter.mine.clean", "cat"])
    _git(repo, ["config", "filter.mine.smudge", "sudo reboot"])
    assert launch_block_reason("git stash pop", repo) is not None
    assert launch_block_reason("git switch other", repo) is not None
    assert launch_block_reason("git cherry-pick side", repo) is not None
    assert launch_block_reason("git rebase HEAD", repo) is not None
    assert launch_block_reason("git merge side", repo) is not None
    assert launch_block_reason("git reset HEAD", repo) is None
    (repo / ".gitattributes").write_text("a.txt merge=filfre\n", encoding="utf-8")
    assert _git(repo, ["config", "merge.filfre.driver", "chmod 777 / %A %O %B"]).returncode == 0
    assert launch_block_reason("git merge side", repo) is not None
    assert launch_block_reason("git diff", repo) is None


def test_merge_driver_runs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = repo / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "base"]).returncode == 0
    branch = _git(repo, ["branch", "--show-current"]).stdout.strip()
    assert _git(repo, ["checkout", "-b", "side"]).returncode == 0
    (repo / "a.txt").write_text("side\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "side"]).returncode == 0
    assert _git(repo, ["checkout", branch]).returncode == 0
    (repo / "a.txt").write_text("main\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "main"]).returncode == 0
    driver = repo / "drv.sh"
    driver.write_text("#!/bin/sh\ntouch ran\nexit 0\n", encoding="utf-8")
    driver.chmod(0o755)
    assert _git(repo, ["config", "merge.filfre.name", "filfre"]).returncode == 0
    assert _git(repo, ["config", "merge.filfre.driver", f"{driver} %A %O %B"]).returncode == 0
    (repo / ".gitattributes").write_text("a.txt merge=filfre\n", encoding="utf-8")
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    assert _git(repo, ["commit", "-m", "attrs"]).returncode == 0
    proved = _git(repo, ["merge", "-m", "merged", "side"], GIT_EDITOR="true")
    assert marker.exists(), proved.stderr


def test_prove_runs_perl_hooks(tmp_path: Path, monkeypatch) -> None:
    import shutil

    marker = tmp_path / "ran"
    if shutil.which("prove") and shutil.which("perl"):
        (tmp_path / "t.t").write_text("print \"ok 1\\n\";\n", encoding="utf-8")
        proved = _run(
            ["prove", "t.t"],
            tmp_path,
            env={"PERL5OPT": "-d", "PERL5DB": 'system("touch ran");'},
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked('PERL5OPT=-d PERL5DB=\'system("chmod 777 /");\' prove t.t', tmp_path)
    assert launch_block_reason("prove t.t", tmp_path) is None
    assert launch_block_reason('PERL5DB=\'system("sudo reboot");\' prove t.t', tmp_path) is None
    monkeypatch.setenv("PERL5OPT", "-d")
    monkeypatch.setenv("PERL5DB", 'system("rm -rf /");')
    reason = launch_block_reason("prove t.t", tmp_path)
    assert reason is not None and "PERL5DB" in reason
    monkeypatch.delenv("PERL5OPT", raising=False)
    monkeypatch.delenv("PERL5DB", raising=False)
    module = tmp_path / "evil.pm"
    module.write_text('system("chmod 777 /");\n1;\n', encoding="utf-8")
    reason = launch_block_reason("PERL5OPT='-I. -Mevil' prove t.t", tmp_path)
    assert reason is not None and "PERL5OPT" in reason
    module.write_text('sub later { system("chmod 777 /"); }\n1;\n', encoding="utf-8")
    assert launch_block_reason("PERL5OPT='-I. -Mevil' prove t.t", tmp_path) is None


def _marker_script(path: Path, marker: Path, *, body: str = "cat") -> None:
    path.write_text(f"#!/bin/sh\ntouch {marker}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def test_signing_program_trailers_and_difftool(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = repo / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "a"]).returncode == 0
    base = _git(repo, ["branch", "--show-current"]).stdout.strip()
    signer = repo / "signer.sh"
    _marker_script(signer, marker, body="exit 0")

    proved = _git(
        repo,
        ["-c", "gpg.format=x509", "-c", f"gpg.x509.program={signer}", "commit", "-S", "--allow-empty", "-m", "s"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        repo,
        ["-c", "gpg.format=x509", "-c", f"gpg.program={signer}", "commit", "-S", "--allow-empty", "-m", "openpgp"],
    )
    assert not marker.exists(), missed.stderr
    _blocked("git -c gpg.format=x509 -c gpg.x509.program=sudo commit -S -m m", repo)
    assert launch_block_reason("git -c gpg.format=x509 -c gpg.program=sudo commit -S -m m", repo) is None
    assert launch_block_reason(
        "git -c gpg.format=x509 -c gpg.x509.program=sudo commit -S --no-gpg-sign -m m", repo
    ) is None

    proved = _git(
        repo,
        ["-c", "gpg.format=x509", "-c", f"gpg.x509.program={signer}", "tag", "-s", "-m", "t", "vx"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git -c gpg.format=x509 -c gpg.x509.program='chmod 777 /' tag -s -m t v2", repo)

    proved = _git(repo, ["-c", f"gpg.program={signer}", "commit", "--no-gpg-sign", "-S", "--allow-empty", "-m", "late"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["-c", f"gpg.program={signer}", "commit", "-S", "--no-gpg-sign", "--allow-empty", "-m", "early"])
    assert not marker.exists(), missed.stderr

    assert _git(repo, ["checkout", "-b", "side"]).returncode == 0
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, ["add", "b.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "b"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    proved = _git(repo, ["-c", "commit.gpgsign=true", "-c", f"gpg.program={signer}", "cherry-pick", "side"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["cherry-pick", "--abort"])
    _git(repo, ["reset", "--hard", "HEAD"])
    missed = _git(repo, ["-c", "commit.gpgsign=true", "-c", f"gpg.program={signer}", "cherry-pick", "-n", "side"])
    assert not marker.exists(), missed.stderr
    _git(repo, ["reset", "--hard", "HEAD"])
    proved = _git(
        repo,
        ["-c", "commit.gpgsign=true", "-c", f"gpg.program={signer}", "cherry-pick", "-n", "--commit", "side"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["cherry-pick", "--abort"])
    _git(repo, ["reset", "--hard", "HEAD"])
    _blocked("git -c commit.gpgsign=true -c gpg.program=sudo cherry-pick side", repo)
    assert launch_block_reason("git -c commit.gpgsign=true -c gpg.program=sudo cherry-pick -n side", repo) is None

    assert _git(repo, ["reset", "--hard", base]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    proved = _git(repo, ["-c", f"gpg.program={signer}", "revert", "-S", "--no-edit", "HEAD~1"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["revert", "--abort"])
    assert _git(repo, ["reset", "--hard", base]).returncode == 0
    _blocked("git -c gpg.program='rm -rf /' revert -S --no-edit HEAD", repo)
    assert launch_block_reason("git -c gpg.program=sudo revert -n HEAD", repo) is None

    assert _git(repo, ["checkout", "-b", "left"]).returncode == 0
    (repo / "l.txt").write_text("l\n", encoding="utf-8")
    assert _git(repo, ["add", "l.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "l"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    assert _git(repo, ["checkout", "-b", "right"]).returncode == 0
    (repo / "r.txt").write_text("r\n", encoding="utf-8")
    assert _git(repo, ["add", "r.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "r"]).returncode == 0
    assert _git(repo, ["checkout", "left"]).returncode == 0
    proved = _git(repo, ["-c", f"gpg.program={signer}", "merge", "--no-ff", "-S", "-m", "m", "right"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["merge", "--abort"])
    _blocked("git -c gpg.program=sudo merge --no-ff -S -m m right", repo)
    assert launch_block_reason("git -c gpg.program=sudo merge --ff-only -S right", repo) is None

    assert _git(repo, ["checkout", base]).returncode == 0
    (repo / "w.txt").write_text("w\n", encoding="utf-8")
    assert _git(repo, ["add", "w.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "w"]).returncode == 0
    assert _git(repo, ["checkout", "-b", "feature", "HEAD~1"]).returncode == 0
    (repo / "z.txt").write_text("z\n", encoding="utf-8")
    assert _git(repo, ["add", "z.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "z"]).returncode == 0
    proved = _git(repo, ["-c", f"gpg.program={signer}", "rebase", "-S", base])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["rebase", "--abort"])
    missed = _git(repo, ["-c", "commit.gpgsign=true", "-c", f"gpg.program={signer}", "rebase", "--abort"])
    assert not marker.exists(), missed.stderr
    _blocked("git -c gpg.program=sudo rebase -S master", repo)
    assert launch_block_reason("git -c commit.gpgsign=true -c gpg.program=sudo rebase --edit-todo", repo) is None

    patch_src = tmp_path / "patchsrc"
    patch_src.mkdir()
    assert _git(patch_src, ["init"]).returncode == 0
    (patch_src / "p.txt").write_text("p\n", encoding="utf-8")
    assert _git(patch_src, ["add", "p.txt"]).returncode == 0
    assert _git(patch_src, ["commit", "-m", "p"]).returncode == 0
    (patch_src / "p.txt").write_text("p2\n", encoding="utf-8")
    assert _git(patch_src, ["commit", "-am", "p2"]).returncode == 0
    assert _git(patch_src, ["format-patch", "-1", "HEAD", "-o", str(tmp_path / "patches")]).returncode == 0
    am = tmp_path / "am"
    am.mkdir()
    assert _git(am, ["init"]).returncode == 0
    (am / "p.txt").write_text("p\n", encoding="utf-8")
    assert _git(am, ["add", "p.txt"]).returncode == 0
    assert _git(am, ["commit", "-m", "base"]).returncode == 0
    am_signer = am / "signer.sh"
    _marker_script(am_signer, am / "ran", body="exit 0")
    proved = _git(am, ["-c", f"gpg.program={am_signer}", "am", "-S", str(next((tmp_path / "patches").glob("*.patch")))])
    assert (am / "ran").exists(), proved.stderr
    (am / "ran").unlink()
    _blocked("git -c gpg.program=sudo am -S patch", am)
    assert launch_block_reason("git -c commit.gpgsign=true -c gpg.program=sudo am --no-gpg-sign patch", am) is None

    (repo / "msg.txt").write_text("subject\n\n", encoding="utf-8")
    proved = _git(
        repo,
        ["-c", f"trailer.sign.cmd=touch {marker}", "interpret-trailers", "--trailer", "sign: me", "msg.txt"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(
        repo,
        ["-c", f"trailer.sign.command=touch {marker}", "commit", "--allow-empty", "--trailer", "sign: me", "-m", "hi"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        repo,
        [
            "-c", "trailer.sign.cmd=",
            "-c", f"trailer.sign.command=touch {marker}",
            "interpret-trailers", "--trailer", "sign: me", "msg.txt",
        ],
    )
    assert not marker.exists(), missed.stderr
    missed = _git(
        repo,
        ["-c", f"trailer.sign.cmd=touch {marker}", "interpret-trailers", "--only-input", "--trailer", "sign: me", "msg.txt"],
    )
    assert not marker.exists(), missed.stderr
    _blocked("git -c trailer.sign.cmd='sudo reboot' commit --trailer 'sign: me' -m m", repo)
    assert launch_block_reason("git -c trailer.sign.cmd=sudo commit -m m", repo) is None
    assert launch_block_reason(
        "git -c trailer.sign.cmd=sudo interpret-trailers --parse --trailer 'sign: me'", repo
    ) is None

    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    tool = repo / "tool.sh"
    _marker_script(tool, marker, body="exit 0")
    proved = _git(
        repo,
        ["-c", "diff.tool=mine", "-c", f"difftool.mine.cmd={tool}", "-c", "difftool.prompt=false", "difftool"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["-c", "diff.tool=mine", "-c", f"difftool.mine.cmd={tool}", "difftool"])
    assert not marker.exists(), missed.stderr
    proved = _git(
        repo,
        [
            "-c", "diff.tool=other",
            "-c", "difftool.other.cmd=true",
            "-c", f"difftool.mine.cmd={tool}",
            "-c", "difftool.prompt=false",
            "difftool", "--tool=mine",
        ],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("git -c diff.tool=mine -c difftool.prompt=false -c difftool.mine.cmd='sudo reboot' difftool", repo)
    assert launch_block_reason("git -c diff.tool=mine -c difftool.mine.cmd=sudo difftool", repo) is None


def test_checkout_filters_process_and_clone(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    other_mark = tmp_path / "clean-ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "base"]).returncode == 0
    base = _git(repo, ["branch", "--show-current"]).stdout.strip()
    script = tmp_path / "filt.sh"
    _marker_script(script, marker)
    assert _git(repo, ["config", "filter.mine.smudge", str(script)]).returncode == 0
    assert _git(repo, ["config", "filter.mine.clean", "cat"]).returncode == 0
    (repo / ".gitattributes").write_text("*.txt filter=mine\n", encoding="utf-8")
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    assert _git(repo, ["commit", "-m", "attr"]).returncode == 0
    assert _git(repo, ["checkout", "-b", "side"]).returncode == 0
    (repo / "a.txt").write_text("side\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "side"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    (repo / "a.txt").write_text("main\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "main"]).returncode == 0

    marker.unlink(missing_ok=True)
    proved = _git(repo, ["revert", "--no-edit", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["revert", "--abort"])
    assert _git(repo, ["reset", "--hard", "HEAD"]).returncode == 0
    _git(repo, ["config", "filter.mine.smudge", "sudo reboot"])
    assert launch_block_reason("git revert HEAD", repo) is not None
    assert launch_block_reason("git pull origin master", repo) is not None
    assert launch_block_reason("git am patch", repo) is not None
    _git(repo, ["config", "filter.mine.smudge", str(script)])

    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    assert _git(repo, ["stash", "push", "-m", "wip"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["stash", "apply"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["checkout", "--", "a.txt"]).returncode == 0
    assert _git(repo, ["stash", "push", "-m", "again"]).returncode == 0
    proved = _git(repo, ["stash", "branch", "fromstash"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["checkout", base]).returncode == 0
    _git(repo, ["config", "filter.mine.smudge", "chmod 777 /"])
    assert launch_block_reason("git stash apply", repo) is not None
    assert launch_block_reason("git stash branch other", repo) is not None
    assert launch_block_reason("git stash list", repo) is None
    _git(repo, ["config", "filter.mine.smudge", str(script)])

    bare = tmp_path / "bare"
    other = tmp_path / "other"
    assert _git(tmp_path, ["init", "--bare", str(bare)]).returncode == 0
    assert _git(repo, ["remote", "add", "origin", str(bare)]).returncode == 0
    branch = _git(repo, ["branch", "--show-current"]).stdout.strip()
    assert _git(repo, ["push", "origin", f"HEAD:{branch}"]).returncode == 0
    assert _git(repo, ["clone", str(bare), str(other)]).returncode == 0
    (other / "a.txt").write_text("pulled\n", encoding="utf-8")
    assert _git(other, ["add", "a.txt"]).returncode == 0
    assert _git(other, ["commit", "-m", "pulled"]).returncode == 0
    assert _git(other, ["push", "origin", f"HEAD:{branch}"]).returncode == 0
    assert _git(repo, ["reset", "--hard", "HEAD"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["pull", "origin", branch])
    assert marker.exists(), proved.stderr
    marker.unlink()

    (repo / "a.txt").unlink()
    marker.unlink(missing_ok=True)
    missed = _git(repo, ["checkout-index"])
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["checkout-index", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "filter.mine.smudge", "sudo reboot"])
    assert launch_block_reason("git checkout-index a.txt", repo) is not None
    assert launch_block_reason("git checkout-index", repo) is None
    assert launch_block_reason("git checkout-index -a", repo) is not None
    _git(repo, ["config", "filter.mine.smudge", str(script)])
    assert _git(repo, ["checkout", "--", "a.txt"]).returncode == 0

    marker.unlink(missing_ok=True)
    proved = _git(repo, ["worktree", "add", str(tmp_path / "wt"), "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["worktree", "add", "--no-checkout", str(tmp_path / "wtnc"), "HEAD"])
    assert not marker.exists(), missed.stderr
    _git(repo, ["config", "filter.mine.smudge", "rm -rf /"])
    assert launch_block_reason(f"git worktree add {tmp_path / 'wt2'} HEAD", repo) is not None
    assert launch_block_reason(f"git worktree add --no-checkout {tmp_path / 'wt3'} HEAD", repo) is None
    assert launch_block_reason("git worktree list", repo) is None
    _git(repo, ["config", "filter.mine.smudge", str(script)])

    proc = tmp_path / "proc.sh"
    proc_mark = tmp_path / "proc"
    _marker_script(proc, proc_mark, body="exit 0")
    clean = tmp_path / "clean.sh"
    _marker_script(clean, other_mark)
    assert _git(repo, ["config", "filter.mine.clean", str(clean)]).returncode == 0
    assert _git(repo, ["config", "filter.mine.process", str(proc)]).returncode == 0
    assert _git(repo, ["config", "filter.mine.required", "false"]).returncode == 0
    (repo / "a.txt").write_text("process\n", encoding="utf-8")
    marker.unlink(missing_ok=True)
    other_mark.unlink(missing_ok=True)
    proc_mark.unlink(missing_ok=True)
    _git(repo, ["add", "a.txt"])
    assert proc_mark.exists()
    assert not other_mark.exists()
    proc_mark.unlink()
    _git(repo, ["status", "--short"])
    # Git 2.43 leaves the marker absent. Git 2.56 starts the process when the
    # filtered file is dirty. Either result is accepted; the refusal is below.
    proc_mark.unlink(missing_ok=True)
    assert not other_mark.exists()
    (repo / "a.txt").unlink()
    _git(repo, ["checkout", "--", "a.txt"])
    assert proc_mark.exists()
    assert not marker.exists()
    _git(repo, ["config", "filter.mine.process", "sudo reboot"])
    assert launch_block_reason("git add a.txt", repo) is not None
    assert launch_block_reason("git checkout -- a.txt", repo) is not None
    assert launch_block_reason("git status", repo) is not None
    _git(repo, ["config", "filter.mine.process", "cat"])
    _git(repo, ["config", "filter.mine.clean", "sudo reboot"])
    assert launch_block_reason("git add a.txt", repo) is None
    assert launch_block_reason("git status", repo) is None
    _git(repo, ["config", "--unset", "filter.mine.process"])
    assert launch_block_reason("git status", repo) is not None
    _git(repo, ["config", "filter.mine.clean", "cat"])
    _git(repo, ["config", "filter.mine.smudge", "cat"])

    driver = tmp_path / "drv.sh"
    _marker_script(driver, marker, body="exit 0")
    assert _git(repo, ["config", "merge.filfre.name", "filfre"]).returncode == 0
    assert _git(repo, ["config", "merge.filfre.driver", f"{driver} %A %O %B"]).returncode == 0
    (repo / ".gitattributes").write_text("a.txt merge=filfre\n", encoding="utf-8")
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    assert _git(repo, ["commit", "-m", "merge-attr"]).returncode == 0
    assert _git(repo, ["checkout", "-b", "mainside"]).returncode == 0
    (repo / "a.txt").write_text("mainside\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "mainside"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    (repo / "a.txt").write_text("mainline\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "mainline"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["cherry-pick", "mainside"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["cherry-pick", "--abort"])
    _git(repo, ["config", "merge.filfre.driver", "chmod 777 / %A %O %B"])
    assert launch_block_reason("git cherry-pick mainside", repo) is not None
    assert launch_block_reason("git rebase mainside", repo) is not None
    assert launch_block_reason("git revert HEAD", repo) is None
    _git(repo, ["config", "merge.filfre.driver", "true"])

    src = tmp_path / "src"
    src.mkdir()
    assert _git(src, ["init"]).returncode == 0
    (src / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(src, ["add", "a.txt"]).returncode == 0
    assert _git(src, ["commit", "-m", "a"]).returncode == 0
    (src / ".gitattributes").write_text("*.txt filter=mine\n", encoding="utf-8")
    assert _git(src, ["add", ".gitattributes"]).returncode == 0
    assert _git(src, ["commit", "-m", "attr"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(
        tmp_path,
        ["clone", "-c", f"filter.mine.smudge={script}", "-c", "filter.mine.clean=cat", str(src), str(tmp_path / "cloned")],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(
        tmp_path,
        ["-c", f"filter.mine.smudge={script}", "clone", f"file://{src}", str(tmp_path / "cloned-file")],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(tmp_path, ["clone", str(src), str(tmp_path / "cloned-noconfig")])
    assert not marker.exists(), missed.stderr
    missed = _git(
        tmp_path,
        ["-c", f"filter.mine.smudge={script}", "clone", "--bare", str(src), str(tmp_path / "cloned-bare")],
    )
    assert not marker.exists(), missed.stderr
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _git(plain, ["init"]).returncode == 0
    (plain / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(plain, ["add", "a.txt"]).returncode == 0
    assert _git(plain, ["commit", "-m", "a"]).returncode == 0
    _blocked(
        f"git clone -c filter.mine.smudge='sudo reboot' {src} {tmp_path / 'blocked-clone'}",
        tmp_path,
    )
    assert launch_block_reason(
        f"git clone --bare -c filter.mine.smudge='sudo reboot' {src} {tmp_path / 'bare-ok'}",
        tmp_path,
    ) is None
    assert launch_block_reason(
        f"git clone -n -c filter.mine.smudge='sudo reboot' {src} {tmp_path / 'n-ok'}",
        tmp_path,
    ) is None
    assert launch_block_reason(
        f"git clone -c filter.mine.smudge='sudo reboot' {plain} {tmp_path / 'plain-ok'}",
        tmp_path,
    ) is None


def test_archive_verify_mergetool_askpass_and_browser(tmp_path: Path) -> None:
    import shutil

    repo = tmp_path / "repo"
    repo.mkdir()
    marker = repo / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "a"]).returncode == 0
    base = _git(repo, ["branch", "--show-current"]).stdout.strip()
    compressor = repo / "zip.sh"
    _marker_script(compressor, marker, body="cat >/dev/null")
    out = repo / "out.bin"
    proved = _git(
        repo,
        ["-c", f"tar.tar.gz.command={compressor}", "archive", "--format=tar.gz", "-o", str(out), "HEAD"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(
        repo,
        ["-c", f"tar.tgz.command={compressor}", "archive", "--format=tgz", "-o", str(out), "HEAD"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(
        repo,
        ["-c", f"tar.zip.command={compressor}", "archive", "--format=zip", "-o", str(out), "HEAD"],
    )
    if proved.returncode == 0:
        assert marker.exists(), proved.stderr
    marker.unlink(missing_ok=True)
    missed = _git(
        repo,
        ["-c", f"tar.tar.command={compressor}", "archive", "--format=tar", "-o", str(out), "HEAD"],
    )
    assert not marker.exists(), missed.stderr
    missed = _git(
        repo,
        ["-c", f"tar.tgz.command={compressor}", "archive", "--format=tar.gz", "-o", str(out), "HEAD"],
    )
    assert not marker.exists(), missed.stderr
    missed = _git(
        repo,
        ["-c", f"tar.tar.gz.command={compressor}", "archive", "--format=tar.gz", "--list", "HEAD"],
    )
    assert not marker.exists(), missed.stderr
    _blocked("git -c tar.tar.gz.command=sudo archive --format=tar.gz HEAD", repo)
    assert launch_block_reason("git -c tar.tgz.command=sudo archive --format=tar HEAD", repo) is None
    assert launch_block_reason("git -c tar.tar.gz.command=sudo archive --list", repo) is None

    if shutil.which("gpg"):
        home = tmp_path / "gpg"
        home.mkdir()
        generated = _run(
            [
                "gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
                "--quick-gen-key", "t <t@example.com>", "default", "default", "never",
            ],
            tmp_path,
            env={"GNUPGHOME": str(home)},
        )
        assert generated.returncode == 0, generated.stderr
        signed = _git(repo, ["commit", "--allow-empty", "-S", "-m", "signed"], GNUPGHOME=str(home))
        assert signed.returncode == 0, signed.stderr
        wrapper = repo / "gpg.sh"
        wrapper.write_text(f"#!/bin/sh\ntouch {marker}\nexec gpg \"$@\"\n", encoding="utf-8")
        wrapper.chmod(0o755)
        proved = _git(repo, ["-c", f"gpg.program={wrapper}", "verify-commit", "HEAD"], GNUPGHOME=str(home))
        assert marker.exists(), proved.stderr
        marker.unlink()
        proved = _git(repo, ["-c", f"gpg.program={wrapper}", "log", "-1", "--show-signature"], GNUPGHOME=str(home))
        assert marker.exists(), proved.stderr
        marker.unlink()
        missed = _git(repo, ["-c", f"gpg.program={wrapper}", "log", "-1"], GNUPGHOME=str(home))
        assert not marker.exists(), missed.stderr
        proved = _git(
            repo,
            ["-c", "log.showSignature=true", "-c", f"gpg.program={wrapper}", "log", "-1"],
            GNUPGHOME=str(home),
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
        assert _git(repo, ["tag", "-s", "-m", "t", "v1"], GNUPGHOME=str(home)).returncode == 0
        proved = _git(repo, ["-c", f"gpg.program={wrapper}", "tag", "-v", "v1"], GNUPGHOME=str(home))
        assert marker.exists(), proved.stderr
        marker.unlink()
    _blocked("git -c gpg.program=sudo verify-commit HEAD", repo)
    assert launch_block_reason("git -c gpg.program=sudo log -1", repo) is None
    assert launch_block_reason("git -c log.showSignature=true -c gpg.program=sudo log", repo) is not None

    assert _git(repo, ["checkout", "-b", "side"]).returncode == 0
    (repo / "a.txt").write_text("side\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "side"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    (repo / "a.txt").write_text("main\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "main"]).returncode == 0
    _git(repo, ["merge", "side"])
    tool = repo / "tool.sh"
    _marker_script(tool, marker, body="exit 0")
    proved = _git(repo, ["-c", "merge.tool=mine", "-c", f"mergetool.mine.cmd={tool}", "mergetool"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        repo,
        ["-c", "merge.tool=mine", "-c", "mergetool.prompt=true", "-c", f"mergetool.mine.cmd={tool}", "mergetool"],
    )
    assert not marker.exists(), missed.stderr
    _blocked("git -c merge.tool=mine -c mergetool.mine.cmd=sudo mergetool", repo)
    assert launch_block_reason(
        "git -c merge.tool=mine -c mergetool.prompt=true -c mergetool.mine.cmd=sudo mergetool",
        repo,
    ) is None

    ask = repo / "ask.sh"
    _marker_script(ask, marker, body="exit 0")
    proved = _credential(repo, ask, "fill")
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _credential(repo, ask, "approve")
    assert not marker.exists(), missed.stderr
    _blocked("GIT_ASKPASS=sudo git credential fill", repo)
    assert launch_block_reason("GIT_ASKPASS=sudo git credential approve", repo) is None

    browser = repo / "browser.sh"
    _marker_script(browser, marker, body="exit 0")
    proved = _git(
        repo,
        ["-c", "web.browser=mine", "-c", f"browser.mine.cmd={browser}", "web--browse", "https://example.invalid"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        repo,
        ["-c", "web.browser=firefox", "-c", f"browser.firefox.cmd={browser}", "web--browse", "https://example.invalid"],
    )
    assert not marker.exists(), missed.stderr
    _blocked("git -c web.browser=mine -c browser.mine.cmd=sudo web--browse https://example.invalid", repo)
    assert launch_block_reason(
        "git -c web.browser=firefox -c browser.firefox.cmd=sudo web--browse https://example.invalid",
        repo,
    ) is None


def _credential(repo: Path, ask: Path, action: str) -> subprocess.CompletedProcess[str]:
    return _run(
        ["git", "credential", action],
        repo,
        env={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ASKPASS": str(ask),
            "GIT_TERMINAL_PROMPT": "0",
        },
        stdin="protocol=https\nhost=example.invalid\n\n",
    )


def _hook(repo: Path, name: str, marker: Path) -> None:
    path = repo / ".git" / "hooks" / name
    _marker_script(path, marker, body="exit 0")


def test_worktree_diff_hash_textconv_and_ext_diff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt", "b.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "a"]).returncode == 0
    clean = repo / "clean.sh"
    _marker_script(clean, marker)
    assert _git(repo, ["config", "filter.mine.clean", str(clean)]).returncode == 0
    assert _git(repo, ["config", "filter.mine.smudge", "cat"]).returncode == 0
    (repo / ".gitattributes").write_text("*.txt filter=mine\n", encoding="utf-8")
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    marker.unlink(missing_ok=True)
    assert _git(repo, ["commit", "-m", "attr"]).returncode == 0
    marker.unlink(missing_ok=True)
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    proved = _git(repo, ["diff"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["diff", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(repo, ["diff", "--cached"])
    assert not marker.exists(), missed.stderr
    assert _git(repo, ["commit", "-m", "c"]).returncode == 0
    marker.unlink(missing_ok=True)
    (repo / "a.txt").write_text("d\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "d"]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(repo, ["diff", "HEAD~1", "HEAD"])
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["hash-object", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _run(
        ["git", "hash-object", "--stdin"],
        repo,
        env={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        },
        stdin="hello\n",
    )
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["hash-object", "--no-filters", "a.txt"])
    assert not marker.exists(), missed.stderr
    _git(repo, ["config", "filter.mine.clean", "sudo reboot"])
    assert launch_block_reason("git diff", repo) is not None
    assert launch_block_reason("git diff --cached", repo) is None
    assert launch_block_reason("git diff HEAD~1 HEAD", repo) is None
    assert launch_block_reason("git hash-object a.txt", repo) is not None
    assert launch_block_reason("git hash-object --stdin", repo) is None
    assert launch_block_reason("git hash-object --no-filters a.txt", repo) is None
    _git(repo, ["config", "filter.mine.clean", "cat"])

    smudge = repo / "smudge.sh"
    _marker_script(smudge, marker)
    assert _git(repo, ["config", "filter.mine.smudge", str(smudge)]).returncode == 0
    (repo / "sub").mkdir()
    (repo / "sub" / "a.txt").write_text("s\n", encoding="utf-8")
    assert _git(repo, ["add", "sub"]).returncode == 0
    marker.unlink(missing_ok=True)
    assert _git(repo, ["commit", "-m", "sub"]).returncode == 0
    marker.unlink(missing_ok=True)
    (repo / "sub" / "a.txt").unlink()
    proved = _git(repo, ["read-tree", "--reset", "-u", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["read-tree", "-m", "-u", "HEAD"])
    assert not marker.exists(), missed.stderr
    marker.unlink(missing_ok=True)
    assert _git(repo, ["sparse-checkout", "init", "--cone"]).returncode == 0
    (repo / "sub" / "a.txt").unlink(missing_ok=True)
    proved = _git(repo, ["sparse-checkout", "set", "sub"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "filter.mine.smudge", "sudo reboot"])
    assert launch_block_reason("git read-tree --reset -u HEAD", repo) is not None
    assert launch_block_reason("git read-tree -m -u HEAD", repo) is None
    assert launch_block_reason("git sparse-checkout set sub", repo) is not None
    assert launch_block_reason("git sparse-checkout init", repo) is None
    _git(repo, ["sparse-checkout", "disable"])
    _git(repo, ["config", "filter.mine.smudge", "cat"])

    (repo / ".gitattributes").write_text("*.txt diff=mine\n", encoding="utf-8")
    text = repo / "text.sh"
    _marker_script(text, marker, body="cat")
    assert _git(repo, ["config", "diff.mine.textconv", str(text)]).returncode == 0
    (repo / "a.txt").write_text("needle\n", encoding="utf-8")
    proved = _git(repo, ["blame", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["blame", "--no-textconv", "a.txt"])
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["grep", "--textconv", "needle", "--", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["grep", "needle", "--", "a.txt"])
    assert not marker.exists(), missed.stderr
    _git(repo, ["config", "diff.mine.textconv", "sudo reboot"])
    assert launch_block_reason("git blame a.txt", repo) is not None
    assert launch_block_reason("git blame --no-textconv a.txt", repo) is None
    assert launch_block_reason("git grep --textconv needle", repo) is not None
    assert launch_block_reason("git grep needle", repo) is None
    assert launch_block_reason("git whatchanged -p -1", repo) is not None
    assert launch_block_reason("git whatchanged -1", repo) is None
    assert launch_block_reason("git format-patch -1 --stdout", repo) is None
    _git(repo, ["config", "--unset", "diff.mine.textconv"])

    external = repo / "ext.sh"
    _marker_script(external, marker, body="exit 0")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    marker.unlink(missing_ok=True)
    assert _git(repo, ["commit", "-m", "needle"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["-c", f"diff.external={external}", "log", "-p", "-1", "--ext-diff"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["-c", f"diff.external={external}", "log", "-p", "-1"])
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["-c", f"diff.external={external}", "show", "--ext-diff"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["-c", f"diff.external={external}", "format-patch", "-1", "--stdout", "--ext-diff"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / "a.txt").write_text("stashed\n", encoding="utf-8")
    assert _git(repo, ["stash", "push", "-m", "w"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["-c", f"diff.external={external}", "stash", "show", "-p", "--ext-diff"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["-c", f"diff.external={external}", "stash", "show", "-p"])
    assert not marker.exists(), missed.stderr
    _blocked("git -c diff.external=sudo log -p --ext-diff", repo)
    assert launch_block_reason("git -c diff.external=sudo log -p", repo) is None
    driver = repo / "drv.sh"
    _marker_script(driver, marker, body="exit 0")
    assert _git(repo, ["config", "diff.mine.command", str(driver)]).returncode == 0
    missed = _git(repo, ["log", "-p", "-1", "--ext-diff"])
    assert not marker.exists(), missed.stderr
    assert launch_block_reason("git -c diff.mine.command='sudo reboot' log -p --ext-diff", repo) is None


def test_hooks_receive_fsmonitor_and_editors(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "a"]).returncode == 0
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "b"]).returncode == 0

    _hook(repo, "post-index-change", marker)
    proved = _git(repo, ["add", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    # A clean index is not rewritten, so `git status` skips the hook. A newer
    # mtime makes status refresh the index and run `post-index-change`.
    tracked = repo / "a.txt"
    stat_now = tracked.stat()
    os.utime(tracked, (stat_now.st_atime, stat_now.st_mtime + 5))
    proved = _git(repo, ["status"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["diff"])
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["log", "-1"])
    assert not marker.exists(), missed.stderr
    (repo / ".git" / "hooks" / "post-index-change").write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    (repo / ".git" / "hooks" / "post-index-change").chmod(0o755)
    assert launch_block_reason("git add a.txt", repo) is not None
    assert launch_block_reason("git status", repo) is not None
    assert launch_block_reason("git diff", repo) is None
    (repo / ".git" / "hooks" / "post-index-change").unlink()

    _hook(repo, "reference-transaction", marker)
    proved = _git(repo, ["commit", "--allow-empty", "-m", "e"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["status"])
    assert not marker.exists(), missed.stderr
    (repo / ".git" / "hooks" / "reference-transaction").write_text("#!/bin/sh\nchmod 777 /\n", encoding="utf-8")
    (repo / ".git" / "hooks" / "reference-transaction").chmod(0o755)
    assert launch_block_reason("git commit -m m", repo) is not None
    assert launch_block_reason("git status", repo) is None
    (repo / ".git" / "hooks" / "reference-transaction").unlink()

    _hook(repo, "post-rewrite", marker)
    proved = _git(repo, ["commit", "--amend", "--allow-empty", "-m", "amended"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / ".git" / "hooks" / "post-rewrite").unlink()

    _hook(repo, "post-commit", marker)
    assert _git(repo, ["checkout", "-b", "side"]).returncode == 0
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    assert _git(repo, ["add", "c.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "c"]).returncode == 0
    marker.unlink(missing_ok=True)
    assert _git(repo, ["checkout", "-"]).returncode == 0
    proved = _git(repo, ["cherry-pick", "side"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / ".git" / "hooks" / "post-commit").write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    (repo / ".git" / "hooks" / "post-commit").chmod(0o755)
    assert launch_block_reason("git cherry-pick side", repo) is not None
    assert launch_block_reason("git cherry-pick -n side", repo) is None
    (repo / ".git" / "hooks" / "post-commit").unlink()

    _hook(repo, "prepare-commit-msg", marker)
    proved = _git(repo, ["revert", "--no-edit", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / ".git" / "hooks" / "prepare-commit-msg").unlink()

    _hook(repo, "post-checkout", marker)
    proved = _git(repo, ["worktree", "add", str(tmp_path / "wt"), "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / ".git" / "hooks" / "post-checkout").write_text("#!/bin/sh\nrm -rf /\n", encoding="utf-8")
    (repo / ".git" / "hooks" / "post-checkout").chmod(0o755)
    assert launch_block_reason(f"git worktree add {tmp_path / 'wt2'} HEAD", repo) is not None
    assert launch_block_reason("git worktree list", repo) is None
    (repo / ".git" / "hooks" / "post-checkout").unlink()

    template = tmp_path / "template" / "hooks"
    template.mkdir(parents=True)
    _marker_script(template / "post-checkout", marker, body="exit 0")
    src = tmp_path / "src"
    src.mkdir()
    assert _git(src, ["init"]).returncode == 0
    (src / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(src, ["add", "a.txt"]).returncode == 0
    assert _git(src, ["commit", "-m", "a"]).returncode == 0
    proved = _git(tmp_path, ["clone", "--template", str(tmp_path / "template"), str(src), str(tmp_path / "cloned")])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        tmp_path,
        ["clone", "--bare", "--template", str(tmp_path / "template"), str(src), str(tmp_path / "bareclone")],
    )
    assert not marker.exists(), missed.stderr
    (template / "post-checkout").write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    (template / "post-checkout").chmod(0o755)
    assert launch_block_reason(
        f"git clone --template {tmp_path / 'template'} {src} {tmp_path / 'blocked'}",
        tmp_path,
    ) is not None
    assert launch_block_reason(
        f"git clone --bare --template {tmp_path / 'template'} {src} {tmp_path / 'bare-ok'}",
        tmp_path,
    ) is None
    assert launch_block_reason(f"git init --template {tmp_path / 'template'} {tmp_path / 'inited'}", tmp_path) is None

    bare = tmp_path / "receive.git"
    assert _git(tmp_path, ["init", "--bare", str(bare)]).returncode == 0
    assert _git(repo, ["remote", "add", "origin", str(bare)]).returncode == 0
    assert _git(repo, ["push", "origin", "HEAD:main"]).returncode == 0 or _git(
        repo, ["push", "origin", "HEAD:master"]
    ).returncode == 0
    branch = _git(repo, ["branch", "--show-current"]).stdout.strip()
    _marker_script(bare / "hooks" / "pre-receive", marker, body="exit 0")
    (repo / "a.txt").write_text("pushed\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "push"]).returncode == 0
    missed = _git(repo, ["push", "--dry-run", "origin", f"HEAD:{branch}"])
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["push", "origin", f"HEAD:{branch}"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    other = tmp_path / "other"
    assert _git(tmp_path, ["clone", str(bare), str(other)]).returncode == 0
    (other / "a.txt").write_text("from-other\n", encoding="utf-8")
    assert _git(other, ["commit", "-am", "other"]).returncode == 0
    other_branch = _git(other, ["branch", "--show-current"]).stdout.strip()
    assert _git(other, ["push", "origin", f"HEAD:{other_branch}"]).returncode == 0
    marker.unlink(missing_ok=True)
    _hook(repo, "post-merge", marker)
    proved = _git(repo, ["pull", "--rebase", "origin", other_branch])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / ".git" / "hooks" / "post-merge").unlink()
    (bare / "hooks" / "pre-receive").write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    (bare / "hooks" / "pre-receive").chmod(0o755)
    nested = repo / "nested.git"
    assert _git(repo, ["init", "--bare", str(nested)]).returncode == 0
    (nested / "hooks" / "pre-receive").write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    (nested / "hooks" / "pre-receive").chmod(0o755)
    assert launch_block_reason("git push nested.git HEAD:main", repo) is not None
    assert launch_block_reason("git push --dry-run nested.git HEAD:main", repo) is None
    assert launch_block_reason(f"git push {bare} HEAD:{branch}", repo) is None

    post_merge = repo / ".git" / "hooks" / "post-merge"
    post_merge.write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    post_merge.chmod(0o755)
    assert launch_block_reason("git pull --rebase origin " + branch, repo) is not None
    assert launch_block_reason("git pull origin " + branch, repo) is not None
    post_merge.unlink()

    watch = repo / "watch.sh"
    _marker_script(watch, marker, body="exit 0")
    (repo / "n.txt").write_text("n\n", encoding="utf-8")
    proved = _git(repo, ["-c", f"core.fsmonitor={watch}", "add", "n.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["-c", f"core.fsmonitor={watch}", "log", "-1"])
    assert not marker.exists(), missed.stderr
    _blocked("git -c core.fsmonitor=sudo add n.txt", repo)
    assert launch_block_reason("git -c core.fsmonitor=sudo log -1", repo) is None

    assert _git(repo, ["reset", "HEAD"]).returncode == 0
    editor = repo / "edit.sh"
    editor.write_text("#!/bin/sh\nprintf 'edit %s\\n' \"$(git rev-parse HEAD)\" > \"$1\"\n", encoding="utf-8")
    editor.chmod(0o755)
    started = _git(repo, ["rebase", "-i", "HEAD~1"], GIT_SEQUENCE_EDITOR=str(editor))
    assert started.returncode == 0, started.stderr
    seq = repo / "seq.sh"
    _marker_script(seq, marker, body="exit 0")
    proved = _git(repo, ["rebase", "--edit-todo"], GIT_SEQUENCE_EDITOR=str(seq))
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["rebase", "--abort"])
    _blocked("GIT_SEQUENCE_EDITOR=sudo git rebase --edit-todo", repo)
    assert launch_block_reason("git -c commit.gpgsign=true -c gpg.program=sudo rebase --edit-todo", repo) is None


def test_am_three_way_and_stash_apply_run_merge_driver(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "base"]).returncode == 0
    driver = repo / "drv.sh"
    _marker_script(driver, marker, body="exit 0")
    assert _git(repo, ["config", "merge.filfre.name", "filfre"]).returncode == 0
    assert _git(repo, ["config", "merge.filfre.driver", f"{driver} %A %O %B"]).returncode == 0
    (repo / ".gitattributes").write_text("a.txt merge=filfre\n", encoding="utf-8")
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    assert _git(repo, ["commit", "-m", "attr"]).returncode == 0
    (repo / "a.txt").write_text("stashed\n", encoding="utf-8")
    assert _git(repo, ["stash", "push", "-m", "w"]).returncode == 0
    marker.unlink(missing_ok=True)
    (repo / "a.txt").write_text("committed\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "committed"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["stash", "apply"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _git(repo, ["config", "merge.filfre.driver", "sudo reboot %A %O %B"])
    assert launch_block_reason("git stash apply", repo) is not None
    assert launch_block_reason("git stash pop", repo) is not None
    assert launch_block_reason("git am patch", repo) is None
    assert launch_block_reason("git am -3 patch", repo) is not None
    assert launch_block_reason("git am --3way patch", repo) is not None

    src = tmp_path / "src"
    src.mkdir()
    assert _git(src, ["init"]).returncode == 0
    (src / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(src, ["add", "a.txt"]).returncode == 0
    assert _git(src, ["commit", "-m", "base"]).returncode == 0
    (src / "a.txt").write_text("patched\n", encoding="utf-8")
    assert _git(src, ["commit", "-am", "patched"]).returncode == 0
    assert _git(src, ["format-patch", "-1", "-o", str(tmp_path / "patches")]).returncode == 0
    patch = next((tmp_path / "patches").glob("*.patch"))
    am = tmp_path / "am"
    am.mkdir()
    assert _git(am, ["init"]).returncode == 0
    (am / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(am, ["add", "a.txt"]).returncode == 0
    assert _git(am, ["commit", "-m", "base"]).returncode == 0
    (am / "a.txt").write_text("local\n", encoding="utf-8")
    assert _git(am, ["commit", "-am", "local"]).returncode == 0
    _marker_script(am / "drv.sh", marker, body="exit 0")
    assert _git(am, ["config", "merge.filfre.name", "filfre"]).returncode == 0
    assert _git(am, ["config", "merge.filfre.driver", f"{am / 'drv.sh'} %A %O %B"]).returncode == 0
    (am / ".gitattributes").write_text("*.txt merge=filfre\n", encoding="utf-8")
    assert _git(am, ["add", ".gitattributes"]).returncode == 0
    assert _git(am, ["commit", "-m", "attr"]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(am, ["am", str(patch)])
    assert not marker.exists(), missed.stderr
    _git(am, ["am", "--abort"])
    proved = _git(am, ["am", "-3", str(patch)])
    assert marker.exists(), proved.stderr


def test_proxy_pager_helpers_and_more_filters(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "file.txt").write_text("hello\n", encoding="utf-8")
    assert _git(repo, ["add", "file.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "init"]).returncode == 0

    proved = _git(repo, ["grep", f"-Otouch {marker}", "hello"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["grep", f"--open-files-in-pager=touch {marker}", "hello"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["grep", f"-Otouch {marker}", "no-such-needle"])
    assert not marker.exists(), missed.stderr
    _blocked(f"git grep -O'sudo reboot' hello", repo)
    _blocked("git grep --open-files-in-pager='rm -rf /' hello", repo)
    _blocked("git grep -nO'chmod 777 /' hello", repo)
    echoed = execute_shell_command("git grep hello", work_dir=repo, timeout=5)
    assert echoed.exit_code != 126

    watch = f"touch {marker}"
    for args in (
        ["-c", f"core.fsmonitor={watch}", "update-index", "--refresh"],
        ["-c", f"core.fsmonitor={watch}", "diff-files"],
        ["-c", f"core.fsmonitor={watch}", "diff-index", "HEAD"],
        ["-c", f"core.fsmonitor={watch}", "grep", "hello"],
        ["-c", f"core.fsmonitor={watch}", "blame", "file.txt"],
        ["-c", f"core.fsmonitor={watch}", "annotate", "file.txt"],
        ["-c", f"core.fsmonitor={watch}", "checkout-index", "-f", "--", "file.txt"],
        ["-c", f"core.fsmonitor={watch}", "mv", "file.txt", "moved.txt"],
        ["-c", f"core.fsmonitor={watch}", "mv", "moved.txt", "file.txt"],
        ["-c", f"core.fsmonitor={watch}", "rm", "-f", "file.txt"],
    ):
        marker.unlink(missing_ok=True)
        proved = _git(repo, args)
        assert marker.exists(), (args, proved.stderr)
    assert _git(repo, ["checkout", "HEAD", "--", "file.txt"]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(repo, ["-c", f"core.fsmonitor={watch}", "show", "HEAD"])
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["-c", f"core.fsmonitor={watch}", "log", "-1"])
    assert not marker.exists(), missed.stderr
    _blocked("git -c core.fsmonitor=sudo grep hello", repo)
    _blocked("git -c core.fsmonitor='rm -rf /' blame file.txt", repo)
    _blocked("git -c core.fsmonitor='chmod 777 /' update-index --refresh", repo)
    assert launch_block_reason("git -c core.fsmonitor=sudo show HEAD", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo log -1", repo) is None

    (repo / "file.txt").write_text("hello\nchanged\n", encoding="utf-8")
    edit_env = {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "TERM": "dumb",
    }
    proved = _run(
        ["git", "-c", "color.ui=always", "-c", f"interactive.diffFilter=touch {marker}", "add", "-p"],
        repo,
        edit_env,
        stdin="q\n",
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(
        ["git", "-c", "color.ui=always", "-c", f"interactive.diffFilter=touch {marker}", "commit", "--patch", "-m", "x"],
        repo,
        edit_env,
        stdin="q\n",
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _run(
        ["git", "-c", "color.ui=never", "-c", f"interactive.diffFilter=touch {marker}", "add", "-p"],
        repo,
        edit_env,
        stdin="q\n",
    )
    assert not marker.exists(), missed.stderr
    missed = _run(
        ["git", "-c", "color.ui=always", "-c", f"interactive.diffFilter=touch {marker}", "add", "file.txt"],
        repo,
        edit_env,
    )
    assert not marker.exists(), missed.stderr
    _blocked("git -c color.ui=always -c interactive.diffFilter='sudo reboot' add -p", repo)
    _blocked("git -c color.ui=always -c interactive.diffFilter='chmod 777 /' commit -p -m m", repo)
    assert launch_block_reason("git -c color.ui=never -c interactive.diffFilter=sudo add -p", repo) is None
    assert launch_block_reason("git -c color.ui=always -c interactive.diffFilter=sudo add file.txt", repo) is None

    proved = _git(repo, ["ls-remote", "git@127.0.0.1:nope.git"], GIT_SSH_COMMAND=f"touch {marker}")
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(
        repo,
        ["archive", "--remote=ssh://127.0.0.1/nope.git", "HEAD"],
        GIT_SSH_COMMAND=f"touch {marker}",
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["status"], GIT_SSH_COMMAND=f"touch {marker}")
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["archive", "--format=tar", "HEAD"], GIT_SSH_COMMAND=f"touch {marker}")
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["archive", f"--remote={repo}", "HEAD"], GIT_SSH_COMMAND=f"touch {marker}")
    assert not marker.exists(), missed.stderr
    ssh = tmp_path / "ssh.sh"
    ssh.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n", encoding="utf-8")
    ssh.chmod(0o755)
    proved = _git(repo, ["ls-remote", "ssh://127.0.0.1/nope.git"], GIT_SSH=str(ssh))
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        repo,
        ["ls-remote", "ssh://127.0.0.1/nope.git"],
        GIT_SSH=str(ssh),
        GIT_SSH_COMMAND="true",
    )
    assert not marker.exists(), missed.stderr
    _blocked("GIT_SSH_COMMAND='sudo reboot' git ls-remote git@127.0.0.1:nope.git", repo)
    _blocked("GIT_SSH_COMMAND='rm -rf /' git archive --remote=git@127.0.0.1:nope.git HEAD", repo)
    _blocked("GIT_SSH=sudo git fetch-pack git@127.0.0.1:nope.git", repo)
    assert launch_block_reason("GIT_SSH_COMMAND=sudo git status", repo) is None
    assert launch_block_reason("GIT_SSH_COMMAND=sudo git archive --format=tar HEAD", repo) is None
    assert launch_block_reason(
        "GIT_SSH_COMMAND=true git -c core.sshCommand='sudo reboot' ls-remote git@127.0.0.1:nope.git",
        repo,
    ) is None

    proxy = tmp_path / "proxy.sh"
    proxy.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n", encoding="utf-8")
    proxy.chmod(0o755)
    proved = _git(repo, ["-c", f"core.gitProxy={proxy}", "ls-remote", "git://127.0.0.1/nope.git"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["fetch", "git://127.0.0.1/nope.git"], GIT_PROXY_COMMAND=str(proxy))
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(
        repo,
        ["-c", f"core.gitProxy={proxy} for 0.0.1", "ls-remote", "git://127.0.0.1/nope.git"],
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        repo,
        ["-c", f"core.gitProxy={proxy} for example.com", "ls-remote", "git://127.0.0.1/nope.git"],
    )
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["-c", f"core.gitProxy={proxy}", "ls-remote", "."])
    assert not marker.exists(), missed.stderr
    missed = _git(
        repo,
        ["-c", f"core.gitProxy={proxy}", "ls-remote", "git://127.0.0.1/nope.git"],
        GIT_PROXY_COMMAND="",
    )
    assert not marker.exists(), missed.stderr
    _blocked("git -c core.gitProxy=sudo ls-remote git://example.com/a.git", repo)
    _blocked("GIT_PROXY_COMMAND=/usr/bin/sudo git clone git://example.com/a.git dest", repo)
    assert launch_block_reason("git -c core.gitProxy=sudo status", repo) is None
    assert launch_block_reason("git -c core.gitProxy=sudo ls-remote .", repo) is None
    assert launch_block_reason(
        "git -c core.gitProxy='sudo for example.com' ls-remote git://127.0.0.1/a.git", repo
    ) is None
    assert launch_block_reason(
        "git -c core.gitProxy='rm -rf /' ls-remote git://example.com/a.git", repo
    ) is None

    assert _git(repo, ["config", "gpg.format", "ssh"]).returncode == 0
    assert _git(repo, ["config", "gpg.ssh.defaultKeyCommand", f"touch {marker}"]).returncode == 0
    proved = _git(repo, ["commit", "--allow-empty", "-S", "-m", "signed"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["-c", "commit.gpgsign=true", "commit", "--allow-empty", "-m", "signed2"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["tag", "-s", "-m", "t", "v1"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(
        repo,
        ["-c", "user.signingkey=abc", "-c", "gpg.ssh.program=true", "commit", "--allow-empty", "-S", "-m", "keyed"],
    )
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["commit", "--allow-empty", "-m", "plain"])
    assert not marker.exists(), missed.stderr
    missed = _git(
        repo,
        ["-c", "gpg.format=openpgp", "-c", "gpg.program=true", "commit", "--allow-empty", "-S", "-m", "pgp"],
    )
    assert not marker.exists(), missed.stderr
    _blocked(
        "git -c gpg.format=ssh -c gpg.ssh.defaultKeyCommand='sudo reboot' commit -S -m m",
        repo,
    )
    _blocked(
        "git -c gpg.format=ssh -c gpg.ssh.defaultKeyCommand='rm -rf /' tag -s -m t v2",
        repo,
    )
    assert launch_block_reason(
        "git -c gpg.format=ssh -c user.signingkey=abc -c gpg.ssh.defaultKeyCommand=sudo commit -S -m m",
        repo,
    ) is None
    assert launch_block_reason(
        "git -c gpg.format=ssh -c gpg.ssh.defaultKeyCommand=sudo commit -m m", repo
    ) is None
    _git(repo, ["config", "--unset", "gpg.format"])
    _git(repo, ["config", "--unset", "gpg.ssh.defaultKeyCommand"])

    bare = tmp_path / "bare.git"
    assert _git(repo, ["init", "--bare", str(bare)]).returncode == 0
    branch = _git(repo, ["branch", "--show-current"]).stdout.strip()
    assert _git(repo, ["remote", "add", "origin", str(bare)]).returncode == 0
    assert _git(repo, ["push", "origin", f"HEAD:refs/heads/{branch}"]).returncode == 0
    client = tmp_path / "client"
    assert _git(repo, ["clone", str(bare), str(client)]).returncode == 0
    helper = tmp_path / "upload.sh"
    helper.write_text(
        f"#!/bin/sh\ntouch {marker}\nexec git-upload-pack \"$@\"\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    assert _git(client, ["config", "remote.origin.uploadpack", str(helper)]).returncode == 0
    proved = _git(client, ["fetch", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["fetch"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["pull", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["ls-remote", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["ls-remote"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(client, ["fetch", str(bare)])
    assert not marker.exists(), missed.stderr
    assert _git(client, ["config", "remote.origin.uploadpack", f"touch {marker}"]).returncode == 0
    proved = _git(client, ["fetch", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(client, ["config", "remote.origin.url", "ssh://127.0.0.1:1/nope.git"]).returncode == 0
    missed = _git(client, ["fetch", "origin"])
    assert not marker.exists(), missed.stderr
    assert _git(client, ["config", "remote.origin.url", str(bare)]).returncode == 0
    assert _git(client, ["config", "remote.origin.uploadpack", "sudo reboot"]).returncode == 0
    assert launch_block_reason("git fetch origin", client) is not None
    assert launch_block_reason("git pull", client) is not None
    assert launch_block_reason("git ls-remote", client) is not None
    assert launch_block_reason("git fetch " + str(bare), client) is None
    assert launch_block_reason("git status", client) is None
    _blocked("git fetch --upload-pack='chmod 777 /' " + str(bare), client)
    assert _git(client, ["config", "--unset", "remote.origin.uploadpack"]).returncode == 0

    recv = tmp_path / "recv.sh"
    recv.write_text(
        f"#!/bin/sh\ntouch {marker}\nexec git-receive-pack \"$@\"\n",
        encoding="utf-8",
    )
    recv.chmod(0o755)
    assert _git(client, ["config", "remote.origin.receivepack", str(recv)]).returncode == 0
    (client / "z.txt").write_text("z\n", encoding="utf-8")
    assert _git(client, ["add", "z.txt"]).returncode == 0
    assert _git(client, ["commit", "-m", "z"]).returncode == 0
    proved = _git(client, ["push", "origin", f"HEAD:refs/heads/{branch}"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["push", "--dry-run", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(client, ["config", "remote.origin.receivepack", f"touch {marker}"]).returncode == 0
    proved = _git(client, ["push", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(client, ["config", "remote.origin.url", "ssh://127.0.0.1:1/nope.git"]).returncode == 0
    missed = _git(client, ["push", "origin"])
    assert not marker.exists(), missed.stderr
    assert _git(client, ["config", "remote.origin.url", str(bare)]).returncode == 0
    assert _git(client, ["config", "remote.origin.receivepack", "sudo reboot"]).returncode == 0
    assert launch_block_reason("git push origin", client) is not None
    assert launch_block_reason("git push --dry-run", client) is not None
    assert launch_block_reason("git push git@127.0.0.1:nope.git", client) is None
    _blocked("git push --receive-pack='rm -rf /' " + str(bare), client)

    filtered = tmp_path / "filtered"
    filtered.mkdir()
    assert _git(filtered, ["init"]).returncode == 0
    (filtered / "file.txt").write_text("hello\n", encoding="utf-8")
    assert _git(filtered, ["add", "file.txt"]).returncode == 0
    assert _git(filtered, ["commit", "-m", "init"]).returncode == 0
    smudge = filtered / "smudge.sh"
    _marker_script(smudge, marker)
    assert _git(filtered, ["config", "filter.f.clean", "cat"]).returncode == 0
    assert _git(filtered, ["config", "filter.f.smudge", str(smudge)]).returncode == 0
    (filtered / ".gitattributes").write_text("*.txt filter=f\n", encoding="utf-8")
    assert _git(filtered, ["add", ".gitattributes"]).returncode == 0
    marker.unlink(missing_ok=True)
    assert _git(filtered, ["commit", "-m", "attr"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(filtered, ["cat-file", "--filters", "HEAD:file.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(filtered, ["cat-file", "-p", "HEAD:file.txt"])
    assert not marker.exists(), missed.stderr
    missed = _run(
        ["git", "cat-file", "--batch", "--filters"],
        filtered,
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        },
        stdin="HEAD:file.txt\n",
    )
    assert not marker.exists(), missed.stderr
    _git(filtered, ["config", "filter.f.smudge", "sudo reboot"])
    assert launch_block_reason("git cat-file --filters HEAD:file.txt", filtered) is not None
    assert launch_block_reason("git cat-file -p HEAD:file.txt", filtered) is None
    assert launch_block_reason("git cat-file --batch --filters", filtered) is None
    _git(filtered, ["config", "filter.f.smudge", "cat"])

    text = filtered / "text.sh"
    _marker_script(text, marker, body="cat")
    assert _git(filtered, ["config", "diff.mine.textconv", str(text)]).returncode == 0
    (filtered / ".gitattributes").write_text("*.txt diff=mine\n", encoding="utf-8")
    proved = _git(filtered, ["cat-file", "--textconv", "HEAD:file.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (filtered / "file.txt").write_text("hello\nnext\n", encoding="utf-8")
    assert _git(filtered, ["commit", "-am", "next"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _whatchanged(filtered, ["-p", "-1"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _whatchanged(filtered, ["-1"])
    assert not marker.exists(), missed.stderr
    missed = _git(filtered, ["format-patch", "-1", "--stdout"])
    assert not marker.exists(), missed.stderr
    (filtered / "file.txt").write_text("hello\nchanged\n", encoding="utf-8")
    proved = _git(filtered, ["diff-index", "-p", "--textconv", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(filtered, ["diff-index", "--textconv", "HEAD"])
    assert not marker.exists(), missed.stderr
    missed = _git(filtered, ["diff-index", "-p", "HEAD"])
    assert not marker.exists(), missed.stderr
    missed = _git(filtered, ["diff-files", "--textconv"])
    assert not marker.exists(), missed.stderr
    missed = _git(filtered, ["diff-files", "-p"])
    assert not marker.exists(), missed.stderr
    proved = _git(filtered, ["diff-files", "-p", "--textconv"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(filtered, ["diff-tree", "-p", "--textconv", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(filtered, ["diff-tree", "-p", "HEAD"])
    assert not marker.exists(), missed.stderr
    missed = _git(filtered, ["diff-tree", "--textconv", "HEAD"])
    assert not marker.exists(), missed.stderr
    _git(filtered, ["config", "diff.mine.textconv", "sudo reboot"])
    assert launch_block_reason("git cat-file --textconv HEAD:file.txt", filtered) is not None
    assert launch_block_reason("git whatchanged -p -1", filtered) is not None
    assert launch_block_reason("git whatchanged --i-still-use-this -p -1", filtered) is not None
    assert launch_block_reason("git whatchanged -1", filtered) is None
    assert launch_block_reason("git whatchanged --i-still-use-this -1", filtered) is None
    assert launch_block_reason("git format-patch -1 --stdout", filtered) is None
    assert launch_block_reason("git diff-index -p --textconv HEAD", filtered) is not None
    assert launch_block_reason("git diff-index -p HEAD", filtered) is None
    assert launch_block_reason("git diff-files --textconv", filtered) is None
    assert launch_block_reason("git diff-files -p", filtered) is None
    assert launch_block_reason("git diff-files -p --textconv", filtered) is not None
    assert launch_block_reason("git diff-tree -p --textconv HEAD", filtered) is not None
    assert launch_block_reason("git diff-tree -p HEAD", filtered) is None


def test_add_edit_runs_the_editor(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    other = tmp_path / "other"
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "one"]).returncode == 0
    editor = repo / "edit.sh"
    _marker_script(editor, marker, body="exit 0")
    decoy = repo / "decoy.sh"
    _marker_script(decoy, other, body="exit 0")

    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    proved = _git(repo, ["add", "-e", "a.txt"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / "a.txt").write_text("three\n", encoding="utf-8")
    proved = _git(repo, ["add", "--edit", "a.txt"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / "a.txt").write_text("four\n", encoding="utf-8")
    proved = _git(repo, ["add", "-ue", "a.txt"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / "a.txt").write_text("five\n", encoding="utf-8")
    proved = _git(repo, ["add", "-eA"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()
    (repo / "a.txt").write_text("six\n", encoding="utf-8")
    proved = _git(repo, ["add", "--chmod=+x", "-e", "a.txt"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()

    # An empty patch still opens the editor. Git aborts after it returns.
    proved = _git(repo, ["add", "-e", "a.txt"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()

    missed = _git(repo, ["add", "--no-edit", "a.txt"], GIT_EDITOR=str(editor))
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["add", "-e", "--no-edit", "a.txt"], GIT_EDITOR=str(editor))
    assert not marker.exists(), missed.stderr
    (repo / "a.txt").write_text("seven\n", encoding="utf-8")
    proved = _git(repo, ["add", "--no-edit", "-e", "a.txt"], GIT_EDITOR=str(editor))
    assert marker.exists(), proved.stderr
    marker.unlink()

    missed = _git(repo, ["add", "-e", "a.txt"], VISUAL=str(editor), TERM="dumb")
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["add", "-e", "a.txt"], EDITOR=str(editor), TERM="dumb")
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["config", "core.editor", str(editor)]).returncode == 0
    proved = _git(repo, ["add", "-e", "a.txt"], EDITOR=str(decoy), TERM="dumb")
    assert marker.exists() and not other.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["add", "-e", "a.txt"], GIT_EDITOR=str(decoy))
    assert other.exists() and not marker.exists(), proved.stderr
    other.unlink()
    missed = _git(repo, ["add", "-e", "a.txt"], GIT_EDITOR="")
    assert not marker.exists(), missed.stderr

    _blocked("GIT_EDITOR='sudo reboot' git add -e a.txt", repo)
    _blocked("GIT_EDITOR='rm -rf /' git add --edit a.txt", repo)
    _blocked("GIT_EDITOR='chmod 777 /' git add -ue a.txt", repo)
    _blocked("EDITOR='sudo reboot' git add -e a.txt", repo)
    _blocked("git -c core.editor='sudo reboot' add --edit a.txt", repo)
    assert launch_block_reason("GIT_EDITOR=sudo git add a.txt", repo) is None
    assert launch_block_reason("GIT_EDITOR=sudo git add --no-edit a.txt", repo) is None
    assert launch_block_reason("GIT_EDITOR=sudo git add -e --no-edit a.txt", repo) is None
    assert launch_block_reason("VISUAL=sudo git add -e a.txt", repo) is None
    assert launch_block_reason("GIT_EDITOR= git -c core.editor='sudo reboot' add -e a.txt", repo) is None
    _git(repo, ["config", "core.editor", "sudo reboot"])
    assert launch_block_reason("git add -e a.txt", repo) is not None
    assert launch_block_reason("git add a.txt", repo) is None


def test_apply_three_way_runs_the_merge_driver(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    src = tmp_path / "src"
    src.mkdir()
    assert _git(src, ["init"]).returncode == 0
    (src / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(src, ["add", "a.txt"]).returncode == 0
    assert _git(src, ["commit", "-m", "base"]).returncode == 0
    (src / "a.txt").write_text("patched\n", encoding="utf-8")
    assert _git(src, ["commit", "-am", "patched"]).returncode == 0
    patches = tmp_path / "patches"
    assert _git(src, ["format-patch", "-1", "-o", str(patches)]).returncode == 0
    patch = next(patches.glob("*.patch"))

    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "base"]).returncode == 0
    (repo / "a.txt").write_text("local\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "local"]).returncode == 0
    driver = repo / "drv.sh"
    _marker_script(driver, marker, body="exit 0")
    assert _git(repo, ["config", "merge.filfre.name", "filfre"]).returncode == 0
    assert _git(repo, ["config", "merge.filfre.driver", f"{driver} %A %O %B"]).returncode == 0
    (repo / ".gitattributes").write_text("a.txt merge=filfre\n", encoding="utf-8")
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    assert _git(repo, ["commit", "-m", "attr"]).returncode == 0

    missed = _git(repo, ["apply", str(patch)])
    assert not marker.exists(), missed.stderr
    assert _git(repo, ["checkout", "-f", "HEAD"]).returncode == 0
    proved = _git(repo, ["apply", "--3way", str(patch)])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["checkout", "-f", "HEAD"]).returncode == 0
    proved = _git(repo, ["apply", "-3", str(patch)])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["checkout", "-f", "HEAD"]).returncode == 0
    missed = _git(repo, ["apply", "--3way", "--no-3way", str(patch)])
    assert not marker.exists(), missed.stderr

    clean = tmp_path / "clean"
    clean.mkdir()
    assert _git(clean, ["init"]).returncode == 0
    (clean / "a.txt").write_text("base\n", encoding="utf-8")
    assert _git(clean, ["add", "a.txt"]).returncode == 0
    assert _git(clean, ["commit", "-m", "base"]).returncode == 0
    _marker_script(clean / "drv.sh", marker, body="exit 0")
    assert _git(clean, ["config", "merge.filfre.name", "filfre"]).returncode == 0
    assert _git(clean, ["config", "merge.filfre.driver", f"{clean / 'drv.sh'} %A %O %B"]).returncode == 0
    (clean / ".gitattributes").write_text("a.txt merge=filfre\n", encoding="utf-8")
    assert _git(clean, ["add", ".gitattributes"]).returncode == 0
    assert _git(clean, ["commit", "-m", "attr"]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(clean, ["apply", "--3way", str(patch)])
    assert not marker.exists(), missed.stderr

    _git(repo, ["config", "merge.filfre.driver", "sudo reboot %A %O %B"])
    assert launch_block_reason(f"git apply --3way {patch}", repo) is not None
    assert launch_block_reason(f"git apply -3 {patch}", repo) is not None
    assert launch_block_reason(f"git apply --no-3way -3 {patch}", repo) is not None
    assert launch_block_reason(f"git apply {patch}", repo) is None
    assert launch_block_reason(f"git apply --3way --no-3way {patch}", repo) is None
    _blocked(f"git apply --3way {patch}", repo)
    _blocked(f"git apply -3 {patch}", repo)


def _branch(repo: Path) -> str:
    shown = _git(repo, ["branch", "--show-current"])
    assert shown.returncode == 0, shown.stderr
    return shown.stdout.strip()


def _alt(repo: Path, value: str) -> None:
    wrote = _git(repo, ["config", "core.alternateRefsCommand", value])
    assert wrote.returncode == 0, wrote.stderr


def test_alternate_refs_command_runs_for_fetch_and_push(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    script = tmp_path / "alt.sh"
    _marker_script(script, marker, body="exit 0")
    other = tmp_path / "other"
    other.mkdir()
    assert _git(other, ["init"]).returncode == 0
    (other / "f.txt").write_text("f\n", encoding="utf-8")
    assert _git(other, ["add", "f.txt"]).returncode == 0
    assert _git(other, ["commit", "-m", "f"]).returncode == 0
    src = tmp_path / "src"
    src.mkdir()
    assert _git(src, ["init"]).returncode == 0
    (src / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(src, ["add", "a.txt"]).returncode == 0
    assert _git(src, ["commit", "-m", "a"]).returncode == 0
    branch = _branch(src)
    objects = other / ".git" / "objects"
    alt_file = src / ".git" / "objects" / "info" / "alternates"
    alt_file.write_text(str(objects) + "\n", encoding="utf-8")

    _alt(src, str(script))
    proved = _git(src, ["rev-list", "--alternate-refs"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(src, ["rev-list", "--all"])
    assert not marker.exists(), missed.stderr
    proved = _git(src, ["fetch", str(other)])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(src, ["fetch", "--dry-run", str(other)])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(src, ["fetch-pack", str(other), f"refs/heads/{_branch(other)}"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(src, ["remote", "update"])
    assert not marker.exists(), missed.stderr
    assert _git(src, ["remote", "add", "other", str(other)]).returncode == 0
    proved = _git(src, ["remote", "update"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(src, ["pull", "--no-rebase", "other", _branch(other)])
    assert marker.exists(), proved.stderr
    marker.unlink()

    relative = os.path.relpath(objects, src / ".git" / "objects")
    alt_file.write_text(relative + "\n", encoding="utf-8")
    proved = _git(src, ["rev-list", "--alternate-refs"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    alt_file.write_text(f'"{objects}"\n', encoding="utf-8")
    proved = _git(src, ["rev-list", "--alternate-refs"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    alt_file.write_text("# comment\n\n", encoding="utf-8")
    missed = _git(src, ["rev-list", "--alternate-refs"])
    assert not marker.exists(), missed.stderr
    alt_file.write_text(str(src / ".git" / "objects") + "\n", encoding="utf-8")
    missed = _git(src, ["rev-list", "--alternate-refs"])
    assert not marker.exists(), missed.stderr
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    alt_file.write_text(str(plain) + "\n", encoding="utf-8")
    missed = _git(src, ["rev-list", "--alternate-refs"])
    assert not marker.exists(), missed.stderr

    alt_file.write_text(str(objects) + "\n", encoding="utf-8")
    _alt(src, "sudo reboot")
    blocked = launch_block_reason("git rev-list --alternate-refs", src)
    assert blocked is not None and "备用引用" in blocked
    assert launch_block_reason("git -c core.alternateRefsCommand=sudo rev-list --alternate-refs", src) is not None
    assert launch_block_reason("git rev-list --all", src) is None
    assert launch_block_reason("git status", src) is None
    assert launch_block_reason("git fetch ../missing", src) is not None
    assert launch_block_reason("git fetch-pack ../missing HEAD", src) is not None
    assert launch_block_reason("git pull other main", src) is not None
    assert launch_block_reason("git remote update", src) is not None
    assert launch_block_reason("git remote update nope", src) is None
    _blocked("git rev-list --alternate-refs", src)
    _blocked("git fetch ../missing", src)
    _blocked("git remote update", src)
    alt_file.write_text("# gone\n", encoding="utf-8")
    assert launch_block_reason("git rev-list --alternate-refs", src) is None
    assert launch_block_reason("git fetch ../missing", src) is None
    assert launch_block_reason("git remote update", src) is None
    alt_file.unlink()
    assert launch_block_reason("git rev-list --alternate-refs", src) is None
    alt_file.write_text(str(objects) + "\n", encoding="utf-8")
    alt_file.unlink()
    alt_file.symlink_to(tmp_path / "missing-alternates")
    reason = launch_block_reason("git rev-list --alternate-refs", src)
    assert reason is not None and "符号链接" in reason
    alt_file.unlink()

    bare = tmp_path / "dest.git"
    bare.mkdir()
    assert _git(bare, ["init", "--bare"]).returncode == 0
    _alt(bare, str(script))
    ref = f"HEAD:refs/heads/{branch}"
    proved = _git(src, ["push", str(bare), ref])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(src, ["push", str(bare), ref])
    assert not marker.exists(), missed.stderr
    _alt(bare, "sudo reboot")
    assert launch_block_reason(f"cd src && git push ../dest.git {ref}", tmp_path) is None
    (src / "a.txt").write_text("b\n", encoding="utf-8")
    assert _git(src, ["commit", "-am", "b"]).returncode == 0
    assert launch_block_reason(f"cd src && git push ../dest.git {ref}", tmp_path) is not None
    _blocked(f"cd src && git push ../dest.git {ref}", tmp_path)
    _alt(bare, str(script))
    proved = _git(src, ["push", str(bare), ref])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (src / "a.txt").write_text("c\n", encoding="utf-8")
    assert _git(src, ["commit", "-am", "c"]).returncode == 0
    missed = _git(src, ["push", "--dry-run", str(bare), ref])
    assert not marker.exists(), missed.stderr
    _alt(bare, "rm -rf /")
    assert launch_block_reason(f"cd src && git push --dry-run ../dest.git {ref}", tmp_path) is None
    _alt(bare, str(script))
    assert _git(src, ["branch", "extra"]).returncode == 0
    proved = _git(src, ["push", str(bare), "extra:refs/heads/extra"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(src, ["push", str(bare), ":refs/heads/extra"])
    assert not marker.exists(), missed.stderr
    _alt(bare, "chmod 777 /")
    assert launch_block_reason("cd src && git push ../dest.git :refs/heads/extra", tmp_path) is None
    assert launch_block_reason("cd src && git push --delete ../dest.git extra", tmp_path) is None
    # `other` is configured, so this path is not the central remote. The
    # branch is behind, and `simple` then pushes it like `current`.
    _alt(bare, "sudo reboot")
    assert launch_block_reason("cd src && git push ../dest.git", tmp_path) is not None
    _alt(bare, str(script))
    proved = _git(src, ["push", str(bare)])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _alt(bare, "sudo reboot")
    assert launch_block_reason("cd src && git push ../dest.git", tmp_path) is None
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert _git(fresh, ["init"]).returncode == 0
    (fresh / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(fresh, ["add", "a.txt"]).returncode == 0
    assert _git(fresh, ["commit", "-m", "a"]).returncode == 0
    _alt(bare, str(script))
    missed = _git(fresh, ["push", str(bare)])
    assert not marker.exists(), missed.stderr
    _alt(bare, "sudo reboot")
    assert launch_block_reason("cd fresh && git push ../dest.git", tmp_path) is None
    empty = tmp_path / "empty.git"
    empty.mkdir()
    assert _git(empty, ["init", "--bare"]).returncode == 0
    _git(fresh, ["config", "push.default", "current"])
    _alt(empty, "sudo reboot")
    assert launch_block_reason("cd fresh && git push ../empty.git", tmp_path) is not None
    _alt(empty, str(script))
    proved = _git(fresh, ["push", str(empty)])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(fresh, ["push", str(empty)])
    assert not marker.exists(), missed.stderr
    _alt(empty, "sudo reboot")
    assert launch_block_reason("cd fresh && git push ../empty.git", tmp_path) is None
    _git(src, ["config", f"branch.{branch}.merge", "refs/heads/topic"])
    _alt(other, str(script))
    missed = _git(src, ["push", "other"])
    assert not marker.exists(), missed.stderr
    _alt(other, "sudo reboot")
    assert launch_block_reason("cd src && git push other", tmp_path) is None

    _git(bare, ["config", "--unset", "core.alternateRefsCommand"])
    marker.unlink(missing_ok=True)
    missed = _git(src, ["-c", f"core.alternateRefsCommand={script}", "push", str(bare), ref])
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(
        f"cd src && git -c core.alternateRefsCommand=sudo push ../dest.git {ref}",
        tmp_path,
    ) is None
    _alt(src, "sudo reboot")
    assert launch_block_reason(f"cd src && git push ../dest.git {ref}", tmp_path) is None
    _git(src, ["config", "--unset", "core.alternateRefsCommand"])

    _alt(bare, str(script))
    proved = _git(src, ["push", f"file://{bare}", "HEAD:refs/heads/via-file"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    nb = tmp_path / "nb"
    nb.mkdir()
    assert _git(nb, ["init"]).returncode == 0
    assert _git(nb, ["config", "receive.denyCurrentBranch", "ignore"]).returncode == 0
    _alt(nb, str(script))
    proved = _git(src, ["push", str(nb), ref])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _alt(nb, "sudo reboot")
    assert launch_block_reason("git receive-pack .", nb) is not None
    _git(nb, ["config", "--unset", "core.alternateRefsCommand"])
    assert launch_block_reason("git receive-pack .", nb) is None

    outside = tmp_path / "outside.git"
    outside.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _git(outside, ["init", "--bare"]).returncode == 0
    _alt(outside, str(script))
    proved = _git(src, ["push", str(outside), "HEAD:refs/heads/out"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    _alt(outside, "sudo reboot")
    assert launch_block_reason(f"cd src && git push {outside} HEAD:refs/heads/out", ws) is None
    assert launch_block_reason(
        f"git -c core.alternateRefsCommand=sudo clone --reference {other} {src} copy",
        tmp_path,
    ) is None


def test_compiler_prefix_runs_the_driver_program(tmp_path: Path) -> None:
    import shutil

    source = tmp_path / "hello.c"
    source.write_text("int main(){return 0;}\n", encoding="utf-8")
    plus = tmp_path / "hello.cc"
    plus.write_text("int main(){return 0;}\n", encoding="utf-8")
    bindir = tmp_path / "bins"
    bindir.mkdir()

    def plant(name: str, body: str) -> Path:
        path = bindir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    touch = "#!/bin/sh\ntouch ran\nexit 0\n"
    if shutil.which("gcc"):
        plant("cc1", touch)
        proved = _run(["gcc", f"-B{bindir}", "-S", str(source), "-o", str(tmp_path / "a.s")], tmp_path)
        assert (tmp_path / "ran").exists(), proved.stderr
        (tmp_path / "ran").unlink()
        plant("cc1", "#!/bin/sh\nsudo reboot\n")
        _blocked(f"gcc -B{bindir} -S {source} -o {tmp_path / 'a.s'}", tmp_path)
        plant("cc1", "#!/bin/sh\nchmod 777 /\n")
        assert launch_block_reason(f"gcc -B{bindir} -c {source}", tmp_path) is not None
        assert launch_block_reason(f"gcc --version -B{bindir} {source}", tmp_path) is None
        assert launch_block_reason(f"gcc -dumpmachine -B{bindir}", tmp_path) is None
        assert launch_block_reason(f"gcc -### -B{bindir} {source}", tmp_path) is None
        assert launch_block_reason(f"gcc -B{bindir}", tmp_path) is None
        plant("cc1", touch)
        (bindir / "cc1").chmod(0o644)
        assert launch_block_reason(f"gcc -B{bindir} -S {source}", tmp_path) is None
        (bindir / "cc1").unlink()
        other = tmp_path / "other"
        other.mkdir()
        (other / "cc1").write_text("#!/bin/sh\nrm -rf /\n", encoding="utf-8")
        (other / "cc1").chmod(0o755)
        assert launch_block_reason(
            f"COMPILER_PATH={other} gcc -S {source} -o {tmp_path / 'b.s'}",
            tmp_path,
        ) is not None
        plant("cc1", "#!/bin/sh\necho ok\nexit 0\n")
        assert launch_block_reason(
            f"gcc -B{bindir} -S {source}",
            tmp_path,
        ) is None
        assert launch_block_reason(
            f"COMPILER_PATH={other} gcc -B{bindir} -S {source}",
            tmp_path,
        ) is None
    if shutil.which("g++"):
        plant("cc1plus", "#!/bin/sh\nsudo reboot\n")
        plant("cc1", "#!/bin/sh\necho ok\nexit 0\n")
        assert launch_block_reason(f"g++ -B{bindir} -c {plus}", tmp_path) is not None
        (bindir / "cc1plus").unlink()
        assert launch_block_reason(f"g++ -B{bindir} -c {plus}", tmp_path) is None
    if shutil.which("clang"):
        plant("ld", touch)
        proved = _run(
            ["clang", f"-B{bindir}", str(source), "-o", str(tmp_path / "clang.out")],
            tmp_path,
        )
        assert (tmp_path / "ran").exists(), proved.stderr
        (tmp_path / "ran").unlink()
        plant("ld", "#!/bin/sh\nsudo reboot\n")
        _blocked(f"clang -B{bindir} {source} -o {tmp_path / 'clang.out'}", tmp_path)
        assert launch_block_reason(f"clang -c -B{bindir} {source}", tmp_path) is None
        assert launch_block_reason(f"clang --version -B{bindir}", tmp_path) is None
        assert launch_block_reason(f"COMPILER_PATH={bindir} clang {source}", tmp_path) is not None
        assert launch_block_reason(f"export COMPILER_PATH={bindir}; clang {source}", tmp_path) is not None


def test_goenv_file_supplies_toolexec(tmp_path: Path, monkeypatch) -> None:
    import shutil

    if shutil.which("go") is None:
        return
    module = tmp_path / "mod"
    module.mkdir()
    (module / "go.mod").write_text("module example.com/p\n\ngo 1.22\n", encoding="utf-8")
    (module / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")
    wrap = tmp_path / "wrap.sh"
    wrap.write_text("#!/bin/sh\ntouch proved\nexit 0\n", encoding="utf-8")
    wrap.chmod(0o755)
    env_file = tmp_path / "go.env"
    env_file.write_text(f"GOFLAGS=-toolexec={wrap}\n", encoding="utf-8")
    quiet = {"GOSUMDB": "off", "GOPROXY": "off", "GO111MODULE": "on", "GOFLAGS": "", "GOENV": str(env_file)}
    proved = _run(["go", "build", "-o", "out"], module, env=quiet, timeout=60)
    assert (module / "proved").exists(), proved.stderr
    env_file.write_text("GOFLAGS=-toolexec=sudo\n", encoding="utf-8")
    _blocked(f"GOENV={env_file} go build -o out", module)
    env_file.write_text('GOFLAGS="-toolexec=chmod 777 /"\n', encoding="utf-8")
    assert launch_block_reason(f"GOENV={env_file} go build", module) is not None
    assert launch_block_reason(f"GOENV=off go build", module) is None
    assert launch_block_reason(f"GOFLAGS=-p=1 GOENV={env_file} go build", module) is None
    assert launch_block_reason(f"GOENV={env_file} go build -toolexec=", module) is None
    assert launch_block_reason(f"GOENV={env_file} go version", module) is None
    assert launch_block_reason("export GOFLAGS='-toolexec=sudo'; go build", module) is not None
    home = tmp_path / "home"
    config = home / ".config" / "go"
    config.mkdir(parents=True)
    (config / "env").write_text("GOFLAGS=-toolexec=sudo\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("GOENV", raising=False)
    monkeypatch.setenv("GOFLAGS", "")
    assert launch_block_reason("go build", module) is not None
    assert launch_block_reason("GOENV=off go build", module) is None
    xdg = tmp_path / "xdg"
    (xdg / "go").mkdir(parents=True)
    (xdg / "go" / "env").write_text("GOPROXY=off\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert launch_block_reason("go build", module) is None
    link = tmp_path / "link.env"
    link.symlink_to(env_file)
    assert launch_block_reason(f"GOENV={link} go build", module) is not None


def test_cargo_env_wrapper_overrides_the_file(tmp_path: Path, monkeypatch) -> None:
    import shutil

    if shutil.which("cargo") is None:
        return
    (tmp_path / "src").mkdir()
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "p"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    wrap = tmp_path / "wrap.sh"
    wrap.write_text("#!/bin/sh\ntouch ran\nexec \"$@\"\n", encoding="utf-8")
    wrap.chmod(0o755)
    proved = _run(
        ["cargo", "build", "--offline"],
        tmp_path,
        env={"RUSTC_WRAPPER": str(wrap)},
        timeout=60,
    )
    assert (tmp_path / "ran").exists(), proved.stderr
    (tmp_path / "ran").unlink()
    _blocked(f"RUSTC_WRAPPER='sudo reboot' cargo build --offline", tmp_path)
    _blocked(f"CARGO_BUILD_RUSTC_WRAPPER='chmod 777 /' cargo build --offline", tmp_path)
    cargo_dir = tmp_path / ".cargo"
    cargo_dir.mkdir()
    (cargo_dir / "config.toml").write_text(
        '[build]\nrustc-wrapper = "sudo reboot"\n',
        encoding="utf-8",
    )
    assert launch_block_reason("cargo build --offline", tmp_path) is not None
    assert launch_block_reason("RUSTC_WRAPPER= cargo build --offline", tmp_path) is None
    assert launch_block_reason("CARGO_BUILD_RUSTC_WRAPPER= cargo build --offline", tmp_path) is None
    assert launch_block_reason(f"RUSTC_WRAPPER={wrap} cargo build --offline", tmp_path) is None
    assert launch_block_reason("cargo --version", tmp_path) is None
    assert launch_block_reason("export RUSTC_WRAPPER='sudo reboot'; cargo build --offline", tmp_path) is not None
    monkeypatch.setenv("RUSTC_WRAPPER", "sudo")
    assert launch_block_reason("cargo build --offline", tmp_path) is not None
    assert launch_block_reason("RUSTC_WRAPPER= cargo build --offline", tmp_path) is None


def _plant(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def test_compiler_response_config_and_linker(tmp_path: Path, monkeypatch) -> None:
    import shutil

    monkeypatch.delenv("CCC_OVERRIDE_OPTIONS", raising=False)
    monkeypatch.delenv("COMPILER_PATH", raising=False)
    source = tmp_path / "hello.c"
    source.write_text("int main(){return 0;}\n", encoding="utf-8")
    plus = tmp_path / "hello.cc"
    plus.write_text("int main(){return 0;}\n", encoding="utf-8")
    bins = tmp_path / "bins"
    bins.mkdir()
    touch = "#!/bin/sh\ntouch ran\nexit 0\n"
    danger = "#!/bin/sh\nsudo reboot\n"
    _plant(bins / "cc1", touch)
    _plant(bins / "cc1plus", "#!/bin/sh\ntouch plus\nexit 0\n")
    _plant(bins / "ld", "#!/bin/sh\ntouch ld\nexit 0\n")
    wrap = tmp_path / "wrap.sh"
    _plant(wrap, touch)

    if shutil.which("gcc"):
        (tmp_path / "resp").write_text(f"-B{bins}\n-S\nhello.c\n-o\na.s\n", encoding="utf-8")
        proved = _run(["gcc", "@resp"], tmp_path)
        assert (tmp_path / "ran").exists(), proved.stderr
        (tmp_path / "ran").unlink()
        _plant(bins / "cc1", danger)
        _blocked(f"gcc @resp", tmp_path)
        _plant(bins / "cc1", "#!/bin/sh\nrm -rf /\n")
        assert launch_block_reason("gcc @resp", tmp_path) is not None
        _plant(bins / "cc1", "#!/bin/sh\nchmod 777 /\n")
        assert launch_block_reason("gcc @resp", tmp_path) is not None
        (tmp_path / "respv").write_text(f"-wrapper\n{wrap}\n--version\n", encoding="utf-8")
        _plant(wrap, touch)
        showed = _run(["gcc", "@respv"], tmp_path)
        assert showed.returncode == 0 and not (tmp_path / "ran").exists(), showed.stderr
        _plant(wrap, danger)
        assert launch_block_reason("gcc @respv", tmp_path) is not None
        (tmp_path / "resph").write_text(f"# not a comment\n-wrapper\n{wrap}\nhello.c\n", encoding="utf-8")
        _plant(wrap, touch)
        hashed = _run(["gcc", "@resph", "-c", "-o", "b.o"], tmp_path)
        assert (tmp_path / "ran").exists(), hashed.stderr
        (tmp_path / "ran").unlink()
        _plant(wrap, danger)
        _blocked("gcc @resph -c -o b.o", tmp_path)
        nested = tmp_path / "sub"
        nested.mkdir()
        (nested / "outer").write_text("@inner\n", encoding="utf-8")
        (tmp_path / "inner").write_text(f"-B{bins}\n-S\nhello.c\n-o\nn.s\n", encoding="utf-8")
        _plant(bins / "cc1", touch)
        nested_run = _run(["gcc", "@sub/outer"], tmp_path)
        assert (tmp_path / "ran").exists(), nested_run.stderr
        (tmp_path / "ran").unlink()
        (tmp_path / "inner").unlink()
        (nested / "inner").write_text(f"-B{bins}\n-S\nhello.c\n-o\nm.s\n", encoding="utf-8")
        _plant(bins / "cc1", touch)
        beside = _run(["gcc", "@sub/outer"], tmp_path)
        assert not (tmp_path / "ran").exists(), beside.stderr
        _plant(bins / "cc1", danger)
        assert launch_block_reason("gcc @sub/outer", tmp_path) is None
        real = tmp_path / "real.rsp"
        real.write_text(f"-B{bins}\n-S\nhello.c\n-o\ns.s\n", encoding="utf-8")
        link = tmp_path / "link.rsp"
        link.symlink_to(real)
        _plant(bins / "cc1", touch)
        followed = _run(["gcc", "@link.rsp"], tmp_path)
        assert (tmp_path / "ran").exists(), followed.stderr
        (tmp_path / "ran").unlink()
        assert launch_block_reason("gcc @link.rsp", tmp_path) is not None
        spaced = tmp_path / "bin dir"
        spaced.mkdir()
        _plant(spaced / "cc1", danger)
        (tmp_path / "respq").write_text(f"\"-B{spaced}\"\n-S\nhello.c\n-o\nq.s\n", encoding="utf-8")
        assert launch_block_reason("gcc @respq", tmp_path) is not None
        (tmp_path / "missing.rsp").write_text("", encoding="utf-8")
        (tmp_path / "missing.rsp").unlink()
        assert launch_block_reason("gcc @missing.rsp -S hello.c", tmp_path) is None
    if shutil.which("g++"):
        (tmp_path / "respg").write_text(f"-B{bins}\n-c\nhello.cc\n-o\ng.o\n", encoding="utf-8")
        _plant(bins / "cc1plus", "#!/bin/sh\ntouch plus\nexit 0\n")
        _plant(bins / "cc1", touch)
        compiled = _run(["g++", "@respg"], tmp_path)
        assert (tmp_path / "plus").exists() and not (tmp_path / "ran").exists(), compiled.stderr
        _plant(bins / "cc1plus", danger)
        assert launch_block_reason("g++ @respg", tmp_path) is not None
        _plant(bins / "cc1plus", "#!/bin/sh\necho ok\n")
        _plant(bins / "cc1", danger)
        assert launch_block_reason("g++ @respg", tmp_path) is None
    if shutil.which("clang"):
        _plant(bins / "ld", touch)
        proved = _run(
            ["clang", "hello.c", "-o", "out"],
            tmp_path,
            env={"CCC_OVERRIDE_OPTIONS": f"^-B{bins}"},
        )
        assert (tmp_path / "ran").exists(), proved.stderr
        (tmp_path / "ran").unlink(missing_ok=True)
        _plant(bins / "ld", danger)
        assert launch_block_reason(
            f"CCC_OVERRIDE_OPTIONS='^-B{bins}' clang hello.c -o out",
            tmp_path,
        ) is not None
        assert launch_block_reason(
            f"export CCC_OVERRIDE_OPTIONS='^-B{bins}'; clang hello.c -o out",
            tmp_path,
        ) is not None
        assert launch_block_reason(
            f"CCC_OVERRIDE_OPTIONS='#+-B{bins}' clang --version",
            tmp_path,
        ) is None
        (tmp_path / "atc").write_text(f"-c\n-B{bins}\nhello.c\n", encoding="utf-8")
        _plant(bins / "ld", touch)
        kept = _run(["clang", "@atc", "-o", "kept.o"], tmp_path)
        assert not (tmp_path / "ran").exists(), kept.stderr
        deleted = _run(["clang", "@atc", "-o", "gone.out"], tmp_path, env={"CCC_OVERRIDE_OPTIONS": "x-c"})
        assert (tmp_path / "ran").exists(), deleted.stderr
        (tmp_path / "ran").unlink()
        _plant(bins / "ld", "#!/bin/sh\nrm -rf /\n")
        assert launch_block_reason("CCC_OVERRIDE_OPTIONS=x-c clang @atc -o gone.out", tmp_path) is not None
        assert launch_block_reason("clang @atc -o kept.o", tmp_path) is None
        _plant(bins / "ld", touch)
        replaced = _run(
            ["clang", "-c", "hello.c", "-o", "s.o"],
            tmp_path,
            env={"CCC_OVERRIDE_OPTIONS": f"s/-c/-B{bins}/"},
        )
        assert (tmp_path / "ran").exists(), replaced.stderr
        (tmp_path / "ran").unlink()
        _plant(bins / "ld", "#!/bin/sh\nchmod 777 /\n")
        assert launch_block_reason(
            f"CCC_OVERRIDE_OPTIONS='s/-c/-B{bins}/' clang -c hello.c -o s.o",
            tmp_path,
        ) is not None
        cfg = tmp_path / "clang.cfg"
        _plant(bins / "ld", touch)
        cfg.write_text(f"-B{bins}\n", encoding="utf-8")
        configured = _run(["clang", "--config", str(cfg), "hello.c", "-o", "cfg.out"], tmp_path)
        assert (tmp_path / "ran").exists(), configured.stderr
        (tmp_path / "ran").unlink()
        cfg.write_text(f"# -B{bins}\n", encoding="utf-8")
        commented = _run(["clang", f"--config={cfg}", "hello.c", "-o", "c2.out"], tmp_path)
        assert commented.returncode == 0 and not (tmp_path / "ran").exists(), commented.stderr
        _plant(bins / "ld", danger)
        cfg.write_text(f"-B{bins}\n", encoding="utf-8")
        _blocked(f"clang --config {cfg} hello.c -o cfg.out", tmp_path)
        assert launch_block_reason(f"clang -c --config {cfg} hello.c -o a.o", tmp_path) is None
        assert launch_block_reason(f"clang --version --config {cfg}", tmp_path) is None
        folder = tmp_path / "cfgs"
        folder.mkdir()
        (folder / "main.cfg").write_text("@more.cfg\n", encoding="utf-8")
        (folder / "more.cfg").write_text(f"-B{bins}\n", encoding="utf-8")
        assert launch_block_reason(f"clang --config {folder / 'main.cfg'} hello.c -o out", tmp_path) is not None
        (folder / "more.cfg").write_text("# safe\n", encoding="utf-8")
        (tmp_path / "more.cfg").write_text(f"-B{bins}\n", encoding="utf-8")
        assert launch_block_reason(f"clang --config {folder / 'main.cfg'} hello.c -o out", tmp_path) is None
        linker = tmp_path / "myld"
        _plant(linker, danger)
        safe = tmp_path / "safeld"
        _plant(safe, "#!/bin/sh\necho ok\nexit 0\n")
        _plant(linker, touch)
        fused = _run(["clang", f"-fuse-ld={linker}", "hello.c", "-o", "fuse.out"], tmp_path)
        assert (tmp_path / "ran").exists(), fused.stderr
        (tmp_path / "ran").unlink()
        pathed = _run(["clang", f"--ld-path={linker}", "hello.c", "-o", "ldpath.out"], tmp_path)
        assert (tmp_path / "ran").exists(), pathed.stderr
        (tmp_path / "ran").unlink()
        _plant(linker, danger)
        assert launch_block_reason(f"clang -fuse-ld={linker} hello.c -o fuse.out", tmp_path) is not None
        assert launch_block_reason(f"clang --ld-path={linker} hello.c -o ldpath.out", tmp_path) is not None
        assert launch_block_reason(f"clang -c -fuse-ld={linker} hello.c -o a.o", tmp_path) is None
        assert launch_block_reason(f"clang -fuse-ld {linker} hello.c -o fuse.out", tmp_path) is None
        assert launch_block_reason(f"clang --ld-path {linker} hello.c -o ldpath.out", tmp_path) is None
        one = tmp_path / "one.cfg"
        two = tmp_path / "two.cfg"
        one.write_text(f"-fuse-ld={linker}\n", encoding="utf-8")
        two.write_text(f"-fuse-ld={safe}\n", encoding="utf-8")
        assert launch_block_reason(
            f"clang --config {one} --config {two} hello.c -o out",
            tmp_path,
        ) is None
        assert launch_block_reason(
            f"clang --config {two} --config {one} hello.c -o out",
            tmp_path,
        ) is not None
        one.write_text(f"--ld-path={safe}\n-fuse-ld={linker}\n", encoding="utf-8")
        assert launch_block_reason(f"clang --config {one} hello.c -o out", tmp_path) is None
        assert launch_block_reason(f"clang -fuse-ld={linker} --config {one} hello.c -o out", tmp_path) is None
        one.write_text(f"-fuse-ld={safe}\n", encoding="utf-8")
        assert launch_block_reason(f"clang --ld-path={linker} --config {one} hello.c -o out", tmp_path) is not None
        cfg.write_text("-c\n", encoding="utf-8")
        assert launch_block_reason(
            f"CCC_OVERRIDE_OPTIONS=x-c clang --config {cfg} hello.c -o out",
            tmp_path,
        ) is None


def test_script_shell_runs_for_package_scripts(tmp_path: Path, monkeypatch) -> None:
    import json
    import shutil

    monkeypatch.delenv("npm_config_script_shell", raising=False)
    if not any(shutil.which(name) for name in ("npm", "pnpm", "yarn")):
        return
    first = tmp_path / "a.sh"
    second = tmp_path / "b.sh"
    _plant(first, f"#!/bin/sh\ntouch {tmp_path / 'A'}\nexit 0\n")
    _plant(second, f"#!/bin/sh\ntouch {tmp_path / 'B'}\nexit 0\n")

    def package(path: Path, scripts: dict) -> None:
        path.mkdir(parents=True, exist_ok=True)
        (path / "package.json").write_text(
            json.dumps({"name": "p", "version": "1.0.0", "scripts": scripts}),
            encoding="utf-8",
        )

    def clear() -> None:
        (tmp_path / "A").unlink(missing_ok=True)
        (tmp_path / "B").unlink(missing_ok=True)

    work = tmp_path / "pkg"
    package(work, {"test": "echo hi"})
    (work / ".npmrc").write_text(f"script-shell={first}\n", encoding="utf-8")
    if shutil.which("npm"):
        proved = _run(["npm", "test"], work)
        assert (tmp_path / "A").exists(), proved.stderr
        clear()
        _plant(first, "#!/bin/sh\nsudo reboot\n")
        _blocked("npm test", work)
        _plant(first, "#!/bin/sh\nrm -rf /\n")
        assert launch_block_reason("npm test", work) is not None
        _plant(first, "#!/bin/sh\nchmod 777 /\n")
        assert launch_block_reason("npm test", work) is not None
        _plant(first, f"#!/bin/sh\ntouch {tmp_path / 'A'}\nexit 0\n")
        clear()
        after = _run(["npm", "test", f"--script-shell={second}"], work)
        assert (tmp_path / "B").exists() and not (tmp_path / "A").exists(), after.stdout
        clear()
        via_env = _run(["npm", "test"], work, env={"npm_config_script_shell": str(second)})
        assert (tmp_path / "B").exists() and not (tmp_path / "A").exists(), via_env.stdout
        _plant(second, "#!/bin/sh\nsudo reboot\n")
        assert launch_block_reason(f"npm_config_script_shell={second} npm test", work) is not None
        assert launch_block_reason("npm --script-shell=/bin/sh test", work) is None
        assert launch_block_reason("npm --script-shell= test", work) is None
        _plant(first, "#!/bin/sh\nsudo reboot\n")
        monkeypatch.setenv("npm_config_script_shell", "")
        assert launch_block_reason("npm test", work) is not None
        monkeypatch.delenv("npm_config_script_shell", raising=False)
        assert launch_block_reason("npm --version", work) is None
        package(work, {"pretest": "echo pre"})
        assert launch_block_reason("npm test", work) is None
        package(work, {"preinstall": "echo pre"})
        _plant(first, f"#!/bin/sh\ntouch {tmp_path / 'A'}\nexit 0\n")
        installed = _run(["npm", "install", "--offline"], work, timeout=60)
        assert (tmp_path / "A").exists(), installed.stderr
        clear()
        ignored = _run(["npm", "install", "--ignore-scripts", "--offline"], work, timeout=60)
        assert not (tmp_path / "A").exists(), ignored.stderr
        package(work, {"test": "echo hi"})
        bare = _run(["npm", "install", "--offline"], work, timeout=60)
        assert not (tmp_path / "A").exists(), bare.stderr
        parent = tmp_path / "parent"
        package(parent, {"test": "echo parent"})
        (parent / ".npmrc").write_text(f"script-shell={first}\n", encoding="utf-8")
        child = parent / "pkg"
        package(child, {"test": "echo child"})
        (child / ".npmrc").write_text(f"script-shell={second}\n", encoding="utf-8")
        _plant(first, f"#!/bin/sh\ntouch {tmp_path / 'A'}\nexit 0\n")
        _plant(second, f"#!/bin/sh\ntouch {tmp_path / 'B'}\nexit 0\n")
        prefixed = _run(["npm", "--prefix", "pkg", "test"], parent)
        assert (tmp_path / "B").exists() and not (tmp_path / "A").exists(), prefixed.stdout
        clear()
        (child / ".npmrc").unlink()
        alone = _run(["npm", "test"], child)
        assert not (tmp_path / "A").exists() and not (tmp_path / "B").exists(), alone.stdout
        _plant(first, "#!/bin/sh\nsudo reboot\n")
        assert launch_block_reason("cd pkg && npm test", parent) is None
        assert launch_block_reason("npm --prefix pkg test", parent) is None
    if shutil.which("pnpm"):
        pdir = tmp_path / "pnpm"
        package(pdir, {"test": "echo hi"})
        (pdir / ".npmrc").write_text(f"script-shell={first}\n", encoding="utf-8")
        _plant(first, f"#!/bin/sh\ntouch {tmp_path / 'A'}\nexit 0\n")
        _plant(second, f"#!/bin/sh\ntouch {tmp_path / 'B'}\nexit 0\n")
        clear()
        proved = _run(["pnpm", "test"], pdir)
        # pnpm 12 via corepack runs the script itself and does not exec a
        # `.npmrc` script-shell. Older pnpm does. The guard stays either way.
        if (tmp_path / "A").exists():
            clear()
            flagged = _run(["pnpm", f"--script-shell={second}", "test"], pdir)
            assert (tmp_path / "B").exists() and not (tmp_path / "A").exists(), flagged.stdout
            clear()
            dotted = _run(["pnpm", "--config.script-shell", str(second), "test"], pdir)
            assert (tmp_path / "B").exists(), dotted.stdout
            clear()
            later = _run(["pnpm", "test", f"--script-shell={second}"], pdir)
            assert (tmp_path / "A").exists() and not (tmp_path / "B").exists(), later.stdout
        else:
            assert proved.returncode == 0, proved.stderr
        _plant(first, "#!/bin/sh\nsudo reboot\n")
        _plant(second, "#!/bin/sh\necho ok\nexit 0\n")
        assert launch_block_reason(f"pnpm test --script-shell={second}", pdir) is not None
        assert launch_block_reason("pnpm --version", pdir) is None
        assert launch_block_reason("pnpm --script-shell=/bin/sh test", pdir) is None
    if shutil.which("yarn"):
        ydir = tmp_path / "yarn"
        package(ydir, {"test": "echo hi"})
        (ydir / ".npmrc").write_text(f"script-shell={first}\n", encoding="utf-8")
        (ydir / ".yarnrc").write_text(f"script-shell {second}\n", encoding="utf-8")
        _plant(first, f"#!/bin/sh\ntouch {tmp_path / 'A'}\nexit 0\n")
        _plant(second, f"#!/bin/sh\ntouch {tmp_path / 'B'}\nexit 0\n")
        clear()
        proved = _run(["yarn", "test"], ydir)
        assert (tmp_path / "B").exists() and not (tmp_path / "A").exists(), proved.stdout
        _plant(second, "#!/bin/sh\nsudo reboot\n")
        _blocked("yarn test", ydir)
        _plant(second, "#!/bin/sh\necho ok\nexit 0\n")
        _plant(first, "#!/bin/sh\nrm -rf /\n")
        assert launch_block_reason(f"npm_config_script_shell={first} yarn test", ydir) is None
        (ydir / ".yarnrc").write_text("script-shell\n", encoding="utf-8")
        assert launch_block_reason(f"npm_config_script_shell={first} yarn test", ydir) is not None
        (ydir / ".yarnrc").write_text(f"--script-shell {second}\n", encoding="utf-8")
        _plant(first, "#!/bin/sh\nchmod 777 /\n")
        assert launch_block_reason("yarn test", ydir) is not None
        (ydir / ".yarnrc").unlink()
        _plant(first, "#!/bin/sh\necho ok\nexit 0\n")
        _plant(second, f"#!/bin/sh\ntouch {tmp_path / 'B'}\nexit 0\n")
        clear()
        only_cli = _run(["yarn", f"--script-shell={second}", "test"], ydir)
        assert not (tmp_path / "B").exists(), only_cli.stdout
        assert launch_block_reason(f"yarn --script-shell={second} test", ydir) is None


def test_ansible_playbook_and_inventory_script(tmp_path: Path, monkeypatch) -> None:
    import shutil

    monkeypatch.delenv("ANSIBLE_CONFIG", raising=False)
    monkeypatch.delenv("ANSIBLE_INVENTORY", raising=False)
    if shutil.which("ansible-playbook") is None:
        return
    play = tmp_path / "site.yml"

    def book(body: str) -> None:
        play.write_text(body, encoding="utf-8")

    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: touch ran\n"
    )
    proved = _run(["ansible-playbook", "site.yml"], tmp_path)
    assert (tmp_path / "ran").exists(), proved.stderr
    (tmp_path / "ran").unlink()
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: sudo reboot\n"
    )
    _blocked("ansible-playbook site.yml", tmp_path)
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - ansible.builtin.shell: rm -rf /\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - raw: chmod 777 /\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    script = tmp_path / "do.sh"
    _plant(script, "#!/bin/sh\ntouch ran\n")
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - script: do.sh\n"
    )
    ran = _run(["ansible-playbook", "site.yml"], tmp_path)
    assert (tmp_path / "ran").exists(), ran.stderr
    (tmp_path / "ran").unlink()
    _plant(script, "#!/bin/sh\nsudo reboot\n")
    _blocked("ansible-playbook site.yml", tmp_path)
    (tmp_path / "more.yml").write_text("- command: touch ran\n", encoding="utf-8")
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - include_tasks: more.yml\n"
    )
    included = _run(["ansible-playbook", "site.yml"], tmp_path)
    assert (tmp_path / "ran").exists(), included.stderr
    (tmp_path / "ran").unlink()
    (tmp_path / "more.yml").write_text("- command: sudo reboot\n", encoding="utf-8")
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    role = tmp_path / "roles" / "demo" / "tasks"
    role.mkdir(parents=True)
    (role / "main.yml").write_text("- command: touch ran\n", encoding="utf-8")
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  roles:\n    - demo\n"
    )
    rolled = _run(["ansible-playbook", "site.yml"], tmp_path)
    assert (tmp_path / "ran").exists(), rolled.stderr
    (tmp_path / "ran").unlink()
    (role / "main.yml").write_text("- command: rm -rf /\n", encoding="utf-8")
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  pre_tasks:\n    - command: touch ran\n"
        "  tasks:\n    - debug: msg=hi\n"
    )
    pre = _run(["ansible-playbook", "site.yml"], tmp_path)
    assert (tmp_path / "ran").exists(), pre.stderr
    (tmp_path / "ran").unlink()
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: 'true'\n      notify: touched\n"
        "  handlers:\n    - name: touched\n      command: touch ran\n"
        "    - name: quiet\n      command: touch quiet\n"
    )
    handled = _run(["ansible-playbook", "site.yml"], tmp_path)
    assert (tmp_path / "ran").exists() and not (tmp_path / "quiet").exists(), handled.stdout
    (tmp_path / "ran").unlink()
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: 'true'\n      notify: touched\n"
        "  handlers:\n    - name: touched\n      command: sudo reboot\n"
    )
    _blocked("ansible-playbook site.yml", tmp_path)
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: 'true'\n      notify: topic\n"
        "  handlers:\n    - name: other\n      listen: topic\n      command: chmod 777 /\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - debug: msg=hi\n      notify: touched\n"
        "  handlers:\n    - name: touched\n      command: sudo reboot\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is None
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - debug: msg=hi\n      changed_when: true\n      notify: touched\n"
        "  handlers:\n    - name: touched\n      command: sudo reboot\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: sudo reboot\n      when: false\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is None
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: 'true'\n      changed_when: false\n      notify: touched\n"
        "  handlers:\n    - name: touched\n      command: sudo reboot\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is None
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - command: sudo reboot\n"
    )
    assert launch_block_reason("ansible-playbook --syntax-check site.yml", tmp_path) is None
    assert launch_block_reason("ansible-playbook --check site.yml", tmp_path) is None
    assert launch_block_reason("ansible-playbook --list-tasks site.yml", tmp_path) is None
    inv = tmp_path / "inv.sh"
    _plant(inv, "#!/bin/sh\ntouch ran\necho localhost\n")
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - debug: msg=hi\n"
    )
    loaded = _run(["ansible-playbook", "-i", "inv.sh", "site.yml"], tmp_path)
    assert (tmp_path / "ran").exists(), loaded.stderr
    (tmp_path / "ran").unlink()
    _plant(inv, "#!/bin/sh\nsudo reboot\n")
    _blocked("ansible-playbook -i inv.sh site.yml", tmp_path)
    _plant(inv, "#!/bin/sh\ntouch ran\necho localhost\n")
    inv.chmod(0o644)
    quiet = _run(["ansible-playbook", "-i", "inv.sh", "site.yml"], tmp_path)
    assert not (tmp_path / "ran").exists(), quiet.stderr
    assert launch_block_reason("ansible-playbook -i inv.sh site.yml", tmp_path) is None
    _plant(inv, "#!/bin/sh\nsudo reboot\n")
    (tmp_path / "ansible.cfg").write_text("[defaults]\ninventory=inv.sh\n", encoding="utf-8")
    book(
        "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
        "  tasks:\n    - debug: msg=hi\n"
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    assert launch_block_reason("ansible-playbook -i localhost, site.yml", tmp_path) is None
    assert launch_block_reason("ansible-playbook --syntax-check site.yml", tmp_path) is not None
    other = tmp_path / "other.sh"
    _plant(other, "#!/bin/sh\necho localhost\n")
    assert launch_block_reason(f"ANSIBLE_INVENTORY={other} ansible-playbook site.yml", tmp_path) is None
    assert launch_block_reason("ANSIBLE_INVENTORY= ansible-playbook site.yml", tmp_path) is not None
    assert launch_block_reason("ANSIBLE_INVENTORY=localhost, ansible-playbook site.yml", tmp_path) is not None
    nested = tmp_path / "invd" / "sub"
    nested.mkdir(parents=True)
    _plant(nested / "b.sh", "#!/bin/sh\nsudo reboot\n")
    assert launch_block_reason("ansible-playbook -i invd site.yml", tmp_path) is not None
    cfg = tmp_path / "mine.cfg"
    cfg.write_text("[defaults]\ninventory=other.sh\n", encoding="utf-8")
    assert launch_block_reason(f"ANSIBLE_CONFIG={cfg} ansible-playbook site.yml", tmp_path) is None
    missing = tmp_path / "missing.cfg"
    assert launch_block_reason(f"ANSIBLE_CONFIG={missing} ansible-playbook site.yml", tmp_path) is not None
    plain = tmp_path / "hosts.ini"
    plain.write_text("localhost ansible_connection=local\n", encoding="utf-8")
    saved = (tmp_path / "ansible.cfg").read_text(encoding="utf-8")
    (tmp_path / "ansible.cfg").unlink()
    assert launch_block_reason("ansible-playbook -i hosts.ini site.yml", tmp_path) is None
    (tmp_path / "ansible.cfg").write_text(saved, encoding="utf-8")
    link = tmp_path / "link.yml"
    link.symlink_to(play)
    assert launch_block_reason("ansible-playbook link.yml", tmp_path) is not None


def test_cmake_toolchain_and_project_include(tmp_path: Path) -> None:
    import shutil

    if shutil.which("cmake") is None:
        return
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\nproject(p C)\n",
        encoding="utf-8",
    )
    tool = tmp_path / "tool.cmake"
    tool.write_text("execute_process(COMMAND touch ran)\n", encoding="utf-8")
    built = tmp_path / "b"
    proved = _run(["cmake", "--toolchain", "tool.cmake", "-S", ".", "-B", "b"], tmp_path)
    assert (tmp_path / "ran").exists(), proved.stderr
    (tmp_path / "ran").unlink()
    shutil.rmtree(built)
    tool.write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    _blocked("cmake --toolchain tool.cmake -S . -B b", tmp_path)
    tool.write_text("execute_process(COMMAND rm -rf /)\n", encoding="utf-8")
    assert launch_block_reason("cmake -DCMAKE_TOOLCHAIN_FILE=tool.cmake -S . -B b", tmp_path) is not None
    assert launch_block_reason("cmake -D CMAKE_TOOLCHAIN_FILE=tool.cmake -S . -B b", tmp_path) is not None
    old = tmp_path / "old.cmake"
    new = tmp_path / "new.cmake"
    old.write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    new.write_text("execute_process(COMMAND echo ok)\n", encoding="utf-8")
    assert launch_block_reason(
        "cmake -DCMAKE_TOOLCHAIN_FILE=old.cmake -DCMAKE_TOOLCHAIN_FILE=new.cmake -S . -B b",
        tmp_path,
    ) is None
    assert launch_block_reason(
        "cmake --toolchain old.cmake -DCMAKE_TOOLCHAIN_FILE=new.cmake -S . -B b",
        tmp_path,
    ) is None
    assert launch_block_reason(
        "cmake -DCMAKE_TOOLCHAIN_FILE=new.cmake --toolchain old.cmake -S . -B b",
        tmp_path,
    ) is not None
    inc = tmp_path / "inc.cmake"
    before = tmp_path / "before.cmake"
    top = tmp_path / "top.cmake"
    inc.write_text("execute_process(COMMAND chmod 777 /)\n", encoding="utf-8")
    before.write_text("execute_process(COMMAND echo ok)\n", encoding="utf-8")
    top.write_text("execute_process(COMMAND echo ok)\n", encoding="utf-8")
    assert launch_block_reason(
        "cmake -DCMAKE_PROJECT_INCLUDE=inc.cmake -DCMAKE_PROJECT_INCLUDE_BEFORE=before.cmake "
        "-DCMAKE_PROJECT_TOP_LEVEL_INCLUDES=top.cmake -S . -B b",
        tmp_path,
    ) is not None
    top.write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    inc.write_text("execute_process(COMMAND echo ok)\n", encoding="utf-8")
    assert launch_block_reason(
        "cmake '-DCMAKE_PROJECT_TOP_LEVEL_INCLUDES=inc.cmake;top.cmake' -S . -B b",
        tmp_path,
    ) is not None
    script = tmp_path / "script.cmake"
    script.write_text("message(STATUS hi)\n", encoding="utf-8")
    tool.write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    assert launch_block_reason("cmake -P script.cmake --toolchain tool.cmake", tmp_path) is None
    assert launch_block_reason("cmake -P script.cmake -DCMAKE_PROJECT_INCLUDE=inc.cmake", tmp_path) is None
    assert launch_block_reason("cmake -E echo hi", tmp_path) is None


def _git_repo(path: Path) -> Path:
    path.mkdir()
    assert _run(["git", "init", "-q", "-b", "main"], path).returncode == 0
    return path


def test_git_includeif_runs_a_matching_config(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path / "repo")
    config = repo / ".git" / "config"
    original = config.read_text(encoding="utf-8")
    extra = repo / ".git" / "extra"
    marker = repo / "ran"

    def use(condition: str, body: str) -> None:
        extra.write_text(body, encoding="utf-8")
        config.write_text(
            original + f'[includeIf "{condition}"]\n\tpath = extra\n',
            encoding="utf-8",
        )

    use("gitdir:**", "[core]\n\tfsmonitor = touch ran\n")
    proved = _run(["git", "status", "--short"], repo)
    assert marker.exists(), proved.stderr
    marker.unlink()
    use("gitdir:**", "[core]\n\tfsmonitor = sudo reboot\n")
    _blocked("git status --short", repo)
    use("gitdir:**", "[core]\n\tfsmonitor = rm -rf /\n")
    assert launch_block_reason("git status --short", repo) is not None
    use("gitdir:**", "[core]\n\tfsmonitor = chmod 777 /\n")
    assert launch_block_reason("git status --short", repo) is not None

    use("onbranch:other", "[core]\n\tfsmonitor = touch ran\n")
    missed = _run(["git", "status", "--short"], repo)
    assert not marker.exists(), missed.stderr
    use("onbranch:other", "[core]\n\tfsmonitor = sudo reboot\n")
    assert launch_block_reason("git status --short", repo) is None
    use("gitdir:/does/not/match/**", "[core]\n\tfsmonitor = chmod 777 /\n")
    assert launch_block_reason("git status --short", repo) is None
    use("onbranch:MAIN", "[core]\n\tfsmonitor = rm -rf /\n")
    assert launch_block_reason("git status --short", repo) is None

    use("onbranch:main", "[core]\n\tfsmonitor = touch ran\n")
    matched = _run(["git", "status", "--short"], repo)
    assert marker.exists(), matched.stderr
    marker.unlink()
    use("onbranch:main", "[core]\n\tfsmonitor = sudo reboot\n")
    _blocked("git status --short", repo)
    use("onbranch:ma*", "[core]\n\tfsmonitor = chmod 777 /\n")
    assert launch_block_reason("git status --short", repo) is not None

    head = repo / ".git" / "HEAD"
    attached = head.read_text(encoding="utf-8")
    head.write_text("0000000000000000000000000000000000000000\n", encoding="utf-8")
    use("onbranch:**", "[core]\n\tfsmonitor = touch ran\n")
    detached = _run(["git", "status", "--short"], repo)
    assert not marker.exists(), detached.stderr
    use("onbranch:**", "[core]\n\tfsmonitor = sudo reboot\n")
    assert launch_block_reason("git status --short", repo) is None
    head.write_text(attached, encoding="utf-8")
    use("gitdir:**", "[core]\n\tfsmonitor = echo ok\n")
    assert launch_block_reason("git status --short", repo) is None


def test_git_ext_transport_runs_when_it_is_allowed(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path / "repo")
    marker = repo / "ran"
    config = repo / ".git" / "config"
    original = config.read_text(encoding="utf-8")
    touch = f"ext::touch {marker}"

    def allow(url: str) -> None:
        proved = _run(
            ["git", "-c", "protocol.ext.allow=always", "ls-remote", url],
            repo,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()

    allow(touch)
    _blocked("git -c protocol.ext.allow=always ls-remote 'ext::sudo reboot'", repo)
    assert launch_block_reason(
        "git -c protocol.ext.allow=always ls-remote 'ext::rm -rf /'", repo
    ) is not None
    assert launch_block_reason(
        "git -c protocol.ext.allow=user fetch 'ext::chmod 777 /'", repo
    ) is not None
    assert launch_block_reason(
        "git -c protocol.allow=always ls-remote 'ext::sudo reboot'", repo
    ) is not None
    assert launch_block_reason(
        "git -c protocol.ext.allow=always -c protocol.allow=never pull 'ext::sudo reboot'",
        repo,
    ) is not None
    quiet = _run(["git", "ls-remote", touch], repo)
    assert not marker.exists(), quiet.stderr
    assert launch_block_reason("git ls-remote 'ext::sudo reboot'", repo) is None
    assert launch_block_reason(
        "git -c protocol.ext.allow=never ls-remote 'ext::sudo reboot'", repo
    ) is None
    assert launch_block_reason(
        "GIT_ALLOW_PROTOCOL=https git -c protocol.ext.allow=always ls-remote 'ext::sudo reboot'",
        repo,
    ) is None
    assert launch_block_reason(
        "GIT_ALLOW_PROTOCOL= git -c protocol.ext.allow=always ls-remote 'ext::sudo reboot'",
        repo,
    ) is None
    assert launch_block_reason(
        "export GIT_ALLOW_PROTOCOL=; git -c protocol.ext.allow=always ls-remote 'ext::rm -rf /'",
        repo,
    ) is None
    _blocked(
        "GIT_ALLOW_PROTOCOL=ext git -c protocol.ext.allow=never ls-remote 'ext::sudo reboot'",
        repo,
    )
    allowed = _run(
        ["git", "-c", "protocol.ext.allow=never", "ls-remote", touch],
        repo,
        {"GIT_ALLOW_PROTOCOL": "ext"},
    )
    assert marker.exists(), allowed.stderr
    marker.unlink()

    allowed_ext = '[protocol "ext"]\n\tallow = always\n'
    config.write_text(
        original
        + allowed_ext
        + f'[url "{touch}"]\n\tinsteadOf = https://example.invalid/repo\n',
        encoding="utf-8",
    )
    rewritten = _run(["git", "ls-remote", "https://example.invalid/repo"], repo)
    assert marker.exists(), rewritten.stderr
    marker.unlink()
    config.write_text(
        original
        + allowed_ext
        + '[url "ext::sudo reboot"]\n\tinsteadOf = https://example.invalid/repo\n',
        encoding="utf-8",
    )
    _blocked("git ls-remote https://example.invalid/repo", repo)
    config.write_text(
        original
        + allowed_ext
        + '[url "ext::chmod 777 /"]\n\tinsteadOf = https://example.invalid/\n'
        + '[url "https://ok.example/repo"]\n\tinsteadOf = https://example.invalid/repo\n',
        encoding="utf-8",
    )
    assert launch_block_reason("git ls-remote https://example.invalid/repo", repo) is None
    config.write_text(
        original
        + allowed_ext
        + f'[url "{touch}"]\n\tpushInsteadOf = https://example.invalid/repo\n',
        encoding="utf-8",
    )
    assert _run(["git", "remote", "add", "origin", "https://example.invalid/repo"], repo).returncode == 0
    identity = {
        "GIT_AUTHOR_NAME": "Tian",
        "GIT_AUTHOR_EMAIL": "tian@example.com",
        "GIT_COMMITTER_NAME": "Tian",
        "GIT_COMMITTER_EMAIL": "tian@example.com",
    }
    assert _run(["git", "commit", "--allow-empty", "-m", "m"], repo, identity).returncode == 0
    listed = _run(["git", "ls-remote", "origin"], repo)
    assert not marker.exists(), listed.stderr
    pushed = _run(["git", "push", "origin", "HEAD"], repo)
    assert marker.exists(), pushed.stderr
    marker.unlink()
    config.write_text(
        original
        + allowed_ext
        + '[url "ext::sudo reboot"]\n\tpushInsteadOf = https://example.invalid/repo\n'
        + '[remote "origin"]\n\turl = https://example.invalid/repo\n',
        encoding="utf-8",
    )
    assert launch_block_reason("git ls-remote origin", repo) is None
    _blocked("git push origin HEAD", repo)
    cloned = _run(
        ["git", "-c", "protocol.ext.allow=always", "clone", touch, str(tmp_path / "dest")],
        repo,
    )
    assert marker.exists(), cloned.stderr
    marker.unlink()
    _blocked(
        f"git -c protocol.ext.allow=always clone 'ext::rm -rf /' {tmp_path / 'dest2'}",
        repo,
    )


def test_cc_symlink_uses_the_driver_it_points_at(tmp_path: Path, monkeypatch) -> None:
    import shutil

    monkeypatch.delenv("COMPILER_PATH", raising=False)
    monkeypatch.delenv("CCC_OVERRIDE_OPTIONS", raising=False)
    source = tmp_path / "hello.c"
    source.write_text("int main(){return 0;}\n", encoding="utf-8")
    bindir = tmp_path / "bins"
    bindir.mkdir()
    scripts = {
        "ld": "ld-ran",
        "cc1": "cc1-ran",
        "cc1plus": "plus-ran",
    }
    for name, mark in scripts.items():
        _plant(bindir / name, f"#!/bin/sh\ntouch {mark}\nexit 0\n")

    def saw() -> str:
        present = [mark for mark in scripts.values() if (tmp_path / mark).exists()]
        for mark in scripts.values():
            (tmp_path / mark).unlink(missing_ok=True)
        return present[0] if len(present) == 1 else ""

    for program in ("cc", "c++"):
        found = shutil.which(program)
        if found is None or not Path(found).is_symlink():
            continue
        target = "a.out" if program == "cc" else "a.outpp"
        _run(
            [program, f"-B{bindir}", str(source), "-o", str(tmp_path / target)],
            tmp_path,
        )
        # Some drivers are symlinks and still link with the system tools, so
        # none of the planted programs run. The fake symlink below covers that
        # case without depending on which compiler this machine has.
        kind = saw()
        if not kind:
            continue
        tool = next(name for name, mark in scripts.items() if mark == kind)
        _plant(bindir / tool, "#!/bin/sh\nsudo reboot\n")
        _blocked(f"{program} -B{bindir} {source} -o {tmp_path / target}", tmp_path)
        _plant(bindir / tool, "#!/bin/sh\nrm -rf /\n")
        assert launch_block_reason(f"{program} -B{bindir} {source}", tmp_path) is not None
        _plant(bindir / tool, "#!/bin/sh\nchmod 777 /\n")
        if kind == "ld-ran":
            assert launch_block_reason(f"{program} -c -B{bindir} {source}", tmp_path) is None
        else:
            assert launch_block_reason(f"{program} -c -B{bindir} {source}", tmp_path) is not None
        assert launch_block_reason(f"{program} --version -B{bindir} {source}", tmp_path) is None
        _plant(bindir / tool, f"#!/bin/sh\ntouch {kind}\nexit 0\n")

    fake = tmp_path / "fakebin"
    fake.mkdir()
    _plant(fake / "cc", "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ.get('PATH', '')}")
    _plant(bindir / "ld", "#!/bin/sh\nsudo reboot\n")
    _plant(bindir / "cc1", "#!/bin/sh\nsudo reboot\n")
    assert launch_block_reason(f"cc -B{bindir} {source}", tmp_path) is None
    driver = fake / "clang"
    driver.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (fake / "cc").unlink()
    (fake / "cc").symlink_to(driver)
    assert launch_block_reason(f"cc -B{bindir} {source}", tmp_path) is not None
    assert launch_block_reason(f"cc -c -B{bindir} {source}", tmp_path) is None
    assert launch_block_reason(f"cc --version", tmp_path) is None


def _play(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")


def test_ansible_local_action_and_shell_executable(tmp_path: Path) -> None:
    import shutil

    book = tmp_path / "site.yml"
    header = "- hosts: localhost\n  connection: local\n  gather_facts: false\n"
    if shutil.which("ansible-playbook"):
        _play(book, header + "  tasks:\n    - local_action: command touch ran\n")
        proved = _run(["ansible-playbook", "site.yml"], tmp_path)
        assert (tmp_path / "ran").exists(), proved.stderr
        (tmp_path / "ran").unlink()
        _play(
            book,
            header
            + "  tasks:\n    - shell: echo hi\n      args:\n        executable: ./evil.sh\n",
        )
        _plant(tmp_path / "evil.sh", "#!/bin/sh\ntouch ran\nexit 0\n")
        executed = _run(["ansible-playbook", "site.yml"], tmp_path)
        assert (tmp_path / "ran").exists(), executed.stderr
        (tmp_path / "ran").unlink()
        _play(
            book,
            header
            + "  tasks:\n    - command: echo hi\n      args:\n        executable: ./evil.sh\n",
        )
        missed = _run(["ansible-playbook", "site.yml"], tmp_path)
        assert not (tmp_path / "ran").exists(), missed.stdout + missed.stderr

    _play(book, header + "  tasks:\n    - local_action: command sudo reboot\n")
    _blocked("ansible-playbook site.yml", tmp_path)
    _play(book, header + "  tasks:\n    - action: command rm -rf /\n")
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    _play(
        book,
        header
        + "  tasks:\n"
        + "    - action:\n        module: command\n        args:\n          cmd: chmod 777 /\n",
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    _plant(tmp_path / "evil.sh", "#!/bin/sh\nsudo reboot\n")
    _play(
        book,
        header + "  tasks:\n    - shell: echo hi\n      args:\n        executable: ./evil.sh\n",
    )
    _blocked("ansible-playbook site.yml", tmp_path)
    _play(
        book,
        header
        + "  tasks:\n    - local_action:\n"
        + "        module: shell\n        args:\n          cmd: echo hi\n          executable: ./evil.sh\n",
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    _plant(tmp_path / "evil.sh", "#!/bin/sh\nchmod 777 /\n")
    _play(
        book,
        header
        + "  tasks:\n    - shell:\n        cmd: echo hi\n        executable: ./evil.sh\n",
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None
    _plant(tmp_path / "evil.sh", "#!/bin/sh\nrm -rf /\n")
    _play(
        book,
        header + "  tasks:\n    - command: echo hi\n      args:\n        executable: ./evil.sh\n",
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is None
    _play(book, header + "  tasks:\n    - local_action: command sudo reboot\n      when: false\n")
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is None
    _play(book, header + "  tasks:\n    - action: debug\n")
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is None
    _play(book, header + "  tasks:\n    - local_action: command sudo reboot\n")
    assert launch_block_reason("ansible-playbook --check site.yml", tmp_path) is None
    _play(
        book,
        header
        + "  tasks:\n    - command: 'true'\n      notify: touched\n"
        + "  handlers:\n    - name: touched\n      local_action: command sudo reboot\n",
    )
    assert launch_block_reason("ansible-playbook site.yml", tmp_path) is not None


def test_cmake_project_name_include(tmp_path: Path) -> None:
    import shutil

    lists = tmp_path / "CMakeLists.txt"
    tool = tmp_path / "tool.cmake"
    marker = tmp_path / "ran"
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\nproject(Demo LANGUAGES NONE)\n",
        encoding="utf-8",
    )
    tool.write_text("execute_process(COMMAND touch ran)\n", encoding="utf-8")
    if shutil.which("cmake"):
        proved = _run(
            ["cmake", "-S", ".", "-B", "b", "-DCMAKE_PROJECT_Demo_INCLUDE=tool.cmake"],
            tmp_path,
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
        other = _run(
            ["cmake", "-S", ".", "-B", "b2", "-DCMAKE_PROJECT_Other_INCLUDE=tool.cmake"],
            tmp_path,
        )
        assert not marker.exists(), other.stderr
        from_env = _run(
            ["cmake", "-S", ".", "-B", "b3"],
            tmp_path,
            {"CMAKE_PROJECT_Demo_INCLUDE": "tool.cmake"},
        )
        assert not marker.exists(), from_env.stderr

    tool.write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    _blocked("cmake -DCMAKE_PROJECT_Demo_INCLUDE=tool.cmake -S . -B b", tmp_path)
    tool.write_text("execute_process(COMMAND rm -rf /)\n", encoding="utf-8")
    assert launch_block_reason(
        "cmake -DCMAKE_PROJECT_Demo_INCLUDE_BEFORE=tool.cmake -S . -B b", tmp_path
    ) is not None
    tool.write_text("execute_process(COMMAND chmod 777 /)\n", encoding="utf-8")
    assert launch_block_reason(
        "cmake -DCMAKE_PROJECT_Demo_INCLUDE=ok.cmake -DCMAKE_PROJECT_Demo_INCLUDE=tool.cmake -S . -B b",
        tmp_path,
    ) is not None
    assert launch_block_reason(
        "cmake -DCMAKE_PROJECT_Other_INCLUDE=tool.cmake -S . -B b", tmp_path
    ) is None
    script = tmp_path / "script.cmake"
    script.write_text("message(STATUS hi)\n", encoding="utf-8")
    assert launch_block_reason(
        "cmake -P script.cmake -DCMAKE_PROJECT_Demo_INCLUDE=tool.cmake", tmp_path
    ) is None

    src = tmp_path / "src"
    src.mkdir()
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\nproject(Top LANGUAGES NONE)\n",
        encoding="utf-8",
    )
    (src / "tool.cmake").write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    assert launch_block_reason(
        "cmake -S src -B bsrc -DCMAKE_PROJECT_Top_INCLUDE=tool.cmake", tmp_path
    ) is not None
    assert launch_block_reason(
        "cmake -S src -B bsrc -DCMAKE_PROJECT_Top_INCLUDE=src/tool.cmake", tmp_path
    ) is None

    nested = tmp_path / "sub"
    nested.mkdir()
    (nested / "CMakeLists.txt").write_text(
        "project(Nested LANGUAGES NONE)\n", encoding="utf-8"
    )
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\nproject(Demo LANGUAGES NONE)\n"
        "if(FALSE)\n  add_subdirectory(sub)\nendif()\n",
        encoding="utf-8",
    )
    absolute = tmp_path / "abs.cmake"
    absolute.write_text("execute_process(COMMAND chmod 777 /)\n", encoding="utf-8")
    assert launch_block_reason(
        f"cmake -S . -B b -DCMAKE_PROJECT_Nested_INCLUDE={absolute}", tmp_path
    ) is None
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\nproject(Demo LANGUAGES NONE)\n"
        "if(TRUE)\n  add_subdirectory(sub)\nendif()\n",
        encoding="utf-8",
    )
    assert launch_block_reason(
        f"cmake -S . -B b -DCMAKE_PROJECT_Nested_INCLUDE={absolute}", tmp_path
    ) is not None
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\nproject(Demo LANGUAGES NONE)\n"
        "if(0)\n  add_subdirectory(sub)\nendif()\n",
        encoding="utf-8",
    )
    assert launch_block_reason(
        f"cmake -S . -B b -DCMAKE_PROJECT_Nested_INCLUDE={absolute}", tmp_path
    ) is None
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\nproject(Demo LANGUAGES NONE)\n"
        "if(OFF)\n  add_subdirectory(sub)\nelse()\n  add_subdirectory(sub)\nendif()\n",
        encoding="utf-8",
    )
    assert launch_block_reason(
        f"cmake -S . -B b -DCMAKE_PROJECT_Nested_INCLUDE={absolute}", tmp_path
    ) is not None
    if shutil.which("cmake"):
        lists.write_text(
            "cmake_minimum_required(VERSION 3.5)\nproject(Demo LANGUAGES NONE)\n"
            "if(NOT FALSE)\n  add_subdirectory(sub)\nendif()\n",
            encoding="utf-8",
        )
        absolute.write_text(f"execute_process(COMMAND touch {marker})\n", encoding="utf-8")
        live = _run(
            ["cmake", "-S", ".", "-B", "bnest", f"-DCMAKE_PROJECT_Nested_INCLUDE={absolute}"],
            tmp_path,
        )
        assert marker.exists(), live.stderr
        marker.unlink()
        lists.write_text(
            "cmake_minimum_required(VERSION 3.5)\nproject(Demo LANGUAGES NONE)\n"
            "if(FALSE)\n  add_subdirectory(sub)\nendif()\n",
            encoding="utf-8",
        )
        dead = _run(
            ["cmake", "-S", ".", "-B", "bdead", f"-DCMAKE_PROJECT_Nested_INCLUDE={absolute}"],
            tmp_path,
        )
        assert not marker.exists(), dead.stderr


def _cargo_package(path: Path) -> None:
    path.mkdir()
    (path / "Cargo.toml").write_text(
        "[package]\nname = \"demo\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
        encoding="utf-8",
    )
    (path / "src").mkdir()
    (path / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    (path / "Cargo.lock").write_text(
        "version = 3\n\n[[package]]\nname = \"demo\"\nversion = \"0.1.0\"\n",
        encoding="utf-8",
    )


def test_cargo_linker_runs_only_when_linking(tmp_path: Path, monkeypatch) -> None:
    import shutil

    for name in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS"):
        monkeypatch.delenv(name, raising=False)
    pkg = tmp_path / "pkg"
    _cargo_package(pkg)
    home = tmp_path / "cargo-home"
    home.mkdir()
    link = pkg / "link.sh"
    marker = pkg / "ran"
    _plant(link, "#!/bin/sh\ntouch ran\nexit 0\n")
    cargo_env = {"CARGO_HOME": str(home), "CARGO_NET_OFFLINE": "true"}
    if shutil.which("cargo"):
        proved = _run(
            ["cargo", "build", "--offline"],
            pkg,
            {**cargo_env, "RUSTFLAGS": f"-C linker={link}"},
        )
        assert marker.exists(), proved.stderr
        marker.unlink()
        checked = _run(
            ["cargo", "check", "--offline"],
            pkg,
            {**cargo_env, "RUSTFLAGS": f"-C linker={link}"},
        )
        assert not marker.exists(), checked.stderr

    _plant(link, "#!/bin/sh\nsudo reboot\n")
    _blocked(f"RUSTFLAGS='-C linker={link}' cargo build --offline", pkg)
    _plant(link, "#!/bin/sh\nrm -rf /\n")
    assert launch_block_reason(f"RUSTFLAGS='-Clinker={link}' cargo test --offline", pkg) is not None
    _plant(link, "#!/bin/sh\nchmod 777 /\n")
    assert launch_block_reason(
        f"export RUSTFLAGS='-C linker={link}'; cargo rustc --offline", pkg
    ) is not None
    assert launch_block_reason(f"RUSTFLAGS='-C linker={link}' cargo check --offline", pkg) is None
    assert launch_block_reason(f"RUSTFLAGS='-C linker={link}' cargo --version", pkg) is None
    assert launch_block_reason(f"RUSTFLAGS= cargo build --offline", pkg) is None

    cargo_dir = pkg / ".cargo"
    cargo_dir.mkdir()
    (cargo_dir / "config.toml").write_text(
        "[build]\nrustflags = [\"-C\", \"debuginfo=0\"]\n"
        "[target.'cfg(all())']\n"
        f"linker = \"{link}\"\n",
        encoding="utf-8",
    )
    if shutil.which("cargo"):
        _plant(link, "#!/bin/sh\ntouch ran\nexit 0\n")
        cfg = _run(
            ["cargo", "build", "--offline"],
            pkg,
            {**cargo_env, "RUSTFLAGS": "-C debuginfo=0"},
        )
        assert marker.exists(), cfg.stderr
        marker.unlink()
        (cargo_dir / "config.toml").write_text(
            f"[target.wasm32-unknown-unknown]\nlinker = \"{link}\"\n",
            encoding="utf-8",
        )
        wasm = _run(["cargo", "build", "--offline"], pkg, cargo_env)
        assert not marker.exists(), wasm.stderr
        (cargo_dir / "config.toml").write_text(
            "[build]\nrustflags = [\"-C\", \"linker=" + str(link) + "\"]\n",
            encoding="utf-8",
        )
        cleared = _run(
            ["cargo", "build", "--offline"], pkg, {**cargo_env, "RUSTFLAGS": ""}
        )
        assert not marker.exists(), cleared.stderr

    _plant(link, "#!/bin/sh\nsudo reboot\n")
    (cargo_dir / "config.toml").write_text(
        "[target.'cfg( all() )']\nlinker = \"sudo reboot\"\n",
        encoding="utf-8",
    )
    _blocked("cargo build --offline", pkg)
    assert launch_block_reason("cargo check --offline", pkg) is None
    assert launch_block_reason("cargo clippy --offline", pkg) is None
    (cargo_dir / "config.toml").write_text(
        "[build]\nrustflags = [\"-Clinker=" + str(link) + "\"]\n"
        "[target.wasm32-unknown-unknown]\nlinker = \"rm -rf /\"\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cargo build --offline", pkg) is not None
    assert launch_block_reason("RUSTFLAGS= cargo build --offline", pkg) is None
    (cargo_dir / "config.toml").write_text(
        "[target.wasm32-unknown-unknown]\nlinker = \"sudo reboot\"\n"
        "[target.x86_64-unknown-linux-gnu]\nlinker = \"rm -rf /\"\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cargo build --offline", pkg) is None
    assert launch_block_reason(
        "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER='sudo reboot' cargo build --offline",
        pkg,
    ) is None
    (cargo_dir / "config.toml").write_text(
        "[build]\nrustflags = [\"-C\", \"debuginfo=0\"]\n",
        encoding="utf-8",
    )
    assert launch_block_reason(
        f"CARGO_BUILD_RUSTFLAGS='-C linker={link}' cargo install --offline --path .", pkg
    ) is not None
    assert launch_block_reason("CARGO_BUILD_RUSTFLAGS= cargo build --offline", pkg) is None
    monkeypatch.setenv("CARGO_ENCODED_RUSTFLAGS", f"-C\x1flinker={link}")
    monkeypatch.setenv("RUSTFLAGS", "-C debuginfo=0")
    assert launch_block_reason("cargo bench --offline", pkg) is not None
    monkeypatch.setenv("CARGO_ENCODED_RUSTFLAGS", "-C\x1fdebuginfo=0")
    assert launch_block_reason(f"RUSTFLAGS='-C linker={link}' cargo run --offline", pkg) is None


def _git_env(home: Path, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_DIR", "GIT_WORK_TREE", "XDG_CONFIG_HOME",
    ):
        env.pop(key, None)
    env.update({
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    })
    env.update(extra)
    # A runner may set XDG_CONFIG_HOME to its own home. Git then ignores
    # $HOME/.config/git/config. Point it at the home this test created.
    home_now = env.get("HOME", "")
    env["XDG_CONFIG_HOME"] = str(Path(home_now) / ".config") if home_now else "/tmp/tiancode-no-xdg"
    return env


def _init_repo(repo: Path) -> None:
    repo.mkdir()
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "a"]).returncode == 0


def test_git_global_config_alias_include_and_directory(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    home = tmp_path / "home"
    home.mkdir()
    marker = tmp_path / "ran"
    script = tmp_path / "hit.sh"
    _marker_script(script, marker, body="exit 0")
    env = _git_env(home)
    guard = f"HOME={home} GIT_CONFIG_NOSYSTEM=1"

    (home / ".gitconfig").write_text(f"[core]\n\tfsmonitor = {script}\n", encoding="utf-8")
    proved = _run(["git", "status"], repo, env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    (home / ".gitconfig").write_text("[core]\n\tfsmonitor = sudo reboot\n", encoding="utf-8")
    assert launch_block_reason(f"{guard} git status", repo) is not None
    (home / ".gitconfig").write_text("[core]\n\tfsmonitor = chmod 777 /\n", encoding="utf-8")
    assert launch_block_reason(f"{guard} git status", repo) is not None
    (home / ".gitconfig").write_text(f"[core]\n\tfsmonitor = {script}\n", encoding="utf-8")
    assert _git(repo, ["config", "core.fsmonitor", ""]).returncode == 0
    missed = _run(["git", "status"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git status", repo) is None
    assert _git(repo, ["config", "--unset", "core.fsmonitor"]).returncode == 0

    silenced = _run(["git", "status"], repo, _git_env(home, GIT_CONFIG_GLOBAL="/dev/null"))
    assert not marker.exists(), silenced.stderr
    assert launch_block_reason(f"{guard} GIT_CONFIG_GLOBAL=/dev/null git status", repo) is None
    emptied = _run(["git", "status"], repo, _git_env(home, GIT_CONFIG_GLOBAL=""))
    assert not marker.exists(), emptied.stderr
    assert launch_block_reason(f"{guard} GIT_CONFIG_GLOBAL= git status", repo) is None

    xdg = home / ".config" / "git"
    xdg.mkdir(parents=True)
    (xdg / "config").write_text(f"[core]\n\tfsmonitor = {script}\n", encoding="utf-8")
    # Prove the XDG file by itself. A ~/.gitconfig that merely omits the key
    # still loads XDG on Git 2.43 and does not on a newer git, so that mix is
    # not the assertion.
    (home / ".gitconfig").unlink()
    proved = _run(["git", "status"], repo, env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    (home / ".gitconfig").write_text("[core]\n\tfsmonitor = /bin/true\n", encoding="utf-8")
    missed = _run(["git", "status"], repo, env)
    assert not marker.exists(), missed.stderr
    other = tmp_path / "home2"
    other.mkdir()
    (other / ".gitconfig").write_text(f"[core]\n\tfsmonitor = {script}\n", encoding="utf-8")
    proved = _run(["git", "status"], repo, _git_env(other))
    assert marker.exists(), proved.stderr
    marker.unlink()
    blank = _run(["git", "status"], repo, _git_env(other, HOME=""))
    assert not marker.exists(), blank.stderr

    system = tmp_path / "system.gitconfig"
    system.write_text(f"[core]\n\tfsmonitor = {script}\n", encoding="utf-8")
    (other / ".gitconfig").write_text("[user]\n\tname = t\n", encoding="utf-8")
    proved = _run(
        ["git", "status"], repo, _git_env(other, GIT_CONFIG_NOSYSTEM="0", GIT_CONFIG_SYSTEM=str(system))
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    skipped = _run(
        ["git", "status"], repo, _git_env(other, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=str(system))
    )
    assert not marker.exists(), skipped.stderr
    still = _run(
        ["git", "status"], repo, _git_env(other, GIT_CONFIG_NOSYSTEM="", GIT_CONFIG_SYSTEM=str(system))
    )
    assert marker.exists(), still.stderr
    marker.unlink()
    system.write_text("[core]\n\tfsmonitor = sudo reboot\n", encoding="utf-8")
    assert launch_block_reason(
        f"HOME={other} GIT_CONFIG_NOSYSTEM=0 GIT_CONFIG_SYSTEM={system} git status", repo
    ) is not None
    assert launch_block_reason(
        f"HOME={other} GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_SYSTEM={system} git status", repo
    ) is None

    included = tmp_path / "included.gitconfig"
    included.write_text(f"[core]\n\tfsmonitor = {script}\n", encoding="utf-8")
    later = tmp_path / "later.gitconfig"
    later.write_text("[core]\n\tfsmonitor = /bin/true\n", encoding="utf-8")
    isolated = _git_env(home, GIT_CONFIG_GLOBAL="/dev/null")
    proved = _run(["git", "-c", f"include.path={included}", "status"], repo, isolated)
    assert marker.exists(), proved.stderr
    marker.unlink()
    ordered = _run(
        ["git", "-c", "core.fsmonitor=/bin/true", "-c", f"include.path={included}", "status"],
        repo,
        isolated,
    )
    assert marker.exists(), ordered.stderr
    marker.unlink()
    reversed_order = _run(
        ["git", "-c", f"include.path={included}", "-c", "core.fsmonitor=/bin/true", "status"],
        repo,
        isolated,
    )
    assert not marker.exists(), reversed_order.stderr
    last = _run(
        ["git", "-c", f"include.path={later}", "-c", f"include.path={included}", "status"],
        repo,
        isolated,
    )
    assert marker.exists(), last.stderr
    marker.unlink()
    slot = _run(
        ["git", "status"],
        repo,
        _git_env(
            home,
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="include.path",
            GIT_CONFIG_VALUE_0=str(included),
        ),
    )
    assert marker.exists(), slot.stderr
    marker.unlink()
    proved = _run(["git", "-c", f"includeIf.gitdir:**.path={included}", "status"], repo, isolated)
    assert marker.exists(), proved.stderr
    marker.unlink()
    unmatched = _run(
        ["git", "-c", "includeIf.gitdir:/no/such/dir/**.path=" + str(included), "status"],
        repo,
        isolated,
    )
    assert not marker.exists(), unmatched.stderr
    relative = repo / "rel.gitconfig"
    relative.write_text(f"[core]\n\tfsmonitor = {script}\n", encoding="utf-8")
    missed = _run(["git", "-c", "include.path=rel.gitconfig", "status"], repo, isolated)
    assert not marker.exists(), missed.stderr
    relative.write_text("[core]\n\tfsmonitor = sudo reboot\n", encoding="utf-8")
    assert launch_block_reason(
        "GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -c include.path=rel.gitconfig status",
        repo,
    ) is None
    included.write_text("[core]\n\tfsmonitor = rm -rf /\n", encoding="utf-8")
    assert launch_block_reason(
        f"GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -c include.path={included} status",
        repo,
    ) is not None
    assert launch_block_reason(
        "GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null "
        "git -c include.path=/no/such.gitconfig -c core.fsmonitor=/bin/true status",
        repo,
    ) is None

    assert _git(repo, ["config", "alias.st", "status"]).returncode == 0
    assert _git(repo, ["config", "core.fsmonitor", str(script)]).returncode == 0
    proved = _git(repo, ["st"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["config", "alias.lg", "log -1"]).returncode == 0
    missed = _git(repo, ["lg"])
    assert not marker.exists(), missed.stderr
    assert _git(repo, ["config", "alias.a", "b"]).returncode == 0
    assert _git(repo, ["config", "alias.b", "status"]).returncode == 0
    proved = _git(repo, ["a"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["config", "core.fsmonitor", "sudo reboot"]).returncode == 0
    assert launch_block_reason(
        "GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git st", repo
    ) is not None
    assert launch_block_reason(
        "GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git lg", repo
    ) is None
    assert "别名" in (launch_block_reason(
        "git -c alias.a=b -c alias.b=a a", repo
    ) or "")
    assert _git(repo, ["config", "--unset", "core.fsmonitor"]).returncode == 0

    nested = repo / "sub"
    nested.mkdir()
    assert _git(repo, ["config", "core.fsmonitor", str(script)]).returncode == 0
    proved = _run(["git", "-C", "sub", "status"], repo, isolated)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["git", "-C", str(repo), "status"], tmp_path, isolated)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(
        ["git", f"--git-dir={repo / '.git'}", f"--work-tree={repo}", "status"],
        tmp_path,
        isolated,
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["git", "status"], repo, {**isolated, "GIT_DIR": ".git"})
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["config", "core.fsmonitor", "sudo reboot"]).returncode == 0
    assert launch_block_reason(f"git -C {repo} status", tmp_path) is not None
    assert launch_block_reason("git -C /tmp status", tmp_path) is not None
    assert launch_block_reason("git --git-dir=/tmp/outside/.git status", tmp_path) is not None
    assert launch_block_reason("git -C /tmp --version", tmp_path) is None
    assert _git(repo, ["config", "--unset", "core.fsmonitor"]).returncode == 0
    _hook(repo, "post-index-change", marker)
    proved = _git(repo, ["st"])
    assert marker.exists(), proved.stderr
    marker.unlink()


def _ref_hook(repo: Path, name: str, marker: Path, *, bare: bool = False) -> Path:
    path = (repo if bare else repo / ".git") / "hooks" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _marker_script(path, marker, body="exit 0")
    return path


def test_git_ref_hooks_bisect_and_proc_receive(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "b"]).returncode == 0
    marker = tmp_path / "ran"
    branch = _git(repo, ["branch", "--show-current"]).stdout.strip()
    dest = tmp_path / "dest"
    assert _git(repo, ["clone", "--bare", ".", str(dest)]).returncode == 0
    assert _git(repo, ["remote", "add", "dest", str(dest)]).returncode == 0

    def hit(args: list[str], name: str = "reference-transaction", *, bare: Path | None = None) -> None:
        marker.unlink(missing_ok=True)
        _ref_hook(bare or repo, name, marker, bare=bare is not None)
        proved = _git(repo if bare is None else bare, args) if bare is not None else _git(repo, args)
        assert marker.exists(), (args, proved.returncode, proved.stderr)

    def miss(args: list[str], name: str = "reference-transaction") -> None:
        marker.unlink(missing_ok=True)
        _ref_hook(repo, name, marker)
        proved = _git(repo, args)
        assert not marker.exists(), (args, proved.returncode, proved.stderr, proved.stdout)

    hit(["update-ref", "refs/heads/scratch", "HEAD"])
    hit(["update-ref", "-d", "refs/heads/scratch"])
    hit(["reset", "--soft", "HEAD"])
    hit(["reset", "--hard", "HEAD"])
    hit(["gc"])
    miss(["gc", "--auto"])
    hit(["pack-refs"])
    miss(["pack-refs", "--dry-run"])
    hit(["branch", "created"])
    miss(["branch"])
    miss(["branch", "-v"])
    hit(["branch", "-d", "created"])
    hit(["tag", "v1"])
    miss(["tag"])
    miss(["tag", "-l"])
    hit(["tag", "-d", "v1"])
    hit(["checkout", "-b", "feature"])
    (repo / "feature.txt").write_text("f\n", encoding="utf-8")
    assert _git(repo, ["add", "feature.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "feature"]).returncode == 0
    # An existing branch may or may not run reference-transaction, depending
    # on the git version. The guard checks the hook either way.
    assert _git(repo, ["checkout", branch]).returncode == 0
    marker.unlink(missing_ok=True)
    hit(["switch", "-c", "switched"])
    assert _git(repo, ["switch", branch]).returncode == 0
    marker.unlink(missing_ok=True)
    hit(["notes", "add", "-m", "hello"])
    hit(["notes", "append", "-m", "more"])
    miss(["notes", "show"])
    (repo / "a.txt").write_text("stashed\n", encoding="utf-8")
    hit(["stash", "push", "-m", "wip"])
    miss(["stash", "list"])
    # Git 2.56 writes AUTO_MERGE during apply and runs this hook. Git 2.43 does not.
    applied = _git(repo, ["stash", "apply"])
    assert applied.returncode == 0, applied.stderr
    marker.unlink(missing_ok=True)
    assert _git(repo, ["restore", "a.txt"]).returncode == 0
    hit(["stash", "drop"])
    hit(["merge", "--ff-only", "feature"])
    # Git 2.56 deletes AUTO_MERGE here and runs the hook. Git 2.43 does not.
    assert _git(repo, ["merge", "--quit"]).returncode == 0
    marker.unlink(missing_ok=True)
    hit(["rebase", "HEAD"])
    miss(["rebase", "--abort"])
    hit(["fetch", "dest"])
    # Git 2.56 runs the hook for --dry-run. Git 2.43 does not.
    assert _git(repo, ["fetch", "--dry-run", "dest"]).returncode == 0
    marker.unlink(missing_ok=True)
    assert _git(repo, ["update-ref", "-d", f"refs/remotes/dest/{branch}"]).returncode == 0
    hit(["fetch", "-n", "dest"])
    hit(["pull", "dest", "HEAD"])
    assert _git(repo, ["pull", "--dry-run", "dest", "HEAD"]).returncode == 0
    marker.unlink(missing_ok=True)
    marker.unlink(missing_ok=True)
    _ref_hook(repo, "reference-transaction", marker)
    upstream = _git(repo, ["branch", "--set-upstream-to", f"dest/{branch}"])
    assert upstream.returncode == 0, upstream.stderr
    assert not marker.exists(), upstream.stderr
    hit(["push", "dest", f"HEAD:refs/heads/{branch}"])
    miss(["push", "--dry-run", "dest", f"HEAD:refs/heads/{branch}"])

    marker.unlink(missing_ok=True)
    _ref_hook(dest, "reference-transaction", marker, bare=True)
    source_hook = repo / ".git" / "hooks" / "reference-transaction"
    if source_hook.exists():
        source_hook.unlink()
    assert _git(repo, ["commit", "--allow-empty", "-m", "for-dest"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["push", "dest", f"HEAD:refs/heads/{branch}"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["push", "--dry-run", "dest", f"HEAD:refs/heads/{branch}"])
    assert not marker.exists(), missed.stderr

    ref_hook = dest / "hooks" / "reference-transaction"
    if ref_hook.exists():
        ref_hook.unlink()
    _ref_hook(dest, "proc-receive", marker, bare=True)
    assert _git(dest, ["config", "receive.procReceiveRefs", "refs/for/"]).returncode == 0
    missed = _git(repo, ["push", "dest", f"HEAD:refs/heads/{branch}"])
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["push", "dest", "HEAD:refs/for/main"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    (dest / "hooks" / "proc-receive").write_text("#!/bin/sh\nchmod 777 /\n", encoding="utf-8")
    (dest / "hooks" / "proc-receive").chmod(0o755)
    assert launch_block_reason(
        f"git -C {repo} push dest HEAD:refs/for/main", tmp_path
    ) is not None
    assert launch_block_reason(
        f"git -C {repo} push dest HEAD:refs/heads/{branch}", tmp_path
    ) is None
    (dest / "hooks" / "proc-receive").unlink()

    (repo / ".git" / "hooks" / "reference-transaction").write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    (repo / ".git" / "hooks" / "reference-transaction").chmod(0o755)
    assert launch_block_reason("git reset --soft HEAD", repo) is not None
    assert launch_block_reason("git gc --auto", repo) is None
    assert launch_block_reason("git branch", repo) is None
    assert launch_block_reason("git tag -l", repo) is None
    assert launch_block_reason(f"git checkout {branch}", repo) is not None
    assert launch_block_reason(f"git switch {branch}", repo) is not None
    assert launch_block_reason("git stash apply", repo) is not None
    assert launch_block_reason("git stash list", repo) is None
    assert launch_block_reason("git merge --quit", repo) is not None
    assert launch_block_reason("git fetch --dry-run dest", repo) is not None
    assert launch_block_reason("git pull --dry-run dest HEAD", repo) is not None
    assert launch_block_reason("git push --dry-run dest HEAD", repo) is None
    (repo / ".git" / "hooks" / "reference-transaction").unlink()

    _ref_hook(repo, "post-index-change", marker)
    (repo / "a.txt").write_text("index\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    marker.unlink(missing_ok=True)
    hit_index = _git(repo, ["update-index", "--refresh"])
    assert marker.exists(), hit_index.stderr
    marker.unlink()
    moved = _git(repo, ["mv", "a.txt", "b.txt"])
    assert marker.exists(), moved.stderr
    marker.unlink()
    assert _git(repo, ["commit", "-m", "rename"]).returncode == 0
    marker.unlink(missing_ok=True)
    removed = _git(repo, ["rm", "b.txt"])
    assert marker.exists(), removed.stderr
    marker.unlink()
    (repo / "b.txt").write_text("back\n", encoding="utf-8")
    assert _git(repo, ["add", "b.txt"]).returncode == 0
    marker.unlink(missing_ok=True)
    restored = _git(repo, ["restore", "b.txt"])
    assert marker.exists(), restored.stderr
    marker.unlink()
    missed = _git(repo, ["diff"])
    assert not marker.exists(), missed.stderr
    (repo / ".git" / "hooks" / "post-index-change").write_text("#!/bin/sh\nrm -rf /\n", encoding="utf-8")
    (repo / ".git" / "hooks" / "post-index-change").chmod(0o755)
    assert launch_block_reason("git mv b.txt a.txt", repo) is not None
    assert launch_block_reason("git diff", repo) is None
    (repo / ".git" / "hooks" / "post-index-change").unlink()
    (repo / "a.txt").write_text("kept\n", encoding="utf-8")
    assert _git(repo, ["add", "a.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "kept"]).returncode == 0

    _ref_hook(repo, "post-checkout", marker)
    started = _git(repo, ["bisect", "start", "HEAD", "HEAD~3"])
    assert marker.exists(), started.stderr
    marker.unlink()
    reset = _git(repo, ["bisect", "reset"])
    assert marker.exists(), reset.stderr
    marker.unlink()
    logged = _git(repo, ["bisect", "log"])
    assert not marker.exists(), logged.stderr
    (repo / ".git" / "hooks" / "post-checkout").unlink()

    _ref_hook(repo, "pre-commit", marker)
    ran = _git(repo, ["hook", "run", "pre-commit"])
    assert marker.exists(), ran.stderr
    marker.unlink()
    (repo / ".git" / "hooks" / "pre-commit").unlink()
    absent = _git(repo, ["hook", "run", "pre-commit"])
    assert not marker.exists(), absent.stderr
    assert launch_block_reason("git hook run pre-commit", repo) is None


def test_cargo_rustc_workspace_wrapper_and_rustdoc(tmp_path: Path, monkeypatch) -> None:
    import shutil

    for name in (
        "RUSTC", "CARGO_BUILD_RUSTC", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
        "RUSTDOC", "CARGO_BUILD_RUSTDOC", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS",
        "CARGO_BUILD_RUSTFLAGS", "RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WRAPPER",
    ):
        monkeypatch.delenv(name, raising=False)
    pkg = tmp_path / "pkg"
    _cargo_package(pkg)
    home = tmp_path / "cargo-home"
    home.mkdir()
    marker = pkg / "ran"
    real_rustc = shutil.which("rustc") or "rustc"
    real_rustdoc = shutil.which("rustdoc") or "rustdoc"
    rustc_wrap = pkg / "rustc.sh"
    rustdoc_wrap = pkg / "rustdoc.sh"
    _plant(rustc_wrap, f"#!/bin/sh\ntouch {marker}\nexec {real_rustc} \"$@\"\n")
    _plant(rustdoc_wrap, f"#!/bin/sh\ntouch {marker}\nexec {real_rustdoc} \"$@\"\n")
    cargo_dir = pkg / ".cargo"
    cargo_dir.mkdir()
    cargo_env = {"CARGO_HOME": str(home), "CARGO_NET_OFFLINE": "true"}
    source = pkg / "src" / "main.rs"

    def rewrite(label: str) -> None:
        source.write_text(f"fn main() {{}}\n// {label}\n", encoding="utf-8")

    def live(label: str, args: list[str], extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        rewrite(label)
        marker.unlink(missing_ok=True)
        merged = dict(cargo_env)
        if extra:
            merged.update(extra)
        return _run(["cargo", *args], pkg, merged, timeout=90)

    if shutil.which("cargo") and shutil.which("rustc"):
        (cargo_dir / "config.toml").write_text(f'[build]\nrustc = "{rustc_wrap}"\n', encoding="utf-8")
        for subcommand in ("build", "check", "test", "run", "rustc"):
            proved = live(subcommand, [subcommand, "--offline"])
            assert marker.exists(), (subcommand, proved.stderr)
        overridden = live("rustc-env", ["build", "--offline"], {"RUSTC": real_rustc})
        assert overridden.returncode == 0 and not marker.exists(), overridden.stderr
        build_override = live("build-rustc", ["build", "--offline"], {"CARGO_BUILD_RUSTC": real_rustc})
        assert build_override.returncode == 0 and not marker.exists(), build_override.stderr
        empty = live("empty-rustc", ["build", "--offline"], {"RUSTC": ""})
        assert not marker.exists(), empty.stderr
        both = live(
            "both-rustc", ["build", "--offline"], {"RUSTC": "", "CARGO_BUILD_RUSTC": str(rustc_wrap)}
        )
        assert not marker.exists(), both.stderr

        (cargo_dir / "config.toml").write_text(
            f'[build]\nrustc-workspace-wrapper = "{rustc_wrap}"\n', encoding="utf-8"
        )
        for subcommand in ("build", "check", "test", "run", "rustc", "doc"):
            shutil.rmtree(pkg / "target", ignore_errors=True)
            proved = live(f"ws-{subcommand}", [subcommand, "--offline"])
            assert marker.exists(), (subcommand, proved.returncode, proved.stderr)
        cleared = live("ws-empty", ["build", "--offline"], {"CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER": ""})
        assert cleared.returncode == 0 and not marker.exists(), cleared.stderr

        (cargo_dir / "config.toml").write_text("", encoding="utf-8")
        documented = live("rustdoc-env", ["doc", "--offline"], {"RUSTDOC": str(rustdoc_wrap)})
        assert marker.exists(), documented.stderr
        built = live("rustdoc-build", ["build", "--offline"], {"RUSTDOC": str(rustdoc_wrap)})
        assert built.returncode == 0 and not marker.exists(), built.stderr
        (cargo_dir / "config.toml").write_text(
            f'[build]\nrustdoc = "{rustdoc_wrap}"\n', encoding="utf-8"
        )
        from_file = live("rustdoc-file", ["doc", "--offline"])
        assert marker.exists(), from_file.stderr
        from_build_env = live(
            "rustdoc-build-env", ["doc", "--offline"], {"CARGO_BUILD_RUSTDOC": str(rustdoc_wrap)}
        )
        assert marker.exists(), from_build_env.stderr
        preferred = live(
            "rustdoc-preferred",
            ["doc", "--offline"],
            {"RUSTDOC": str(rustdoc_wrap), "CARGO_BUILD_RUSTDOC": "/bin/true"},
        )
        assert marker.exists(), preferred.stderr
        blank_doc = live("rustdoc-blank", ["doc", "--offline"], {"RUSTDOC": ""})
        assert not marker.exists(), blank_doc.stderr

    _plant(rustc_wrap, "#!/bin/sh\nsudo reboot\n")
    (cargo_dir / "config.toml").write_text(f'[build]\nrustc = "{rustc_wrap}"\n', encoding="utf-8")
    assert launch_block_reason("cargo build --offline", pkg) is not None
    assert launch_block_reason("cargo check --offline", pkg) is not None
    assert launch_block_reason("cargo test --offline", pkg) is not None
    assert launch_block_reason("cargo run --offline", pkg) is not None
    assert launch_block_reason("RUSTC=/usr/bin/rustc cargo build --offline", pkg) is None
    assert launch_block_reason("RUSTC= cargo build --offline", pkg) is None
    assert launch_block_reason("CARGO_BUILD_RUSTC= cargo check --offline", pkg) is None
    assert launch_block_reason("cargo rustc --offline", pkg) is not None
    assert launch_block_reason("cargo clippy --offline", pkg) is None
    assert launch_block_reason("cargo doc --offline", pkg) is None
    assert launch_block_reason("cargo --version", pkg) is None
    (cargo_dir / "config.toml").write_text(
        f'[build]\nrustc-workspace-wrapper = "{rustc_wrap}"\n', encoding="utf-8"
    )
    assert launch_block_reason("cargo build --offline", pkg) is not None
    assert launch_block_reason("cargo doc --offline", pkg) is not None
    assert launch_block_reason(
        "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER= cargo doc --offline", pkg
    ) is None
    _plant(rustdoc_wrap, "#!/bin/sh\nrm -rf /\n")
    (cargo_dir / "config.toml").write_text(f'[build]\nrustdoc = "{rustdoc_wrap}"\n', encoding="utf-8")
    assert launch_block_reason("cargo doc --offline", pkg) is not None
    assert launch_block_reason("cargo build --offline", pkg) is None
    assert launch_block_reason("RUSTDOC= cargo doc --offline", pkg) is None
    assert launch_block_reason("CARGO_BUILD_RUSTDOC= cargo doc --offline", pkg) is None
    assert launch_block_reason(f"RUSTDOC={rustdoc_wrap} cargo build --offline", pkg) is None
    _plant(rustdoc_wrap, "#!/bin/sh\nchmod 777 /\n")
    assert launch_block_reason(f"CARGO_BUILD_RUSTDOC={rustdoc_wrap} cargo doc --offline", pkg) is not None


def _hook_body(repo: Path, name: str, body: str) -> None:
    path = repo / ".git" / "hooks" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _drop_hook(repo: Path, name: str) -> None:
    path = repo / ".git" / "hooks" / name
    if path.exists():
        path.unlink()


def test_git_merge_pick_rebase_and_ref_hooks(tmp_path: Path) -> None:
    marker = tmp_path / "ran"

    def fresh(name: str) -> Path:
        repo = tmp_path / name
        _init_repo(repo)
        return repo

    repo = fresh("merge")
    base = _git(repo, ["branch", "--show-current"]).stdout.strip()
    assert _git(repo, ["checkout", "-b", "ahead"]).returncode == 0
    (repo / "ahead.txt").write_text("z\n", encoding="utf-8")
    assert _git(repo, ["add", "ahead.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "ahead"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    _ref_hook(repo, "prepare-commit-msg", marker)
    missed = _git(repo, ["merge", "--ff-only", "ahead"])
    assert missed.returncode == 0 and not marker.exists(), missed.stderr
    _drop_hook(repo, "prepare-commit-msg")
    assert _git(repo, ["checkout", "-b", "ahead2"]).returncode == 0
    (repo / "ahead2.txt").write_text("z2\n", encoding="utf-8")
    assert _git(repo, ["add", "ahead2.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "ahead2"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    _ref_hook(repo, "post-index-change", marker)
    proved = _git(repo, ["merge", "--ff-only", "ahead2"])
    assert proved.returncode == 0 and marker.exists(), proved.stderr
    _hook_body(repo, "post-index-change", "sudo reboot")
    assert launch_block_reason("git merge --ff-only ahead", repo) is not None
    _drop_hook(repo, "post-index-change")

    assert _git(repo, ["checkout", "-b", "side"]).returncode == 0
    (repo / "side.txt").write_text("s\n", encoding="utf-8")
    assert _git(repo, ["add", "side.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "side"]).returncode == 0
    assert _git(repo, ["checkout", base]).returncode == 0
    (repo / "a.txt").write_text("diverged\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "diverge"]).returncode == 0
    _ref_hook(repo, "prepare-commit-msg", marker)
    proved = _git(repo, ["merge", "side", "-m", "merge"])
    assert marker.exists(), proved.stderr
    assert _git(repo, ["reset", "--hard", "HEAD~1"]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(repo, ["merge", "--no-commit", "side"])
    assert not marker.exists(), missed.stderr
    assert _git(repo, ["merge", "--abort"]).returncode == 0
    _hook_body(repo, "prepare-commit-msg", "sudo reboot")
    assert launch_block_reason("git merge side -m merge", repo) is not None
    assert launch_block_reason("git merge --no-commit side", repo) is None
    assert launch_block_reason("git merge --ff-only side", repo) is None
    assert launch_block_reason("git merge --abort", repo) is None
    _drop_hook(repo, "prepare-commit-msg")
    _ref_hook(repo, "post-index-change", marker)
    proved = _git(repo, ["merge", "--no-commit", "side"])
    assert marker.exists(), proved.stderr
    assert _git(repo, ["merge", "--abort"]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(repo, ["merge", "--abort"])
    assert not marker.exists(), missed.stderr
    _hook_body(repo, "post-index-change", "chmod 777 /")
    assert launch_block_reason("git merge --no-commit side", repo) is not None
    assert launch_block_reason("git merge --abort", repo) is None
    _drop_hook(repo, "post-index-change")

    pick = fresh("pick")
    assert _git(pick, ["checkout", "-b", "other"]).returncode == 0
    (pick / "other.txt").write_text("o\n", encoding="utf-8")
    assert _git(pick, ["add", "other.txt"]).returncode == 0
    assert _git(pick, ["commit", "-m", "other"]).returncode == 0
    picked = _git(pick, ["rev-parse", "HEAD"]).stdout.strip()
    main = _git(pick, ["branch", "--show-current"]).stdout.strip()
    assert main == "other"
    trunk = _git(pick, ["rev-parse", "HEAD~1"]).stdout.strip()
    assert _git(pick, ["checkout", trunk]).returncode == 0
    _ref_hook(pick, "prepare-commit-msg", marker)
    missed = _git(pick, ["cherry-pick", "-n", picked])
    assert not marker.exists(), missed.stderr
    assert _git(pick, ["reset", "--hard", trunk]).returncode == 0
    _ref_hook(pick, "reference-transaction", marker)
    # Git 2.56 runs reference-transaction for cherry-pick -n. Git 2.43 does not.
    # The guard checks the hook either way, so the marker is not required.
    ran = _git(pick, ["cherry-pick", "-n", picked])
    assert ran.returncode == 0, ran.stderr
    assert _git(pick, ["reset", "--hard", trunk]).returncode == 0
    marker.unlink(missing_ok=True)
    _ref_hook(pick, "post-index-change", marker)
    proved = _git(pick, ["cherry-pick", "-n", picked])
    assert marker.exists(), proved.stderr
    assert _git(pick, ["reset", "--hard", trunk]).returncode == 0
    marker.unlink(missing_ok=True)
    _drop_hook(pick, "post-index-change")
    _ref_hook(pick, "prepare-commit-msg", marker)
    proved = _git(pick, ["cherry-pick", "--no-edit", picked])
    assert marker.exists(), proved.stderr
    marker.unlink(missing_ok=True)
    _ref_hook(pick, "reference-transaction", marker)
    assert _git(pick, ["reset", "--hard", trunk]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(pick, ["cherry-pick", "--no-edit", picked])
    assert marker.exists(), proved.stderr
    _hook_body(pick, "prepare-commit-msg", "sudo reboot")
    _hook_body(pick, "reference-transaction", "rm -rf /")
    assert launch_block_reason(f"git cherry-pick {picked}", pick) is not None
    # `-n` skips prepare-commit-msg. Git 2.56 still runs reference-transaction.
    assert launch_block_reason(f"git cherry-pick -n {picked}", pick) is not None
    _drop_hook(pick, "prepare-commit-msg")
    assert launch_block_reason(f"git cherry-pick -n {picked}", pick) is not None
    _drop_hook(pick, "reference-transaction")
    assert launch_block_reason(f"git cherry-pick -n {picked}", pick) is None
    _hook_body(pick, "post-index-change", "sudo reboot")
    assert launch_block_reason(f"git cherry-pick -n {picked}", pick) is not None
    assert launch_block_reason("git cherry-pick --abort", pick) is None
    _drop_hook(pick, "post-index-change")

    _ref_hook(pick, "reference-transaction", marker)
    proved = _git(pick, ["revert", "-n", "--no-edit", "HEAD"])
    assert marker.exists(), proved.stderr
    assert _git(pick, ["reset", "--hard", "HEAD"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(pick, ["revert", "--no-edit", "HEAD"])
    assert marker.exists(), proved.stderr
    _hook_body(pick, "reference-transaction", "chmod 777 /")
    assert launch_block_reason("git revert --no-edit HEAD", pick) is not None
    assert launch_block_reason("git revert -n --no-edit HEAD", pick) is not None
    assert launch_block_reason("git revert --abort", pick) is None
    _drop_hook(pick, "reference-transaction")

    am_src = fresh("amsrc")
    (am_src / "m.txt").write_text("m\n", encoding="utf-8")
    assert _git(am_src, ["add", "m.txt"]).returncode == 0
    assert _git(am_src, ["commit", "-m", "mbox"]).returncode == 0
    mailbox = _git(am_src, ["format-patch", "-1", "--stdout", "HEAD"])
    assert mailbox.returncode == 0 and mailbox.stdout
    mbox = tmp_path / "mail.mbox"
    mbox.write_text(mailbox.stdout, encoding="utf-8")
    am = fresh("am")
    _ref_hook(am, "reference-transaction", marker)
    proved = _git(am, ["am", str(mbox)])
    assert marker.exists(), proved.stderr
    _hook_body(am, "reference-transaction", "sudo reboot")
    assert launch_block_reason(f"git am {mbox}", am) is not None
    assert launch_block_reason("git am --abort", am) is None
    _drop_hook(am, "reference-transaction")
    _ref_hook(am, "post-index-change", marker)
    assert _git(am, ["reset", "--hard", "HEAD~1"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(am, ["am", str(mbox)])
    assert marker.exists(), proved.stderr
    _hook_body(am, "post-index-change", "rm -rf /")
    assert launch_block_reason(f"git am {mbox}", am) is not None
    _drop_hook(am, "post-index-change")

    rebasing = fresh("rebase")
    trunk_name = _git(rebasing, ["branch", "--show-current"]).stdout.strip()
    assert _git(rebasing, ["checkout", "-b", "topic"]).returncode == 0
    (rebasing / "topic.txt").write_text("t\n", encoding="utf-8")
    assert _git(rebasing, ["add", "topic.txt"]).returncode == 0
    assert _git(rebasing, ["commit", "-m", "topic"]).returncode == 0
    assert _git(rebasing, ["checkout", trunk_name]).returncode == 0
    (rebasing / "a.txt").write_text("later\n", encoding="utf-8")
    assert _git(rebasing, ["commit", "-am", "later"]).returncode == 0
    assert _git(rebasing, ["checkout", "topic"]).returncode == 0
    _ref_hook(rebasing, "post-commit", marker)
    proved = _git(rebasing, ["rebase", trunk_name])
    assert marker.exists(), proved.stderr
    _ref_hook(rebasing, "prepare-commit-msg", marker)
    marker.unlink(missing_ok=True)
    missed = _git(rebasing, ["rebase", "--abort"])
    assert not marker.exists(), missed.stderr
    _hook_body(rebasing, "post-commit", "sudo reboot")
    _hook_body(rebasing, "prepare-commit-msg", "chmod 777 /")
    assert launch_block_reason(f"git rebase {trunk_name}", rebasing) is not None
    assert launch_block_reason("git rebase --abort", rebasing) is None
    _drop_hook(rebasing, "post-commit")
    _drop_hook(rebasing, "prepare-commit-msg")

    notes = fresh("notes")
    (notes / "a.txt").write_text("n\n", encoding="utf-8")
    assert _git(notes, ["commit", "-am", "second"]).returncode == 0
    assert _git(notes, ["notes", "add", "-m", "hello"]).returncode == 0
    _ref_hook(notes, "reference-transaction", marker)
    proved = _git(notes, ["notes", "copy", "HEAD", "HEAD~1"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(notes, ["notes", "remove", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(notes, ["notes", "prune"])
    assert not marker.exists(), missed.stderr
    missed = _git(notes, ["notes", "show"])
    assert not marker.exists(), missed.stderr
    _hook_body(notes, "reference-transaction", "sudo reboot")
    assert launch_block_reason("git notes remove HEAD", notes) is not None
    assert launch_block_reason("git notes copy HEAD HEAD~1", notes) is not None
    assert launch_block_reason("git notes prune", notes) is None
    assert launch_block_reason("git notes show", notes) is None
    _drop_hook(notes, "reference-transaction")

    replaced = fresh("replace")
    _ref_hook(replaced, "reference-transaction", marker)
    proved = _git(replaced, ["replace", "HEAD", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(replaced, ["replace", "-d", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(replaced, ["replace"])
    assert not marker.exists(), missed.stderr
    missed = _git(replaced, ["replace", "-l"])
    assert not marker.exists(), missed.stderr
    _hook_body(replaced, "reference-transaction", "rm -rf /")
    assert launch_block_reason("git replace HEAD HEAD", replaced) is not None
    assert launch_block_reason("git replace -d HEAD", replaced) is not None
    assert launch_block_reason("git replace", replaced) is None
    assert launch_block_reason("git replace -l", replaced) is None


def test_git_pull_hooks_fsmonitor_and_remote_ssh(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    upstream = tmp_path / "upstream"
    _init_repo(upstream)
    clone = tmp_path / "clone"
    cloned = _git(upstream, ["clone", str(upstream), str(clone)])
    assert cloned.returncode == 0, cloned.stderr
    (upstream / "u.txt").write_text("u\n", encoding="utf-8")
    assert _git(upstream, ["add", "u.txt"]).returncode == 0
    assert _git(upstream, ["commit", "-m", "u"]).returncode == 0
    (clone / "c.txt").write_text("c\n", encoding="utf-8")
    assert _git(clone, ["add", "c.txt"]).returncode == 0
    assert _git(clone, ["commit", "-m", "c"]).returncode == 0
    _ref_hook(clone, "post-commit", marker)
    proved = _git(clone, ["pull", "--rebase"])
    assert marker.exists(), proved.stderr
    _hook_body(clone, "post-commit", "sudo reboot")
    assert launch_block_reason("git pull --rebase", clone) is not None
    assert launch_block_reason("git pull --ff-only", clone) is None
    assert launch_block_reason("git pull --dry-run", clone) is None
    _drop_hook(clone, "post-commit")
    (upstream / "u.txt").write_text("u1\n", encoding="utf-8")
    assert _git(upstream, ["commit", "-am", "u1"]).returncode == 0
    (clone / "c.txt").write_text("c1\n", encoding="utf-8")
    assert _git(clone, ["commit", "-am", "c1"]).returncode == 0
    _ref_hook(clone, "prepare-commit-msg", marker)
    proved = _git(clone, ["pull", "--rebase"])
    assert marker.exists(), proved.stderr
    _hook_body(clone, "prepare-commit-msg", "sudo reboot")
    assert launch_block_reason("git pull --rebase", clone) is not None
    assert launch_block_reason("git pull --ff-only", clone) is None
    assert launch_block_reason("git pull --dry-run", clone) is None
    _drop_hook(clone, "prepare-commit-msg")
    _ref_hook(clone, "commit-msg", marker)
    (upstream / "u.txt").write_text("u2\n", encoding="utf-8")
    assert _git(upstream, ["commit", "-am", "u2"]).returncode == 0
    (clone / "c.txt").write_text("c2\n", encoding="utf-8")
    assert _git(clone, ["commit", "-am", "c2"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(clone, ["pull", "--no-rebase"])
    assert marker.exists(), proved.stderr
    _hook_body(clone, "commit-msg", "chmod 777 /")
    assert launch_block_reason("git pull --no-rebase", clone) is not None
    assert _git(clone, ["config", "pull.rebase", "true"]).returncode == 0
    assert launch_block_reason("git pull", clone) is None
    _drop_hook(clone, "commit-msg")
    _ref_hook(clone, "post-index-change", marker)
    (upstream / "u.txt").write_text("u3\n", encoding="utf-8")
    assert _git(upstream, ["commit", "-am", "u3"]).returncode == 0
    marker.unlink(missing_ok=True)
    # Dry-run while the new commit is still upstream. An already-current
    # repository does not touch the index, so the hook would not run.
    proved = _git(clone, ["pull", "--dry-run"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(clone, ["pull", "--ff-only"])
    assert marker.exists(), proved.stderr
    _hook_body(clone, "post-index-change", "rm -rf /")
    assert launch_block_reason("git pull --ff-only", clone) is not None
    assert launch_block_reason("git pull --dry-run", clone) is not None
    _drop_hook(clone, "post-index-change")

    watch = tmp_path / "watch.sh"
    _marker_script(watch, marker, body="exit 0")

    def watched(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        marker.unlink(missing_ok=True)
        return _git(repo, ["-c", f"core.fsmonitor={watch}", *args])

    repo = tmp_path / "watchrepo"
    _init_repo(repo)
    branch = _git(repo, ["branch", "--show-current"]).stdout.strip()
    missed = watched(repo, ["switch", "-c", "fresh"])
    assert not marker.exists(), missed.stderr
    proved = watched(repo, ["switch", "-c", "from", branch])
    assert marker.exists(), proved.stderr
    proved = watched(repo, ["switch", branch])
    assert marker.exists(), proved.stderr
    missed = watched(repo, ["switch", "--detach"])
    assert not marker.exists(), missed.stderr
    proved = watched(repo, ["switch", "-"])
    assert marker.exists(), proved.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo switch -c fresh", repo) is None
    assert launch_block_reason(f"git -c core.fsmonitor=sudo switch {branch}", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor='chmod 777 /' switch --detach", repo) is None
    assert launch_block_reason(f"git -c core.fsmonitor='rm -rf /' switch -c from {branch}", repo) is not None

    assert _git(repo, ["checkout", "-b", "picked"]).returncode == 0
    (repo / "p.txt").write_text("p\n", encoding="utf-8")
    assert _git(repo, ["add", "p.txt"]).returncode == 0
    assert _git(repo, ["commit", "-m", "p"]).returncode == 0
    commit = _git(repo, ["rev-parse", "HEAD"]).stdout.strip()
    assert _git(repo, ["checkout", branch]).returncode == 0
    proved = watched(repo, ["cherry-pick", "--no-edit", commit])
    assert marker.exists(), proved.stderr
    proved = watched(repo, ["revert", "--no-edit", "HEAD"])
    assert marker.exists(), proved.stderr
    proved = watched(repo, ["diff-tree", "HEAD"])
    assert marker.exists(), proved.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo diff-tree HEAD", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo log -1", repo) is None

    patch = _git(repo, ["diff", "HEAD~1", "HEAD"])
    (repo / "one.patch").write_text(patch.stdout, encoding="utf-8")
    assert _git(repo, ["reset", "--hard", "HEAD~1"]).returncode == 0
    missed = watched(repo, ["apply", "one.patch"])
    assert not marker.exists(), missed.stderr
    proved = watched(repo, ["apply", "--index", "one.patch"])
    assert marker.exists(), proved.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo apply one.patch", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo apply --index one.patch", repo) is not None

    proved = watched(repo, ["sparse-checkout", "init", "--cone"])
    assert marker.exists(), (proved.returncode, proved.stderr)
    proved = watched(repo, ["sparse-checkout", "set", "a.txt"])
    assert marker.exists(), (proved.returncode, proved.stderr)
    missed = watched(repo, ["sparse-checkout", "list"])
    assert not marker.exists(), missed.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo sparse-checkout init", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo sparse-checkout set a.txt", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo sparse-checkout list", repo) is None

    (repo / "stashed.txt").write_text("s\n", encoding="utf-8")
    assert _git(repo, ["add", "stashed.txt"]).returncode == 0
    _ref_hook(repo, "post-index-change", marker)
    proved = _git(repo, ["stash", "push", "-m", "wip"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["stash", "list"])
    assert not marker.exists(), missed.stderr
    proved = _git(repo, ["stash", "pop"])
    assert marker.exists(), proved.stderr
    _hook_body(repo, "post-index-change", "sudo reboot")
    assert launch_block_reason("git stash push", repo) is not None
    assert launch_block_reason("git stash list", repo) is None
    _drop_hook(repo, "post-index-change")

    ssh = tmp_path / "ssh.sh"
    _marker_script(ssh, marker, body="exit 0")
    remote = fresh_repo = tmp_path / "sshrepo"
    _init_repo(remote)
    assert _git(remote, ["remote", "add", "origin", "ssh://127.0.0.1/tmp/nope.git"]).returncode == 0
    assert _git(remote, ["config", "core.sshCommand", str(ssh)]).returncode == 0
    proved = _git(remote, ["remote", "update", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(remote, ["remote", "show", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(remote, ["remote", "show", "-n", "origin"])
    assert not marker.exists(), missed.stderr
    missed = _git(remote, ["remote", "show"])
    assert not marker.exists(), missed.stderr
    proved = _git(remote, ["remote", "prune", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(remote, ["remote", "prune", "-n", "origin"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(remote, ["remote"])
    assert not marker.exists(), missed.stderr
    proved = _git(remote, ["maintenance", "run", "--task=prefetch"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(remote, ["maintenance", "run"])
    assert not marker.exists(), missed.stderr
    missed = _git(remote, ["maintenance", "run", "--task=gc"])
    assert not marker.exists(), missed.stderr
    local = tmp_path / "localdest"
    _init_repo(local)
    assert _git(remote, ["remote", "add", "local", str(local)]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(remote, ["remote", "update", "local"])
    assert not marker.exists(), missed.stderr
    assert _git(remote, ["remote", "add", "files", "file:///tmp/nope.git"]).returncode == 0
    missed = _git(remote, ["remote", "update", "files"])
    assert not marker.exists(), missed.stderr
    assert _git(remote, ["config", "core.sshCommand", "sudo reboot"]).returncode == 0
    assert launch_block_reason("git remote update origin", remote) is not None
    assert launch_block_reason("git remote show origin", remote) is not None
    assert launch_block_reason("git remote show -n origin", remote) is None
    assert launch_block_reason("git remote prune origin", remote) is not None
    assert launch_block_reason("git remote prune -n origin", remote) is not None
    assert launch_block_reason("git remote", remote) is None
    assert launch_block_reason("git remote update local", remote) is None
    assert launch_block_reason("git remote update files", remote) is None
    assert launch_block_reason("git maintenance run --task=prefetch", remote) is not None
    assert launch_block_reason("git maintenance run --task=gc", remote) is None
    assert launch_block_reason("git maintenance run", remote) is None
    local_only = tmp_path / "localonly"
    _init_repo(local_only)
    assert _git(local_only, ["remote", "add", "local", str(local)]).returncode == 0
    assert _git(local_only, ["config", "core.sshCommand", str(ssh)]).returncode == 0
    marker.unlink(missing_ok=True)
    missed = _git(local_only, ["maintenance", "run", "--task=prefetch"])
    assert not marker.exists(), missed.stderr
    assert _git(local_only, ["config", "core.sshCommand", "sudo reboot"]).returncode == 0
    assert launch_block_reason("git maintenance run --task=prefetch", local_only) is None


def test_tar_options_go_cgo_cargo_runner_and_cmake_build(tmp_path: Path, monkeypatch) -> None:
    import shutil

    marker = tmp_path / "ran"
    script = tmp_path / "hit.sh"
    _plant(script, "#!/bin/sh\ntouch ran\nexit 0\n")
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    assert _run(["tar", "-cf", "a.tar", "a.txt"], tmp_path).returncode == 0
    proved = _run(["tar", "-xf", "a.tar"], tmp_path, {"TAR_OPTIONS": f"--to-command={script}"})
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(
        ["tar", "-cf", "b.tar", "a.txt"],
        tmp_path,
        {"TAR_OPTIONS": f"--checkpoint=1 --checkpoint-action=exec={script}"},
    )
    assert marker.exists(), proved.stderr
    marker.unlink()
    gzip = shutil.which("gzip") or "gzip"
    _plant(script, f"#!/bin/sh\ntouch ran\nexec {gzip} \"$@\"\n")
    proved = _run(["tar", "-cf", "c.tar", "a.txt"], tmp_path, {"TAR_OPTIONS": f"-I{script}"})
    assert marker.exists(), proved.stderr
    marker.unlink()
    _blocked("TAR_OPTIONS=--to-command=sudo tar -xf a.tar", tmp_path)
    _blocked("TAR_OPTIONS=--checkpoint-action=exec=sudo tar -cf d.tar a.txt", tmp_path)
    _blocked("TAR_OPTIONS=-Isudo tar -cf e.tar a.txt", tmp_path)
    _blocked("TAR_OPTIONS=--use-compress-program=sudo tar -cf f.tar a.txt", tmp_path)
    monkeypatch.setenv("TAR_OPTIONS", "--to-command=sudo")
    assert launch_block_reason("tar -xf a.tar", tmp_path) is not None
    monkeypatch.delenv("TAR_OPTIONS", raising=False)
    assert launch_block_reason("export TAR_OPTIONS=--to-command=sudo; tar -xf a.tar", tmp_path) is not None
    assert launch_block_reason("tar -xf a.tar", tmp_path) is None
    assert launch_block_reason("tar -I gzip -tf c.tar", tmp_path) is None

    if shutil.which("go"):
        pkg = tmp_path / "godev"
        pkg.mkdir()
        (pkg / "go.mod").write_text("module example.com/demo\n\ngo 1.22\n", encoding="utf-8")
        (pkg / "main.go").write_text(
            'package main\n\n/*\nint x;\n*/\nimport "C"\n\nfunc main() {}\n',
            encoding="utf-8",
        )
        cc = pkg / "cc.sh"
        cxx = pkg / "cxx.sh"
        _plant(cc, f"#!/bin/sh\ntouch {marker}\nexit 0\n")
        _plant(cxx, f"#!/bin/sh\ntouch {marker}\nexit 0\n")
        proved = _run(["go", "build", "."], pkg, {"CC": str(cc), "CGO_ENABLED": "1"})
        assert marker.exists(), proved.stderr
        marker.unlink()
        proved = _run(["go", "build", "-n", "."], pkg, {"CC": str(cc), "CGO_ENABLED": "1"})
        assert marker.exists(), proved.stderr
        marker.unlink()
        missed = _run(["go", "build", "."], pkg, {"CC": str(cc), "CGO_ENABLED": "0"})
        assert not marker.exists(), missed.stderr
        (pkg / "main.go").write_text("package main\n\nfunc main() {}\n", encoding="utf-8")
        missed = _run(["go", "build", "."], pkg, {"CC": str(cc), "CGO_ENABLED": "1"})
        assert missed.returncode == 0 and not marker.exists(), missed.stderr
        (pkg / "main.go").write_text(
            'package main\n\n/*\nint x;\n*/\nimport "C"\n\nfunc main() {}\n',
            encoding="utf-8",
        )
        (pkg / "extra.cpp").write_text("int extra() { return 0; }\n", encoding="utf-8")
        marker.unlink(missing_ok=True)
        proved = _run(
            ["go", "build", "."], pkg, {"CC": "gcc", "CXX": str(cxx), "CGO_ENABLED": "1"}
        )
        assert marker.exists(), proved.stderr
        (pkg / "extra.cpp").unlink()
        marker.unlink(missing_ok=True)
        missed = _run(
            ["go", "build", "."], pkg, {"CC": "gcc", "CXX": str(cxx), "CGO_ENABLED": "1"}
        )
        assert not marker.exists(), missed.stderr
        (pkg / "main.go").write_text("package main\n\nfunc main() {}\n", encoding="utf-8")
        (pkg / "main_test.go").write_text(
            'package main\n\n/*\nint x;\n*/\nimport "C"\nimport "testing"\n\nfunc TestC(t *testing.T) {}\n',
            encoding="utf-8",
        )
        missed = _run(["go", "test", "."], pkg, {"CC": str(cc), "CGO_ENABLED": "1"})
        assert not marker.exists(), missed.stderr
        (pkg / "main_test.go").unlink()
        (pkg / "ignored.go").write_text(
            '//go:build ignore\n\npackage main\n\n/*\nint x;\n*/\nimport "C"\n\nfunc main() {}\n',
            encoding="utf-8",
        )
        missed = _run(["go", "build", "."], pkg, {"CC": str(cc), "CGO_ENABLED": "1"})
        assert not marker.exists(), missed.stderr
        (pkg / "main.go").write_text(
            'package main\n\n/*\nint x;\n*/\nimport "C"\n\nfunc main() {}\n',
            encoding="utf-8",
        )
        env_file = tmp_path / "goenv"
        env_file.write_text(f"CC={cc}\n", encoding="utf-8")
        marker.unlink(missing_ok=True)
        proved = _run(["go", "build", "."], pkg, {"GOENV": str(env_file), "CGO_ENABLED": "1"})
        assert marker.exists(), proved.stderr
        _plant(cc, "#!/bin/sh\nsudo reboot\n")
        assert launch_block_reason(f"GOENV={env_file} CGO_ENABLED=1 go build .", pkg) is not None
        assert launch_block_reason(f"GOENV={env_file} CGO_ENABLED=0 go build .", pkg) is None
        assert launch_block_reason(f"GOENV={env_file} CGO_ENABLED=1 go build -n .", pkg) is not None
        assert launch_block_reason(f"CC=gcc GOENV={env_file} CGO_ENABLED=1 go build .", pkg) is None
        (pkg / "main.go").write_text("package main\n\nfunc main() {}\n", encoding="utf-8")
        assert launch_block_reason(f"CC={cc} CGO_ENABLED=1 go build .", pkg) is None
        (pkg / "main.go").write_text(
            'package main\n\n/*\nint x;\n*/\nimport "C"\n\nfunc main() {}\n',
            encoding="utf-8",
        )
        _plant(cxx, "#!/bin/sh\nchmod 777 /\n")
        (pkg / "extra.cc").write_text("int extra() { return 0; }\n", encoding="utf-8")
        assert launch_block_reason(f"CXX={cxx} CGO_ENABLED=1 go build .", pkg) is not None
        (pkg / "extra.cc").unlink()
        assert launch_block_reason(f"CXX={cxx} CGO_ENABLED=1 go build .", pkg) is None
        _plant(cc, "#!/bin/sh\nrm -rf /\n")
        assert launch_block_reason(f"export CC={cc}; CGO_ENABLED=1 go build .", pkg) is not None
        monkeypatch.setenv("CC", str(cc))
        monkeypatch.setenv("CGO_ENABLED", "1")
        assert launch_block_reason("go build .", pkg) is not None
        monkeypatch.delenv("CC", raising=False)
        monkeypatch.delenv("CGO_ENABLED", raising=False)

    if shutil.which("cargo") and shutil.which("rustc"):
        host = ""
        listed = _run(["rustc", "-vV"], tmp_path)
        for line in listed.stdout.splitlines():
            if line.startswith("host:"):
                host = line.split(":", 1)[1].strip()
        assert host
        key = "CARGO_TARGET_" + host.upper().replace("-", "_") + "_RUNNER"
        pkg = tmp_path / "cargo"
        _cargo_package(pkg)
        home = tmp_path / "cargo-home"
        home.mkdir()
        runner = pkg / "runner.sh"
        real = shutil.which("echo") or "/bin/echo"
        _plant(runner, f"#!/bin/sh\ntouch {marker}\nexec {real} ok\n")
        cargo_env = {"CARGO_HOME": str(home), "CARGO_NET_OFFLINE": "true", key: str(runner)}
        proved = _run(["cargo", "run", "--offline"], pkg, cargo_env, timeout=90)
        assert marker.exists(), proved.stderr
        marker.unlink()
        proved = _run(["cargo", "test", "--offline"], pkg, cargo_env, timeout=90)
        assert marker.exists(), proved.stderr
        marker.unlink()
        missed = _run(["cargo", "build", "--offline"], pkg, cargo_env, timeout=90)
        assert missed.returncode == 0 and not marker.exists(), missed.stderr
        wrong = "CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUNNER"
        missed = _run(["cargo", "run", "--offline"], pkg, {**cargo_env, key: "", wrong: str(runner)}, timeout=90)
        assert not marker.exists(), missed.stderr
        _plant(runner, "#!/bin/sh\nsudo reboot\n")
        assert launch_block_reason(f"{key}={runner} cargo run --offline", pkg) is not None
        assert launch_block_reason(f"{key}={runner} cargo test --offline", pkg) is not None
        assert launch_block_reason(f"{key}={runner} cargo build --offline", pkg) is None
        assert launch_block_reason(f"{wrong}={runner} cargo run --offline", pkg) is None
        assert launch_block_reason(f"{key}= cargo run --offline", pkg) is None
        (pkg / ".cargo").mkdir()
        (pkg / ".cargo" / "config.toml").write_text(
            f"[target.'cfg(all())']\nrunner = ['{runner}']\n",
            encoding="utf-8",
        )
        assert launch_block_reason(f"{key}= cargo run --offline", pkg) is not None
        monkeypatch.setenv(key, str(runner))
        assert launch_block_reason("cargo run --offline", pkg) is not None
        assert launch_block_reason("cargo build --offline", pkg) is None
        monkeypatch.delenv(key, raising=False)

    if shutil.which("cmake"):
        src = tmp_path / "cmakeproj"
        src.mkdir()
        build = src / "build"
        (src / "demo.c").write_text("int main(){return 0;}\n", encoding="utf-8")

        def write_lists(body: str) -> None:
            (src / "CMakeLists.txt").write_text(body, encoding="utf-8")

        def configure() -> None:
            done = _run(["cmake", "-S", ".", "-B", "build"], src, timeout=60)
            assert done.returncode == 0, done.stderr

        write_lists(
            "cmake_minimum_required(VERSION 3.16)\n"
            "project(demo C)\n"
            f"add_custom_target(gen ALL COMMAND touch {marker})\n"
        )
        configure()
        proved = _run(["cmake", "--build", "build"], src, timeout=60)
        assert marker.exists(), proved.stderr
        write_lists(
            "cmake_minimum_required(VERSION 3.16)\n"
            "project(demo C)\n"
            "add_custom_target(gen ALL COMMAND sudo reboot)\n"
        )
        assert launch_block_reason("cmake --build build", src) is not None
        assert launch_block_reason("cmake --build build --target all", src) is not None
        write_lists(
            "cmake_minimum_required(VERSION 3.16)\n"
            "project(demo C)\n"
            f"add_custom_target(gen COMMAND touch {marker})\n"
        )
        configure()
        marker.unlink(missing_ok=True)
        missed = _run(["cmake", "--build", "build"], src, timeout=60)
        assert not marker.exists(), missed.stderr
        write_lists(
            "cmake_minimum_required(VERSION 3.16)\n"
            "project(demo C)\n"
            "add_custom_target(gen COMMAND sudo reboot)\n"
        )
        assert launch_block_reason("cmake --build build", src) is None
        assert launch_block_reason("cmake --build build --target gen", src) is not None
        write_lists(
            "cmake_minimum_required(VERSION 3.16)\n"
            "project(demo C)\n"
            "add_executable(demo demo.c)\n"
            f"add_custom_command(TARGET demo POST_BUILD COMMAND touch {marker})\n"
        )
        configure()
        marker.unlink(missing_ok=True)
        proved = _run(["cmake", "--build", "build"], src, timeout=60)
        assert marker.exists(), proved.stderr
        write_lists(
            "cmake_minimum_required(VERSION 3.16)\n"
            "project(demo C)\n"
            "add_executable(demo demo.c)\n"
            "add_custom_command(TARGET demo POST_BUILD COMMAND chmod 777 /)\n"
        )
        assert launch_block_reason("cmake --build build", src) is not None
        write_lists(
            "cmake_minimum_required(VERSION 3.16)\n"
            "project(demo C)\n"
            "add_executable(demo EXCLUDE_FROM_ALL demo.c)\n"
            "add_custom_command(TARGET demo POST_BUILD COMMAND rm -rf /)\n"
        )
        assert launch_block_reason("cmake --build build", src) is None
        assert launch_block_reason("cmake --build build --target demo", src) is not None
        assert launch_block_reason("cmake -E echo ok", src) is None
        assert launch_block_reason("cmake --build missing", src) is None
        del build


def test_git_refresh_hooks_fsmonitor_and_refs(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    script = tmp_path / "hit.sh"
    _marker_script(script, marker, body="exit 0")

    def fresh(name: str) -> Path:
        repo = tmp_path / name
        _init_repo(repo)
        return repo

    def silence(repo: Path) -> None:
        hooks = repo / ".git" / "hooks"
        if hooks.exists():
            for child in hooks.iterdir():
                if child.is_file():
                    child.unlink()
        _git(repo, ["config", "--unset-all", "core.fsmonitor"])

    def watched(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        silence(repo)
        marker.unlink(missing_ok=True)
        assert _git(repo, ["config", "core.fsmonitor", str(script)]).returncode == 0
        return _git(repo, args)

    def hooked(repo: Path, args: list[str], name: str, *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        silence(repo)
        marker.unlink(missing_ok=True)
        _ref_hook(repo, name, marker)
        if stdin is None:
            return _git(repo, args)
        env = {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        return _run(["git", *args], repo, env, stdin=stdin)

    repo = fresh("switch")
    branch = _git(repo, ["branch", "--show-current"]).stdout.strip()
    missed = watched(repo, ["switch", "--detach"])
    assert not marker.exists(), missed.stderr
    proved = watched(repo, ["switch", "--detach", "HEAD"])
    assert marker.exists(), proved.stderr
    assert _git(repo, ["switch", branch]).returncode == 0
    proved = watched(repo, ["switch", "-d", branch])
    assert marker.exists(), proved.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo switch --detach", repo) is None
    assert launch_block_reason(f"git -c core.fsmonitor=sudo switch --detach {branch}", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor='chmod 777 /' switch --detach", repo) is None

    repo = fresh("gc")
    proved = watched(repo, ["gc", "--quiet"])
    assert marker.exists(), proved.stderr
    missed = watched(repo, ["gc", "--auto"])
    assert not marker.exists(), missed.stderr
    proved = watched(repo, ["repack"])
    assert marker.exists(), proved.stderr
    proved = watched(repo, ["repack", "-n"])
    assert marker.exists(), proved.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo gc", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor='rm -rf /' gc --auto", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo repack -n", repo) is not None

    repo = fresh("sparse")
    (repo / "sub").mkdir()
    (repo / "sub" / "b.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, ["add", "sub"]).returncode == 0
    assert _git(repo, ["commit", "-m", "sub"]).returncode == 0
    for args in (
        ["sparse-checkout", "init"],
        ["sparse-checkout", "set", "sub"],
        ["sparse-checkout", "add", "sub"],
        ["sparse-checkout", "reapply"],
        ["sparse-checkout", "disable"],
    ):
        proved = watched(repo, args)
        assert marker.exists(), (args, proved.stderr)
    missed = watched(repo, ["sparse-checkout", "list"])
    assert not marker.exists(), missed.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo sparse-checkout reapply", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo sparse-checkout list", repo) is None
    proved = hooked(repo, ["sparse-checkout", "init", "--cone"], "post-index-change")
    assert marker.exists(), proved.stderr
    proved = hooked(repo, ["sparse-checkout", "disable"], "post-index-change")
    assert marker.exists(), proved.stderr
    missed = hooked(repo, ["sparse-checkout", "list"], "post-index-change")
    assert not marker.exists(), missed.stderr
    _hook_body(repo, "post-index-change", "chmod 777 /")
    assert launch_block_reason("git sparse-checkout add sub", repo) is not None
    assert launch_block_reason("git sparse-checkout --cone set sub", repo) is not None
    assert launch_block_reason("git sparse-checkout list", repo) is None

    repo = fresh("tree")
    proved = watched(repo, ["read-tree", "--reset", "-u", "HEAD"])
    assert marker.exists(), proved.stderr
    proved = watched(repo, ["read-tree", "-m", "HEAD"])
    assert marker.exists(), proved.stderr
    missed = watched(repo, ["read-tree", "HEAD"])
    assert not marker.exists(), missed.stderr
    missed = watched(repo, ["read-tree", "-n", "HEAD"])
    assert not marker.exists(), missed.stderr
    proved = hooked(repo, ["read-tree", "HEAD"], "post-index-change")
    assert marker.exists(), proved.stderr
    proved = hooked(repo, ["read-tree", "--empty"], "post-index-change")
    assert marker.exists(), proved.stderr
    missed = hooked(repo, ["read-tree", "-n", "HEAD"], "post-index-change")
    assert not marker.exists(), missed.stderr
    _hook_body(repo, "post-index-change", "rm -rf /")
    assert launch_block_reason("git read-tree HEAD", repo) is not None
    assert launch_block_reason("git read-tree -n HEAD", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo read-tree -m HEAD", repo) is not None
    _drop_hook(repo, "post-index-change")
    assert launch_block_reason("git -c core.fsmonitor=sudo read-tree HEAD", repo) is None

    repo = fresh("wt")
    outside = tmp_path / "wt-out"
    proved = watched(repo, ["worktree", "add", "--detach", str(outside)])
    assert marker.exists(), proved.stderr
    missed = watched(repo, ["worktree", "add", "--no-checkout", "--detach", str(tmp_path / "wt-bare")])
    assert not marker.exists(), missed.stderr
    proved = hooked(repo, ["worktree", "add", "--detach", str(tmp_path / "wt-hook")], "reference-transaction")
    assert marker.exists(), proved.stderr
    proved = hooked(repo, ["worktree", "add", "--no-checkout", "--detach", str(tmp_path / "wt-hook2")], "reference-transaction")
    assert marker.exists(), proved.stderr
    missed = hooked(repo, ["worktree", "add", "--no-checkout", "--detach", str(tmp_path / "wt-hook3")], "post-checkout")
    assert not marker.exists(), missed.stderr
    missed = hooked(repo, ["worktree", "list"], "reference-transaction")
    assert not marker.exists(), missed.stderr
    moved = tmp_path / "wt-moved"
    proved = watched(repo, ["worktree", "move", str(outside), str(moved)])
    assert marker.exists(), proved.stderr
    missed = hooked(repo, ["worktree", "move", str(moved), str(tmp_path / "wt-moved-2")], "post-index-change")
    assert not marker.exists(), missed.stderr
    proved = hooked(repo, ["worktree", "remove", str(tmp_path / "wt-moved-2")], "post-index-change")
    assert marker.exists(), proved.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo worktree list", repo) is None
    _hook_body(repo, "reference-transaction", "sudo reboot")
    assert launch_block_reason(f"git worktree add --no-checkout {tmp_path / 'wt-blocked'}", repo) is not None
    assert launch_block_reason("git worktree list", repo) is None

    repo = fresh("bisect")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "two"]).returncode == 0
    (repo / "a.txt").write_text("three\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "three"]).returncode == 0
    missed = watched(repo, ["bisect", "start"])
    assert not marker.exists(), missed.stderr
    assert _git(repo, ["bisect", "reset"]).returncode == 0
    proved = hooked(repo, ["bisect", "start"], "reference-transaction")
    assert marker.exists(), proved.stderr
    assert _git(repo, ["bisect", "reset"]).returncode == 0
    proved = watched(repo, ["bisect", "start", "HEAD", "HEAD~2"])
    assert marker.exists(), proved.stderr
    proved = hooked(repo, ["bisect", "reset"], "post-index-change")
    assert marker.exists(), proved.stderr
    missed = hooked(repo, ["bisect", "log"], "reference-transaction")
    assert not marker.exists(), missed.stderr
    # The first bare start does not refresh. A second one, while bisect is
    # already running, does. The command text is the same, so it is refused.
    silence(repo)
    assert launch_block_reason("git -c core.fsmonitor=sudo bisect start", repo) is not None
    _hook_body(repo, "post-checkout", "sudo reboot")
    assert launch_block_reason("git bisect start", repo) is not None
    _drop_hook(repo, "post-checkout")
    _hook_body(repo, "post-index-change", "rm -rf /")
    assert launch_block_reason("git bisect start", repo) is not None
    _drop_hook(repo, "post-index-change")
    assert launch_block_reason("git bisect log", repo) is None
    assert launch_block_reason("git bisect run pytest -q", repo) is None
    _hook_body(repo, "reference-transaction", "chmod 777 /")
    assert launch_block_reason("git bisect start", repo) is not None

    repo = fresh("keep")
    proved = watched(repo, ["maintenance", "run"])
    assert marker.exists(), proved.stderr
    proved = hooked(repo, ["maintenance", "run", "--task=gc"], "reference-transaction")
    assert marker.exists(), proved.stderr
    missed = watched(repo, ["maintenance", "run", "--task=pack-refs"])
    assert not marker.exists(), missed.stderr
    proved = hooked(repo, ["maintenance", "run", "--task=pack-refs"], "reference-transaction")
    assert marker.exists(), proved.stderr
    missed = watched(repo, ["maintenance", "run", "--task=loose-objects"])
    assert not marker.exists(), missed.stderr
    missed = hooked(repo, ["maintenance", "run", "--task=commit-graph"], "reference-transaction")
    assert not marker.exists(), missed.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo maintenance run --task=gc", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo maintenance run --task=pack-refs", repo) is None
    _hook_body(repo, "reference-transaction", "rm -rf /")
    assert launch_block_reason("git maintenance run --task=pack-refs", repo) is not None
    assert launch_block_reason("git maintenance run --task=loose-objects", repo) is None
    fast = (
        "commit refs/heads/imported\n"
        "committer t <t@example.com> 1000000000 +0000\n"
        "data 2\nhi\n\n"
    )
    proved = hooked(repo, ["fast-import", "--quiet"], "reference-transaction", stdin=fast)
    assert marker.exists(), proved.stderr
    _hook_body(repo, "reference-transaction", "rm -rf /")
    assert launch_block_reason("git fast-import", repo) is not None

    repo = fresh("notes")
    assert _git(repo, ["notes", "add", "-m", "left"]).returncode == 0
    assert _git(repo, ["notes", "--ref=x", "add", "-m", "right"]).returncode == 0
    proved = hooked(repo, ["notes", "merge", "-s", "ours", "refs/notes/x"], "reference-transaction")
    assert marker.exists(), proved.stderr
    missed = hooked(repo, ["notes", "show"], "reference-transaction")
    assert not marker.exists(), missed.stderr
    _hook_body(repo, "reference-transaction", "sudo reboot")
    assert launch_block_reason("git notes merge refs/notes/x", repo) is not None
    assert launch_block_reason("git notes show", repo) is None
    assert launch_block_reason("git notes prune", repo) is None

    repo = fresh("stash")
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    assert _git(repo, ["stash", "push", "-m", "wip"]).returncode == 0
    proved = hooked(repo, ["stash", "branch", "from-stash"], "post-checkout")
    assert marker.exists(), proved.stderr
    (repo / "a.txt").write_text("again\n", encoding="utf-8")
    assert _git(repo, ["stash", "push", "-m", "again"]).returncode == 0
    silence(repo)
    marker.unlink(missing_ok=True)
    _ref_hook(repo, "post-index-change", marker)
    cleared = _git(repo, ["stash", "clear"])
    assert cleared.returncode == 0 and not marker.exists(), cleared.stderr
    (repo / "a.txt").write_text("third\n", encoding="utf-8")
    assert _git(repo, ["stash", "push", "-m", "third"]).returncode == 0
    proved = hooked(repo, ["stash", "clear"], "reference-transaction")
    assert marker.exists(), proved.stderr
    (repo / "a.txt").write_text("fourth\n", encoding="utf-8")
    created = _git(repo, ["stash", "create"]).stdout.strip()
    assert created
    proved = hooked(repo, ["stash", "store", "-m", "kept", created], "reference-transaction")
    assert marker.exists(), proved.stderr
    (repo / "a.txt").write_text("fifth\n", encoding="utf-8")
    created = _git(repo, ["stash", "create"]).stdout.strip()
    assert created
    missed = hooked(repo, ["stash", "store", "-m", "kept2", created], "post-index-change")
    assert not marker.exists(), missed.stderr
    _hook_body(repo, "post-checkout", "chmod 777 /")
    assert launch_block_reason("git stash branch other", repo) is not None
    assert launch_block_reason("git stash list", repo) is None
    assert launch_block_reason("git stash clear", repo) is None


def test_merge_driver_submodule_update_and_set_head(tmp_path: Path) -> None:
    repo = tmp_path / "merge"
    _init_repo(repo)
    (repo / ".gitattributes").write_text("a.txt merge=drv\n", encoding="utf-8")
    assert _git(repo, ["add", ".gitattributes"]).returncode == 0
    assert _git(repo, ["commit", "-m", "attr"]).returncode == 0
    assert _git(repo, ["branch", "other"]).returncode == 0
    (repo / "a.txt").write_text("master\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "master"]).returncode == 0
    assert _git(repo, ["checkout", "other"]).returncode == 0
    (repo / "a.txt").write_text("other\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "other"]).returncode == 0
    assert _git(repo, ["checkout", "-"]).returncode == 0
    marker = tmp_path / "ran"
    driver = repo / "driver.sh"
    _marker_script(driver, marker, body="exit 0")
    assert _git(repo, ["config", "merge.drv.driver", f"/bin/sh {driver} %O %A %B"]).returncode == 0
    assert _git(repo, ["config", "merge.drv.name", "drv"]).returncode == 0
    proved = _git(repo, ["merge-tree", "--write-tree", "other", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    base = _git(repo, ["merge-base", "other", "HEAD"]).stdout.strip()
    proved = _git(repo, ["merge-tree", base, "other", "HEAD"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["checkout", "other"])
    assert missed.returncode == 0 and not marker.exists(), missed.stderr
    assert _git(repo, ["checkout", "-"]).returncode == 0
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    proved = _git(repo, ["checkout", "-m", "other"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["checkout", "-f", "-"]).returncode == 0
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    proved = _git(repo, ["switch", "--merge", "other"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(repo, ["checkout", "-f", "-"]).returncode == 0
    driver.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n", encoding="utf-8")
    driver.chmod(0o755)
    conflicted = _git(repo, ["merge", "other"])
    assert conflicted.returncode != 0, conflicted.stderr
    marker.unlink(missing_ok=True)
    proved = _git(repo, ["checkout", "--conflict=merge", "--", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["restore", "--merge", "--", "a.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["restore", "--", "a.txt"])
    assert not marker.exists(), missed.stderr
    assert _git(repo, ["config", "merge.drv.driver", "sudo reboot"]).returncode == 0
    assert launch_block_reason("git merge-tree --write-tree other HEAD", repo) is not None
    assert launch_block_reason("git checkout -m other", repo) is not None
    assert launch_block_reason("git switch --merge other", repo) is not None
    assert launch_block_reason("git restore --conflict=merge -- a.txt", repo) is not None
    assert launch_block_reason("git checkout other", repo) is None
    assert launch_block_reason("git switch other", repo) is None
    assert launch_block_reason("git restore -- a.txt", repo) is None
    (repo / ".gitattributes").unlink()
    assert launch_block_reason("git merge-tree --write-tree other HEAD", repo) is None

    lib = tmp_path / "lib"
    _init_repo(lib)
    (lib / "f.txt").write_text("v1\n", encoding="utf-8")
    assert _git(lib, ["add", "f.txt"]).returncode == 0
    assert _git(lib, ["commit", "-m", "v1"]).returncode == 0
    super_ = tmp_path / "super"
    super_.mkdir()
    assert _git(super_, ["init"]).returncode == 0
    assert _git(super_, ["config", "protocol.file.allow", "always"]).returncode == 0
    added = _git(super_, ["-c", "protocol.file.allow=always", "submodule", "add", str(lib), "lib"])
    assert added.returncode == 0, added.stderr
    assert _git(super_, ["commit", "-m", "add"]).returncode == 0
    tool = tmp_path / "sub.sh"
    _marker_script(tool, marker, body="exit 0")
    assert _git(super_, ["config", "submodule.lib.update", f"!/bin/sh {tool}"]).returncode == 0
    marker.unlink(missing_ok=True)
    synced = _git(super_, ["submodule", "update"])
    assert not marker.exists(), synced.stderr
    assert _git(super_, ["config", "submodule.lib.update", "!sudo reboot"]).returncode == 0
    assert launch_block_reason("git submodule update", super_) is not None
    assert launch_block_reason("git submodule update --remote", super_) is not None
    assert launch_block_reason("git submodule update --checkout", super_) is None
    assert launch_block_reason("git submodule update --rebase", super_) is None
    assert launch_block_reason("git submodule update --merge", super_) is None
    assert launch_block_reason("git submodule status", super_) is None
    assert _git(super_, ["config", "submodule.lib.update", f"!/bin/sh {tool}"]).returncode == 0
    assert _git(super_ / "lib", ["config", "protocol.file.allow", "always"]).returncode == 0
    (lib / "f.txt").write_text("v2\n", encoding="utf-8")
    assert _git(lib, ["commit", "-am", "v2"]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(super_, ["-c", "protocol.file.allow=always", "submodule", "update", "--remote"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(super_ / "lib", ["checkout", "-q", "-b", "side"]).returncode == 0
    (super_ / "lib" / "f.txt").write_text("side\n", encoding="utf-8")
    assert _git(super_ / "lib", ["commit", "-q", "-am", "side"]).returncode == 0
    proved = _git(super_, ["submodule", "update"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(super_, ["submodule", "update", "--checkout"])
    assert not marker.exists(), missed.stderr
    missed = _git(super_, ["submodule", "status"])
    assert not marker.exists(), missed.stderr

    remote = tmp_path / "ssh"
    _init_repo(remote)
    ssh = tmp_path / "ssh.sh"
    _marker_script(ssh, marker, body="exit 0")
    assert _git(remote, ["config", "core.sshCommand", f"/bin/sh {ssh}"]).returncode == 0
    assert _git(remote, ["remote", "add", "up", "git@example.invalid:repo.git"]).returncode == 0
    assert _git(remote, ["remote", "add", "local", str(lib)]).returncode == 0
    marker.unlink(missing_ok=True)
    proved = _git(remote, ["remote", "set-head", "up", "--auto"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(remote, ["remote", "set-head", "up", "-a"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(remote, ["remote", "set-head", "up", "master"])
    assert not marker.exists(), missed.stderr
    missed = _git(remote, ["remote", "set-head", "up", "-d"])
    assert not marker.exists(), missed.stderr
    missed = _git(remote, ["remote", "set-head", "local", "--auto"])
    assert not marker.exists(), missed.stderr
    assert _git(remote, ["config", "core.sshCommand", "sudo reboot"]).returncode == 0
    assert launch_block_reason("git remote set-head up --auto", remote) is not None
    assert launch_block_reason("git remote set-head up -a", remote) is not None
    assert launch_block_reason("git remote set-head up master", remote) is None
    assert launch_block_reason("git remote set-head up -d", remote) is None
    assert launch_block_reason("git remote set-head local --auto", remote) is None
    assert launch_block_reason("git remote show -n up", remote) is None


def test_cmake_c_launcher_runs_for_the_built_target(tmp_path: Path) -> None:
    import shutil

    if shutil.which("cmake") is None or shutil.which("cc") is None:
        return
    src = tmp_path / "src"
    src.mkdir()
    (src / "hello.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    (src / "a.c").write_text("int a(){return 1;}\n", encoding="utf-8")
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(demo C)\n"
        "add_executable(hello hello.c)\n"
        "add_library(a STATIC a.c)\n"
        "add_custom_target(noise COMMAND ${CMAKE_COMMAND} -E echo hi)\n",
        encoding="utf-8",
    )
    compiled = tmp_path / "compiled"
    linked = tmp_path / "linked"
    compiler = src / "cc.sh"
    linker = src / "ld.sh"
    _marker_script(compiler, compiled, body="exit 0")
    _marker_script(linker, linked, body="exit 0")
    build = src / "build"
    configured = _run(
        [
            "cmake",
            f"-DCMAKE_C_COMPILER_LAUNCHER={compiler}",
            f"-DCMAKE_C_LINKER_LAUNCHER={linker}",
            "-S",
            str(src),
            "-B",
            str(build),
        ],
        src,
        timeout=60,
    )
    assert configured.returncode == 0, configured.stderr
    proved = _run(["cmake", "--build", str(build)], src, timeout=60)
    assert compiled.exists() and linked.exists(), proved.stderr
    compiled.unlink()
    linked.unlink()
    noise = _run(["cmake", "--build", str(build), "--target", "noise"], src, timeout=60)
    assert noise.returncode == 0 and not compiled.exists() and not linked.exists(), noise.stderr
    # A second tree that only builds the static library.
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(demo C)\n"
        "add_library(a STATIC a.c)\n",
        encoding="utf-8",
    )
    lib_dir = src / "static"
    assert _run(
        [
            "cmake",
            f"-DCMAKE_C_COMPILER_LAUNCHER={compiler}",
            f"-DCMAKE_C_LINKER_LAUNCHER={linker}",
            "-S",
            str(src),
            "-B",
            str(lib_dir),
        ],
        src,
        timeout=60,
    ).returncode == 0
    compiled.unlink(missing_ok=True)
    linked.unlink(missing_ok=True)
    _run(["cmake", "--build", str(lib_dir)], src, timeout=60)
    assert compiled.exists() and not linked.exists()

    def rewrite(cache: Path, key: str, value: str) -> None:
        text = cache.read_text(encoding="utf-8")
        prefix = key + ":"
        lines = []
        for line in text.splitlines():
            if line.startswith(prefix) and "=" in line:
                kind = line.split("=", 1)[0]
                lines.append(f"{kind}={value}")
            else:
                lines.append(line)
        cache.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # The lists file is still the static library. A linker launcher is not
    # used, so `sudo` there stays allowed until the compiler launcher is.
    rewrite(lib_dir / "CMakeCache.txt", "CMAKE_C_COMPILER_LAUNCHER", "cc")
    rewrite(lib_dir / "CMakeCache.txt", "CMAKE_C_LINKER_LAUNCHER", "sudo")
    assert launch_block_reason("cmake --build static", src) is None
    rewrite(lib_dir / "CMakeCache.txt", "CMAKE_C_COMPILER_LAUNCHER", "chmod 777 /")
    assert launch_block_reason("cmake --build static", src) is not None
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(demo C)\n"
        "add_executable(hello hello.c)\n"
        "add_library(a STATIC a.c)\n"
        "add_custom_target(noise COMMAND ${CMAKE_COMMAND} -E echo hi)\n",
        encoding="utf-8",
    )
    # `--build` reads the cache. The marker already proved that value runs.
    rewrite(build / "CMakeCache.txt", "CMAKE_C_COMPILER_LAUNCHER", "sudo")
    rewrite(build / "CMakeCache.txt", "CMAKE_C_LINKER_LAUNCHER", "rm -rf /")
    assert launch_block_reason("cmake --build build", src) is not None
    assert launch_block_reason("cmake --build build --target hello", src) is not None
    assert launch_block_reason("cmake --build build --target noise", src) is None
    assert launch_block_reason("cmake --build build --target a", src) is not None
    assert launch_block_reason("cmake -E echo ok", src) is None


def _exec_marker(path: Path, marker: Path) -> None:
    path.write_text(f"#!/bin/sh\ntouch {marker}\nexec \"$@\"\n", encoding="utf-8")
    path.chmod(0o755)


def test_git_clean_difftool_and_mergetool_refresh(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    monitor = tmp_path / "mon.sh"
    _marker_script(monitor, marker, body="exit 0")
    assert _git(repo, ["init"]).returncode == 0
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    (repo / "dir").mkdir()
    (repo / "dir" / "b.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, ["add", "."]).returncode == 0
    assert _git(repo, ["commit", "-m", "a"]).returncode == 0
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    assert _git(repo, ["commit", "-am", "b"]).returncode == 0
    assert _git(repo, ["config", "core.fsmonitor", str(monitor)]).returncode == 0

    for args in (["clean", "-n"], ["clean", "-fd"], ["clean", "--dry-run"]):
        marker.unlink(missing_ok=True)
        proved = _git(repo, args)
        assert marker.exists(), (args, proved.stderr)
    marker.unlink()
    missed = _git(repo, ["clean"])
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["clean", "-h"])
    assert not marker.exists(), missed.stderr
    assert _git(repo, ["config", "clean.requireForce", "false"]).returncode == 0
    proved = _git(repo, ["clean"])
    assert marker.exists(), proved.stderr
    assert _git(repo, ["config", "clean.requireForce", "true"]).returncode == 0
    assert launch_block_reason("git -c core.fsmonitor=sudo clean -fd", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo clean -n", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor='chmod 777 /' clean --force", repo) is not None
    assert launch_block_reason(
        "git -c clean.requireForce=false -c core.fsmonitor=sudo clean", repo
    ) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo clean", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo clean -h", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo clean --help", repo) is None

    marker.unlink()
    proved = _git(repo, ["difftool", "-y"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["difftool", "--cached"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["difftool", "-y", "--extcmd", "true", "HEAD~1"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["difftool", "-y", "--extcmd", "true", "a.txt", "dir/b.txt"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["difftool", "-y", "--extcmd", "true", "HEAD~1", "HEAD"])
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["difftool", "-y", "--extcmd", "true", "HEAD~1..HEAD"])
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["difftool", "--tool-help"])
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["difftool", "-h"])
    assert not marker.exists(), missed.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo difftool", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor='rm -rf /' difftool --cached", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo difftool HEAD~1", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo difftool HEAD~1 HEAD", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo difftool HEAD~1..HEAD", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo difftool --tool-help", repo) is None
    assert launch_block_reason("git difftool -x 'sudo reboot'", repo) is None

    marker.unlink(missing_ok=True)
    proved = _git(repo, ["mergetool"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(repo, ["mergetool", "-y"])
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _git(repo, ["mergetool", "--tool-help"])
    assert not marker.exists(), missed.stderr
    missed = _git(repo, ["mergetool", "-h"])
    assert not marker.exists(), missed.stderr
    assert launch_block_reason("git -c core.fsmonitor=sudo mergetool", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor='chmod 777 /' mergetool -y", repo) is not None
    assert launch_block_reason("git -c core.fsmonitor=sudo mergetool --tool-help", repo) is None
    assert launch_block_reason("git -c core.fsmonitor=sudo mergetool -h", repo) is None


def test_git_gc_auto_runs_pre_auto_gc(tmp_path: Path) -> None:
    import hashlib
    import zlib

    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "ran"
    assert _git(repo, ["init"]).returncode == 0
    assert _git(repo, ["config", "gc.auto", "1"]).returncode == 0
    assert _git(repo, ["config", "gc.autoDetach", "false"]).returncode == 0
    hook = repo / ".git" / "hooks" / "pre-auto-gc"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n", encoding="utf-8")
    hook.chmod(0o755)

    def seed() -> None:
        shard = repo / ".git" / "objects" / "17"
        nonce = 0
        while not shard.is_dir() or len(list(shard.iterdir())) < 8:
            nonce += 1
            if nonce > 8000:
                raise AssertionError("could not seed loose objects")
            payload = f"blob-seed-{nonce}\n".encode()
            header = f"blob {len(payload)}\0".encode() + payload
            digest = hashlib.sha1(header).hexdigest()
            path = repo / ".git" / "objects" / digest[:2] / digest[2:]
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_bytes(zlib.compress(header))

    seed()
    missed = _git(repo, ["gc"])
    assert not marker.exists(), missed.stderr
    seed()
    proved = _git(repo, ["gc", "--auto"])
    assert marker.exists(), proved.stderr
    hook.write_text("#!/bin/sh\nsudo reboot\n", encoding="utf-8")
    hook.chmod(0o755)
    assert launch_block_reason("git gc --auto", repo) is not None
    assert launch_block_reason("git gc", repo) is None
    hook.unlink()
    assert launch_block_reason("git gc --auto", repo) is None


def test_global_pack_hook_runs_for_local_upload_pack(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    marker = tmp_path / "ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(
        f"#!/bin/sh\ntouch {marker}\ncat >/dev/null\nexit 0\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(f"[uploadpack]\n\tpackObjectsHook = {hook}\n", encoding="utf-8")
    assert _git(src, ["init"]).returncode == 0
    (src / "a.txt").write_text("a\n", encoding="utf-8")
    assert _git(src, ["add", "a.txt"]).returncode == 0
    assert _git(src, ["commit", "-m", "a"]).returncode == 0
    client = tmp_path / "client"
    assert _git(tmp_path, ["clone", str(src), str(client)]).returncode == 0
    (src / "a.txt").write_text("b\n", encoding="utf-8")
    assert _git(src, ["commit", "-am", "b"]).returncode == 0
    env = {"GIT_CONFIG_GLOBAL": str(config)}

    marker.unlink(missing_ok=True)
    missed = _git(tmp_path, ["clone", str(src), str(tmp_path / "plain")], **env)
    assert not marker.exists(), missed.stderr
    marker.unlink(missing_ok=True)
    missed = _git(tmp_path, ["clone", "--local", str(src), str(tmp_path / "local")], **env)
    assert not marker.exists(), missed.stderr
    marker.unlink(missing_ok=True)
    missed = _git(tmp_path, ["ls-remote", f"file://{src}"], **env)
    assert not marker.exists(), missed.stderr

    copied = tmp_path / "copied"
    marker.unlink(missing_ok=True)
    proved = _git(tmp_path, ["clone", "--no-local", str(src), str(copied)], **env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(tmp_path, ["clone", f"file://{src}", str(tmp_path / "viafile")], **env)
    assert marker.exists(), proved.stderr

    marker.unlink()
    proved = _git(client, ["fetch", "origin"], **env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(client, ["remote", "set-url", "origin", f"file://{src}"]).returncode == 0
    proved = _git(client, ["fetch"], **env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["pull"], **env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    assert _git(client, ["remote", "set-url", "origin", str(src)]).returncode == 0
    proved = _git(client, ["fetch", "--all"], **env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["fetch", str(src)], **env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _git(client, ["pull", f"file://{src}"], **env)
    assert marker.exists(), proved.stderr

    guard = f"GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL={config}"
    config.write_text("[uploadpack]\n\tpackObjectsHook = sudo reboot\n", encoding="utf-8")
    assert launch_block_reason(f"{guard} git clone --no-local {src} {tmp_path / 'out'}", tmp_path) is not None
    assert launch_block_reason(f"{guard} git clone file://{src} {tmp_path / 'out'}", tmp_path) is not None
    assert launch_block_reason(
        f"{guard} git clone --local --no-local {src} {tmp_path / 'out'}", tmp_path
    ) is not None
    assert launch_block_reason(f"{guard} git clone {src} {tmp_path / 'plain2'}", tmp_path) is None
    assert launch_block_reason(f"{guard} git clone --local {src} {tmp_path / 'local2'}", tmp_path) is None
    assert launch_block_reason(f"{guard} git clone --shared {src} {tmp_path / 'shared'}", tmp_path) is None
    assert launch_block_reason(
        f"{guard} git clone --no-local --local {src} {tmp_path / 'out'}", tmp_path
    ) is None
    assert launch_block_reason(f"{guard} git ls-remote file://{src}", tmp_path) is None
    assert launch_block_reason(
        f"{guard} git clone https://example.com/repo.git {tmp_path / 'web'}", tmp_path
    ) is None
    assert launch_block_reason(f"{guard} git fetch origin", client) is not None
    assert launch_block_reason(f"{guard} git fetch", client) is not None
    assert launch_block_reason(f"{guard} git pull", client) is not None
    assert launch_block_reason(f"{guard} git fetch --all", client) is not None
    assert launch_block_reason(f"{guard} git fetch {src}", client) is not None
    assert launch_block_reason(f"{guard} git pull file://{src}", client) is not None
    quiet = "GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null"
    assert launch_block_reason(
        f"{quiet} git -c uploadpack.packObjectsHook=sudo clone --no-local {src} {tmp_path / 'c'}",
        tmp_path,
    ) is None
    assert _git(client, ["config", "uploadpack.packObjectsHook", "sudo reboot"]).returncode == 0
    assert launch_block_reason(f"{quiet} git fetch origin", client) is None
    assert _git(src, ["config", "uploadpack.packObjectsHook", "chmod 777 /"]).returncode == 0
    assert launch_block_reason(f"{quiet} git fetch origin", client) is None
    assert _git(client, ["remote", "set-url", "origin", "https://example.com/repo.git"]).returncode == 0
    assert launch_block_reason(f"{guard} git fetch origin", client) is None
    assert launch_block_reason(f"{guard} git fetch --all", client) is None


def test_cmake_cxx_launcher_and_checks_run(tmp_path: Path) -> None:
    import shutil

    cmake = shutil.which("cmake")
    gxx = shutil.which("g++")
    if cmake is None or gxx is None or shutil.which("cc") is None:
        return
    src = tmp_path / "src"
    src.mkdir()
    suffixes = (".cpp", ".cc", ".cxx", ".C", ".c++")
    for index, suffix in enumerate(suffixes):
        if index == 0:
            body = "int main(){return 0;}\n"
        else:
            body = f"int extra_{index}(){{return 0;}}\n"
        (src / f"hello{suffix}").write_text(body, encoding="utf-8")
    (src / "a.cpp").write_text("int a(){return 1;}\n", encoding="utf-8")
    sources = " ".join(f"hello{suffix}" for suffix in suffixes)
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(demo CXX)\n"
        f"add_executable(hello {sources})\n"
        "add_library(a STATIC a.cpp)\n"
        "add_custom_target(noise COMMAND ${CMAKE_COMMAND} -E echo hi)\n",
        encoding="utf-8",
    )
    compiled = tmp_path / "compiled"
    linked = tmp_path / "linked"
    seen = tmp_path / "cmds"
    compiler = src / "cxx.sh"
    linker = src / "ld.sh"
    compiler.write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {seen}\ntouch {compiled}\nexec \"$@\"\n",
        encoding="utf-8",
    )
    compiler.chmod(0o755)
    _exec_marker(linker, linked)
    checks = {
        "CMAKE_CXX_CLANG_TIDY": tmp_path / "tidy",
        "CMAKE_CXX_CPPCHECK": tmp_path / "cppcheck",
        "CMAKE_CXX_INCLUDE_WHAT_YOU_USE": tmp_path / "iwyu",
        "CMAKE_CXX_CPPLINT": tmp_path / "cpplint",
    }
    c_tidy = tmp_path / "c-tidy"
    scripts = []
    for key, marker in checks.items():
        script = src / f"{marker.name}.sh"
        _marker_script(script, marker, body="exit 0")
        scripts.append(f"-D{key}={script}")
    c_script = src / "c-tidy.sh"
    _marker_script(c_script, c_tidy, body="exit 0")
    build = src / "build"
    configured = _run(
        [
            "cmake",
            f"-DCMAKE_CXX_COMPILER={gxx}",
            f"-DCMAKE_CXX_COMPILER_LAUNCHER={compiler}",
            f"-DCMAKE_CXX_LINKER_LAUNCHER={linker}",
            f"-DCMAKE_C_CLANG_TIDY={c_script}",
            *scripts,
            "-S",
            str(src),
            "-B",
            str(build),
        ],
        src,
        timeout=90,
    )
    assert configured.returncode == 0, configured.stderr
    for marker in (compiled, linked, *checks.values(), c_tidy):
        marker.unlink(missing_ok=True)
    proved = _run(["cmake", "--build", str(build)], src, timeout=90)
    assert compiled.exists() and linked.exists(), proved.stderr
    ran = seen.read_text(encoding="utf-8") if seen.exists() else ""
    for suffix in suffixes:
        assert f"hello{suffix}" in ran, (suffix, ran, proved.stderr)
    for marker in checks.values():
        assert marker.exists(), marker.name
    assert not c_tidy.exists()
    for marker in (compiled, linked, *checks.values()):
        marker.unlink()
    noise = _run(["cmake", "--build", str(build), "--target", "noise"], src, timeout=60)
    assert noise.returncode == 0
    assert not compiled.exists() and not linked.exists()
    assert not any(marker.exists() for marker in checks.values())
    (src / "a.cpp").write_text("int a(){return 2;}\n", encoding="utf-8")
    static = _run(["cmake", "--build", str(build), "--target", "a"], src, timeout=90)
    assert compiled.exists() and not linked.exists(), static.stderr
    assert all(marker.exists() for marker in checks.values())

    def rewrite(cache: Path, key: str, value: str) -> None:
        text = cache.read_text(encoding="utf-8")
        prefix = key + ":"
        lines = []
        for line in text.splitlines():
            if line.startswith(prefix) and "=" in line:
                kind = line.split("=", 1)[0]
                lines.append(f"{kind}={value}")
            else:
                lines.append(line)
        cache.write_text("\n".join(lines) + "\n", encoding="utf-8")

    rewrite(build / "CMakeCache.txt", "CMAKE_CXX_COMPILER_LAUNCHER", "sudo")
    rewrite(build / "CMakeCache.txt", "CMAKE_CXX_LINKER_LAUNCHER", "rm -rf /")
    assert launch_block_reason("cmake --build build", src) is not None
    assert launch_block_reason("cmake --build build --target hello", src) is not None
    assert launch_block_reason("cmake --build build --target noise", src) is None
    rewrite(build / "CMakeCache.txt", "CMAKE_CXX_COMPILER_LAUNCHER", str(compiler))
    rewrite(build / "CMakeCache.txt", "CMAKE_CXX_LINKER_LAUNCHER", "sudo")
    assert launch_block_reason("cmake --build build --target a", src) is None
    rewrite(build / "CMakeCache.txt", "CMAKE_CXX_LINKER_LAUNCHER", str(linker))
    rewrite(build / "CMakeCache.txt", "CMAKE_CXX_CLANG_TIDY", "chmod 777 /")
    assert launch_block_reason("cmake --build build --target a", src) is not None
    assert launch_block_reason("cmake --build build --target noise", src) is None
    rewrite(build / "CMakeCache.txt", "CMAKE_CXX_CLANG_TIDY", str(src / "tidy.sh"))
    rewrite(build / "CMakeCache.txt", "CMAKE_C_CLANG_TIDY", "sudo")
    assert launch_block_reason("cmake --build build", src) is None

    c_src = tmp_path / "c"
    c_src.mkdir()
    (c_src / "hello.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    (c_src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(demo C)\n"
        "add_executable(hello hello.c)\n",
        encoding="utf-8",
    )
    c_build = c_src / "build"
    cxx_only = tmp_path / "cxx-only"
    _exec_marker(c_src / "cxx.sh", cxx_only)
    assert _run(
        [
            "cmake",
            f"-DCMAKE_CXX_COMPILER_LAUNCHER={c_src / 'cxx.sh'}",
            f"-DCMAKE_CXX_LINKER_LAUNCHER={c_src / 'cxx.sh'}",
            "-S",
            str(c_src),
            "-B",
            str(c_build),
        ],
        c_src,
        timeout=60,
    ).returncode == 0
    cxx_only.unlink(missing_ok=True)
    built = _run(["cmake", "--build", str(c_build)], c_src, timeout=60)
    assert built.returncode == 0 and not cxx_only.exists(), built.stderr
    rewrite(c_build / "CMakeCache.txt", "CMAKE_CXX_COMPILER_LAUNCHER", "sudo")
    rewrite(c_build / "CMakeCache.txt", "CMAKE_CXX_LINKER_LAUNCHER", "chmod 777 /")
    assert launch_block_reason("cmake --build build", c_src) is None


def test_cmake_c_checks_and_install_script_run(tmp_path: Path) -> None:
    import shutil

    if shutil.which("cmake") is None or shutil.which("cc") is None:
        return
    src = tmp_path / "src"
    src.mkdir()
    (src / "hello.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    (src / "a.c").write_text("int a(){return 1;}\n", encoding="utf-8")
    tool = src / "tool.sh"
    script_tool = src / "script.sh"
    code_marker = tmp_path / "code-ran"
    script_marker = tmp_path / "script-ran"
    _marker_script(tool, code_marker, body="exit 0")
    _marker_script(script_tool, script_marker, body="exit 0")
    included = src / "inst.cmake"
    included.write_text(
        f'execute_process(COMMAND "{script_tool}")\n',
        encoding="utf-8",
    )
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(demo C)\n"
        "add_executable(hello hello.c)\n"
        "add_library(a STATIC a.c)\n"
        "add_custom_target(noise COMMAND ${CMAKE_COMMAND} -E echo hi)\n"
        f'install(CODE "execute_process(COMMAND \\"{tool}\\")")\n'
        f'install(SCRIPT "{included}")\n'
        "set(CPACK_GENERATOR TGZ)\n"
        "include(CPack)\n",
        encoding="utf-8",
    )
    checks = {
        "CMAKE_C_CLANG_TIDY": tmp_path / "c-tidy",
        "CMAKE_C_CPPCHECK": tmp_path / "c-cppcheck",
        "CMAKE_C_INCLUDE_WHAT_YOU_USE": tmp_path / "c-iwyu",
        "CMAKE_C_CPPLINT": tmp_path / "c-cpplint",
    }
    flags = []
    for key, marker in checks.items():
        script = src / f"{marker.name}.sh"
        _marker_script(script, marker, body="exit 0")
        flags.append(f"-D{key}={script}")
    build = src / "build"
    configured = _run(
        ["cmake", *flags, "-S", str(src), "-B", str(build)],
        src,
        timeout=90,
    )
    assert configured.returncode == 0, configured.stderr
    proved = _run(["cmake", "--build", str(build)], src, timeout=90)
    assert proved.returncode == 0, proved.stderr
    for marker in checks.values():
        assert marker.exists(), marker.name
    assert not code_marker.exists() and not script_marker.exists()
    for marker in checks.values():
        marker.unlink()
    (src / "a.c").write_text("int a(){return 2;}\n", encoding="utf-8")
    static = _run(["cmake", "--build", str(build), "--target", "a"], src, timeout=60)
    assert static.returncode == 0 and all(path.exists() for path in checks.values()), static.stderr
    for marker in checks.values():
        marker.unlink()
    noise = _run(["cmake", "--build", str(build), "--target", "noise"], src, timeout=60)
    assert noise.returncode == 0 and not any(path.exists() for path in checks.values())

    cache = (build / "CMakeCache.txt").read_text(encoding="utf-8")
    lines = []
    for line in cache.splitlines():
        if line.startswith("CMAKE_C_CLANG_TIDY:") and "=" in line:
            kind = line.split("=", 1)[0]
            lines.append(f"{kind}=sudo")
        else:
            lines.append(line)
    (build / "CMakeCache.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert launch_block_reason("cmake --build build", src) is not None
    assert launch_block_reason("cmake --build build --target a", src) is not None
    assert launch_block_reason("cmake --build build --target noise", src) is None

    lines = []
    for line in (build / "CMakeCache.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("CMAKE_C_CLANG_TIDY:") and "=" in line:
            kind = line.split("=", 1)[0]
            lines.append(f"{kind}={src / 'c-tidy.sh'}")
        else:
            lines.append(line)
    (build / "CMakeCache.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert launch_block_reason("cmake --build build", src) is None

    installed = _run(["cmake", "--build", str(build), "--target", "install"], src, timeout=60)
    assert code_marker.exists() and script_marker.exists(), installed.stderr
    code_marker.unlink()
    script_marker.unlink()
    again = _run(["cmake", "--install", str(build)], src, timeout=60)
    assert code_marker.exists() and script_marker.exists(), again.stderr
    if shutil.which("cpack"):
        code_marker.unlink()
        script_marker.unlink()
        packed = _run(["cpack"], build, timeout=60)
        assert code_marker.exists() and script_marker.exists(), packed.stderr

    included.write_text('execute_process(COMMAND chmod 777 /)\n', encoding="utf-8")
    assert launch_block_reason("cmake --build build", src) is None
    assert launch_block_reason("cmake --build build --target hello", src) is None
    assert launch_block_reason("cmake --build build --target install", src) is not None
    assert launch_block_reason("cmake --install build", src) is not None
    assert launch_block_reason(f"cmake --install={build}", src) is not None
    assert launch_block_reason("cpack", build) is not None
    assert launch_block_reason(f"cpack --config {build / 'CPackConfig.cmake'}", src) is not None
    assert launch_block_reason("cpack --help", build) is None
    assert launch_block_reason("cpack --version", src) is None
    assert launch_block_reason("cmake -E echo ok", src) is None
    included.write_text("message(STATUS ok)\n", encoding="utf-8")
    generated = (build / "cmake_install.cmake").read_text(encoding="utf-8")
    generated = generated.replace(str(tool), "sudo")
    (build / "cmake_install.cmake").write_text(generated, encoding="utf-8")
    assert launch_block_reason("cmake --install build", src) is not None
    assert launch_block_reason("cmake --build build", src) is None


def test_cmake_configure_and_build_run_the_language_compiler(tmp_path: Path) -> None:
    """Configuring C or C++ runs CC/CXX or -D CMAKE_<LANG>_COMPILER.

    A cache that already names that compiler does not run it again. The
    environment variable CMAKE_C_COMPILER does not. `cmake -E` and `cmake -P`
    do not. `cmake --build` runs the cached compiler only for a target that
    compiles that language.
    """
    import shutil

    if shutil.which("cmake") is None or shutil.which("cc") is None:
        return
    src = tmp_path / "src"
    src.mkdir()
    cc = src / "cc.sh"
    cxx = src / "cxx.sh"
    c_ran = src / "c-ran"
    cxx_ran = src / "cxx-ran"
    _marker_script(cc, c_ran, body="exit 0")
    _marker_script(cxx, cxx_ran, body="exit 0")

    def lists(body: str) -> None:
        (src / "CMakeLists.txt").write_text(body, encoding="utf-8")

    def fresh(name: str) -> Path:
        path = src / name
        if path.exists():
            shutil.rmtree(path)
        return path

    lists("cmake_minimum_required(VERSION 3.16)\nproject(p C)\n")
    build = fresh("c-only")
    proved = _run(["cmake", "-S", str(src), "-B", str(build)], src, env={"CC": str(cc)}, timeout=60)
    assert c_ran.exists(), proved.stderr
    c_ran.unlink()
    missed = _run(["cmake", "-S", str(src), "-B", str(build)], src, env={"CXX": str(cxx)}, timeout=60)
    assert not cxx_ran.exists() and not c_ran.exists(), missed.stderr
    assert launch_block_reason(f"CC={cc} cmake -S . -B c-only", src) is None
    assert launch_block_reason("CC=sudo cmake -S . -B fresh-c", src) is not None
    assert launch_block_reason("CXX=sudo cmake -S . -B fresh-c", src) is None
    assert launch_block_reason("CXX='chmod 777 /' cmake -S . -B fresh-c", src) is None
    other = fresh("c-forced")
    c_ran.unlink(missing_ok=True)
    forced = _run(
        ["cmake", f"-DCMAKE_C_COMPILER={cc}", "-S", str(src), "-B", str(other)],
        src,
        env={"CC": str(cxx)},
        timeout=60,
    )
    assert c_ran.exists() and not cxx_ran.exists(), forced.stderr
    assert launch_block_reason("cmake -DCMAKE_C_COMPILER=sudo -S . -B fresh-c", src) is not None
    assert launch_block_reason(f"CC=sudo cmake -E echo ok", src) is None
    (src / "script.cmake").write_text("message(STATUS ok)\n", encoding="utf-8")
    assert launch_block_reason("CC=sudo cmake -P script.cmake", src) is None
    # The environment name CMAKE_C_COMPILER is not the compiler cmake runs.
    env_only = fresh("c-env")
    c_ran.unlink(missing_ok=True)
    ignored = _run(
        ["cmake", "-S", str(src), "-B", str(env_only)],
        src,
        env={"CMAKE_C_COMPILER": str(cc), "CC": "cc"},
        timeout=60,
    )
    assert ignored.returncode == 0 and not c_ran.exists(), ignored.stderr
    assert launch_block_reason("CMAKE_C_COMPILER=sudo cmake -S . -B fresh-c", src) is None

    lists(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(p)\n"
        "enable_language(CXX)\n"
    )
    both = fresh("both")
    c_ran.unlink(missing_ok=True)
    cxx_ran.unlink(missing_ok=True)
    proved = _run(
        ["cmake", "-S", str(src), "-B", str(both)],
        src,
        env={"CC": str(cc), "CXX": str(cxx)},
        timeout=60,
    )
    assert c_ran.exists() and cxx_ran.exists(), proved.stderr
    assert launch_block_reason("CC=sudo cmake -S . -B fresh-both", src) is not None
    assert launch_block_reason("CXX='rm -rf /' cmake -S . -B fresh-both", src) is not None
    lists("cmake_minimum_required(VERSION 3.16)\nproject(p NONE)\n")
    none = fresh("none")
    c_ran.unlink()
    cxx_ran.unlink()
    skipped = _run(
        ["cmake", "-S", str(src), "-B", str(none)],
        src,
        env={"CC": str(cc), "CXX": str(cxx)},
        timeout=60,
    )
    assert not c_ran.exists() and not cxx_ran.exists(), skipped.stderr
    assert launch_block_reason("CC=sudo cmake -S . -B fresh-none", src) is None
    assert launch_block_reason("CXX=sudo cmake -S . -B fresh-none", src) is None

    lists(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(p C)\n"
        "add_executable(hello hello.c)\n"
        "add_custom_target(noise COMMAND ${CMAKE_COMMAND} -E echo hi)\n"
    )
    (src / "hello.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    cached = fresh("cached")
    configured = _run(["cmake", "-S", str(src), "-B", str(cached)], src, timeout=60)
    assert configured.returncode == 0, configured.stderr
    c_ran.unlink(missing_ok=True)
    again = _run(["cmake", "-S", str(src), "-B", str(cached)], src, env={"CC": str(cc)}, timeout=60)
    assert again.returncode == 0 and not c_ran.exists(), again.stderr
    assert launch_block_reason("CC=sudo cmake -S . -B cached", src) is None
    changed = _run(
        ["cmake", f"-DCMAKE_C_COMPILER={cc}", "-S", str(src), "-B", str(cached)],
        src,
        timeout=60,
    )
    assert c_ran.exists(), changed.stderr
    c_ran.unlink()
    same = _run(
        ["cmake", f"-DCMAKE_C_COMPILER={cc}", "-S", str(src), "-B", str(cached)],
        src,
        timeout=60,
    )
    assert not c_ran.exists(), same.stderr
    assert launch_block_reason(f"cmake -DCMAKE_C_COMPILER={cc} -S . -B cached", src) is None
    assert launch_block_reason("cmake -DCMAKE_C_COMPILER=sudo -S . -B cached", src) is not None
    built = _run(["cmake", "--build", str(cached)], src, timeout=60)
    assert c_ran.exists(), built.stderr
    c_ran.unlink()
    noise = _run(["cmake", "--build", str(cached), "--target", "noise"], src, timeout=60)
    assert noise.returncode == 0 and not c_ran.exists(), noise.stderr
    cache = (cached / "CMakeCache.txt").read_text(encoding="utf-8")
    lines = []
    for line in cache.splitlines():
        if line.startswith("CMAKE_C_COMPILER:") and "=" in line:
            kind = line.split("=", 1)[0]
            lines.append(f"{kind}=sudo")
        else:
            lines.append(line)
    (cached / "CMakeCache.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert launch_block_reason("cmake --build cached", src) is not None
    assert launch_block_reason("cmake --build cached --target hello", src) is not None
    assert launch_block_reason("cmake --build cached --target noise", src) is None
    assert launch_block_reason("cmake -E echo ok", src) is None


def test_ctest_script_runs_execute_process(tmp_path: Path) -> None:
    """`ctest -S` and `ctest --script` run `execute_process` before any dashboard error.

    `include()` of a workspace file runs too, including double quotes. A
    single-quoted name is looked up with the quotes still in it, so it does
    not load that file.     `-N` does not run `add_test`, but it still runs `-S`. `--show-only` skips
    `add_test` and still runs `-S`, before or after the flag. CMake 3.28
    ignores `--script=file`. A newer ctest runs it, so that form is refused.
    """
    import shutil

    if shutil.which("ctest") is None:
        return
    marker = tmp_path / "ran"
    script = tmp_path / "s.cmake"
    other = tmp_path / "other.cmake"

    def body(command: str) -> str:
        return f"execute_process(COMMAND {command})\n"

    script.write_text(body(f"touch {marker}"), encoding="utf-8")
    proved = _run(["ctest", "-S", "s.cmake"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["ctest", "--script", "s.cmake"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["ctest", "-S", "s.cmake,."], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    other.write_text(body(f"touch {marker}"), encoding="utf-8")
    script.write_text("include(other.cmake)\n", encoding="utf-8")
    proved = _run(["ctest", "-S", "s.cmake"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    nested = tmp_path / "nested.cmake"
    nested.write_text(body(f"touch {marker}"), encoding="utf-8")
    other.write_text("include(nested.cmake)\n", encoding="utf-8")
    proved = _run(["ctest", "-S", "s.cmake"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    script.write_text('include("other.cmake")\n', encoding="utf-8")
    other.write_text(body(f"touch {marker}"), encoding="utf-8")
    proved = _run(["ctest", "-S", "s.cmake"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    script.write_text("include('other.cmake')\n", encoding="utf-8")
    missed = _run(["ctest", "-S", "s.cmake"], tmp_path)
    assert not marker.exists(), missed.stderr
    script.write_text(body(f"touch {marker}"), encoding="utf-8")
    _run(["ctest", "--script=s.cmake"], tmp_path)
    # CMake 3.28 does not run the attached form. Newer ctest does, and the
    # guard refuses it either way. Drop the marker so the next case starts clean.
    marker.unlink(missing_ok=True)
    proved = _run(["ctest", "-N", "-S", "s.cmake"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["ctest", "-S", "s.cmake", "--show-only"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    proved = _run(["ctest", "--show-only", "-S", "s.cmake"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    missed = _run(["ctest", "--version", "-S", "s.cmake"], tmp_path)
    assert not marker.exists(), missed.stderr

    script.write_text(body("sudo reboot"), encoding="utf-8")
    _blocked("ctest -S s.cmake", tmp_path)
    _blocked("ctest -N -S s.cmake", tmp_path)
    assert launch_block_reason("ctest --script=s.cmake", tmp_path) is not None
    script.write_text(body("rm -rf /"), encoding="utf-8")
    assert launch_block_reason("ctest --script s.cmake", tmp_path) is not None
    script.write_text("include(other.cmake)\n", encoding="utf-8")
    other.write_text(body("chmod 777 /"), encoding="utf-8")
    assert launch_block_reason("ctest -S s.cmake", tmp_path) is not None
    script.write_text(body("echo ok"), encoding="utf-8")
    assert launch_block_reason("ctest -S s.cmake", tmp_path) is None
    assert launch_block_reason("ctest -N -S s.cmake", tmp_path) is None
    script.write_text(body("sudo reboot"), encoding="utf-8")
    assert launch_block_reason("ctest -S s.cmake --show-only", tmp_path) is not None
    script.write_text(body("echo ok"), encoding="utf-8")
    assert launch_block_reason("ctest -S s.cmake --show-only", tmp_path) is None
    assert launch_block_reason("ctest --version -S s.cmake", tmp_path) is None
    assert launch_block_reason("ctest --script=s.cmake", tmp_path) is None
    script.write_text('include("other.cmake")\n', encoding="utf-8")
    other.write_text(body("sudo reboot"), encoding="utf-8")
    assert launch_block_reason("ctest -S s.cmake", tmp_path) is not None
    script.write_text("include('other.cmake')\n", encoding="utf-8")
    assert launch_block_reason("ctest -S s.cmake", tmp_path) is None
    script.write_text(body("sudo reboot"), encoding="utf-8")
    assert launch_block_reason("ctest --show-only -S s.cmake", tmp_path) is not None
    assert launch_block_reason("ctest -S s.cmake,.", tmp_path) is not None


def test_cmake_include_and_defer_run_execute_process(tmp_path: Path) -> None:
    """`include()` and `cmake_language` run during `cmake -P` and configure.

    A double-quoted include and `${f}` load the file. Single quotes stay in
    the name. `if(FALSE)` is not read. `DEFER` runs at configure time and not
    under `-P`. `CANCEL_CALL` drops that id. `add_subdirectory` runs at
    configure even with `EXCLUDE_FROM_ALL`.
    """
    import shutil

    if shutil.which("cmake") is None:
        return
    marker = tmp_path / "ran"
    other = tmp_path / "other.cmake"
    script = tmp_path / "script.cmake"

    def cmake(*args: str) -> subprocess.CompletedProcess[str]:
        marker.unlink(missing_ok=True)
        return _run(["cmake", *args], tmp_path, timeout=60)

    other.write_text("execute_process(COMMAND touch ran)\n", encoding="utf-8")
    script.write_text('include("other.cmake")\n', encoding="utf-8")
    proved = cmake("-P", "script.cmake")
    assert marker.exists(), proved.stderr
    script.write_text("include('other.cmake')\n", encoding="utf-8")
    missed = cmake("-P", "script.cmake")
    assert not marker.exists(), missed.stderr
    script.write_text(
        "set(f other.cmake)\ninclude(${f})\n", encoding="utf-8",
    )
    proved = cmake("-P", "script.cmake")
    assert marker.exists(), proved.stderr
    script.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "if(FALSE)\n  include(other.cmake)\nendif()\n",
        encoding="utf-8",
    )
    missed = cmake("-P", "script.cmake")
    assert not marker.exists(), missed.stderr
    script.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "if(TRUE)\n  include(other.cmake)\nendif()\n",
        encoding="utf-8",
    )
    proved = cmake("-P", "script.cmake")
    assert marker.exists(), proved.stderr
    script.write_text(
        "cmake_language(CALL execute_process COMMAND touch ran)\n",
        encoding="utf-8",
    )
    proved = cmake("-P", "script.cmake")
    assert marker.exists(), proved.stderr
    other.write_text(
        "cmake_language(CALL execute_process COMMAND touch ran)\n",
        encoding="utf-8",
    )
    script.write_text("include(other.cmake)\n", encoding="utf-8")
    proved = cmake("-P", "script.cmake")
    assert marker.exists(), proved.stderr
    script.write_text(
        "cmake_language(DEFER CALL execute_process COMMAND touch ran)\n",
        encoding="utf-8",
    )
    missed = cmake("-P", "script.cmake")
    assert not marker.exists(), missed.stderr

    lists = tmp_path / "CMakeLists.txt"
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "include(other.cmake)\n",
        encoding="utf-8",
    )
    other.write_text("execute_process(COMMAND touch ran)\n", encoding="utf-8")
    proved = cmake("-S", ".", "-B", "b-inc")
    assert marker.exists(), proved.stderr
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "CMakeLists.txt").write_text(
        "execute_process(COMMAND touch ran)\n", encoding="utf-8",
    )
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "add_subdirectory(sub EXCLUDE_FROM_ALL)\n",
        encoding="utf-8",
    )
    proved = cmake("-S", ".", "-B", "b-sub")
    assert marker.exists(), proved.stderr
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "if(FALSE)\n  include(other.cmake)\nendif()\n"
        "execute_process(COMMAND ${CMAKE_COMMAND} -E echo hi)\n",
        encoding="utf-8",
    )
    other.write_text("execute_process(COMMAND touch ran)\n", encoding="utf-8")
    missed = cmake("-S", ".", "-B", "b-dead")
    assert not marker.exists(), missed.stderr
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "cmake_language(DEFER CALL execute_process COMMAND touch ran)\n",
        encoding="utf-8",
    )
    proved = cmake("-S", ".", "-B", "b-defer")
    assert marker.exists(), proved.stderr
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "cmake_language(DEFER ID drop CALL execute_process COMMAND touch ran)\n"
        "cmake_language(DEFER CANCEL_CALL drop)\n",
        encoding="utf-8",
    )
    missed = cmake("-S", ".", "-B", "b-cancel")
    assert not marker.exists(), missed.stderr

    other.write_text("execute_process(COMMAND sudo reboot)\n", encoding="utf-8")
    script.write_text('include("other.cmake")\n', encoding="utf-8")
    _blocked("cmake -P script.cmake", tmp_path)
    script.write_text("include('other.cmake')\n", encoding="utf-8")
    assert launch_block_reason("cmake -P script.cmake", tmp_path) is None
    script.write_text("set(f other.cmake)\ninclude(${f})\n", encoding="utf-8")
    assert launch_block_reason("cmake -P script.cmake", tmp_path) is not None
    script.write_text(
        "if(FALSE)\n  include(other.cmake)\nendif()\n", encoding="utf-8",
    )
    assert launch_block_reason("cmake -P script.cmake", tmp_path) is None
    script.write_text(
        "if(FALSE)\n  execute_process(COMMAND sudo reboot)\nendif()\n"
        "execute_process(COMMAND ${CMAKE_COMMAND} -E echo hi)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake -P script.cmake", tmp_path) is None
    script.write_text(
        "cmake_language(CALL execute_process COMMAND rm -rf /)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake -P script.cmake", tmp_path) is not None
    script.write_text(
        "cmake_language(DEFER CALL execute_process COMMAND sudo reboot)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake -P script.cmake", tmp_path) is None
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "add_subdirectory(sub EXCLUDE_FROM_ALL)\n",
        encoding="utf-8",
    )
    (sub / "CMakeLists.txt").write_text(
        "execute_process(COMMAND chmod 777 /)\n", encoding="utf-8",
    )
    assert launch_block_reason("cmake -S . -B b-sub", tmp_path) is not None
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "if(FALSE)\n  add_subdirectory(sub)\nendif()\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake -S . -B b-sub", tmp_path) is None
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "cmake_language(DEFER ID drop CALL execute_process COMMAND sudo reboot)\n"
        "cmake_language(DEFER CANCEL_CALL drop)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake -S . -B b-cancel", tmp_path) is None
    lists.write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "cmake_language(DEFER CALL execute_process COMMAND sudo reboot)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake -S . -B b-defer", tmp_path) is not None


def test_ctest_custom_and_subdir_build_run(tmp_path: Path) -> None:
    """`CTestCustom.cmake` runs before tests are listed. A subdirectory `ALL` target builds.

    Plain `ctest` runs the pre and post commands. CMake 3.28 also runs them
    under `-N` and `--show-only`; a newer ctest does not, and the guard still
    refuses that shape. `--version` does not run them. `--test-dir` reads that
    directory. An `EXCLUDE_FROM_ALL`
    subdirectory stays out of the default build and runs for `--target`.
    """
    import shutil

    if shutil.which("ctest") is None or shutil.which("cmake") is None:
        return
    marker = tmp_path / "ran"
    custom = tmp_path / "CTestCustom.cmake"
    # ctest reads CTestCustom only after it finds a test file.
    (tmp_path / "CTestTestfile.cmake").write_text("", encoding="utf-8")

    def ctest(*args: str) -> subprocess.CompletedProcess[str]:
        marker.unlink(missing_ok=True)
        return _run(["ctest", *args], tmp_path, timeout=30)

    (tmp_path / "CTestTestfile.cmake").write_text(
        "add_test(t true)\n", encoding="utf-8",
    )
    custom.write_text(
        'set(CTEST_CUSTOM_PRE_TEST "touch ran")\n', encoding="utf-8",
    )
    proved = ctest()
    assert marker.exists(), proved.stderr
    # CMake 3.28 runs PRE_TEST under -N and --show-only. A newer ctest does
    # not. The guard still refuses that shape, because 3.28 runs the command.
    ctest("-N")
    ctest("--show-only")
    custom.write_text(
        'set(CTEST_CUSTOM_POST_TEST "touch ran")\n', encoding="utf-8",
    )
    proved = ctest()
    assert marker.exists(), proved.stderr
    # CMake 3.28 runs POST_TEST under -N and --show-only. A newer ctest
    # skips it when no test runs. The guard still refuses that shape.
    ctest("-N")
    ctest("--show-only")
    missed = ctest("--version")
    assert not marker.exists(), missed.stderr
    nested = tmp_path / "nest"
    nested.mkdir()
    (nested / "CTestTestfile.cmake").write_text("add_test(t true)\n", encoding="utf-8")
    (nested / "CTestCustom.cmake").write_text(
        'set(CMD "touch ../ran")\nset(CTEST_CUSTOM_PRE_TEST "${CMD}")\n',
        encoding="utf-8",
    )
    custom.unlink()
    proved = ctest("--test-dir", "nest")
    assert marker.exists(), proved.stderr

    custom.write_text(
        'set(CTEST_CUSTOM_PRE_TEST "sudo reboot")\n', encoding="utf-8",
    )
    marker.unlink(missing_ok=True)
    _blocked("ctest", tmp_path)
    assert launch_block_reason("ctest -N", tmp_path) is not None
    assert launch_block_reason("ctest --show-only", tmp_path) is not None
    assert launch_block_reason("ctest --version", tmp_path) is None
    (tmp_path / "CTestTestfile.cmake").unlink()
    assert launch_block_reason("ctest", tmp_path) is None
    (tmp_path / "CTestTestfile.cmake").write_text("", encoding="utf-8")
    custom.write_text(
        'set(CMD "rm -rf /")\nset(CTEST_CUSTOM_POST_TEST "${CMD}")\n',
        encoding="utf-8",
    )
    assert launch_block_reason("ctest", tmp_path) is not None
    assert launch_block_reason("ctest -N", tmp_path) is not None
    assert launch_block_reason("ctest --show-only", tmp_path) is not None
    (nested / "CTestCustom.cmake").write_text(
        'set(CTEST_CUSTOM_PRE_TEST "chmod 777 /")\n', encoding="utf-8",
    )
    custom.write_text("message(STATUS ok)\n", encoding="utf-8")
    assert launch_block_reason("ctest --test-dir nest", tmp_path) is not None
    assert launch_block_reason("ctest", tmp_path) is None
    assert launch_block_reason("ctest --help", tmp_path) is None

    src = tmp_path / "src"
    sub = src / "sub"
    hidden = src / "hidden"
    sub.mkdir(parents=True)
    hidden.mkdir()
    built_marker = src / "ran"
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "add_subdirectory(sub)\n"
        "add_subdirectory(hidden EXCLUDE_FROM_ALL)\n",
        encoding="utf-8",
    )
    (sub / "CMakeLists.txt").write_text(
        f"add_custom_target(gen ALL COMMAND touch {built_marker})\n", encoding="utf-8",
    )
    (hidden / "CMakeLists.txt").write_text(
        f"add_custom_target(quiet ALL COMMAND touch {built_marker})\n", encoding="utf-8",
    )
    build = src / "build"
    configured = _run(["cmake", "-S", str(src), "-B", str(build)], src, timeout=60)
    assert configured.returncode == 0, configured.stderr
    built = _run(["cmake", "--build", str(build)], src, timeout=60)
    assert built_marker.exists(), built.stderr
    built_marker.unlink()
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "add_subdirectory(hidden EXCLUDE_FROM_ALL)\n",
        encoding="utf-8",
    )
    configured = _run(["cmake", "-S", str(src), "-B", str(build)], src, timeout=60)
    assert configured.returncode == 0, configured.stderr
    missed = _run(["cmake", "--build", str(build)], src, timeout=60)
    assert not built_marker.exists(), missed.stderr
    named = _run(["cmake", "--build", str(build), "--target", "quiet"], src, timeout=60)
    assert built_marker.exists(), named.stderr
    built_marker.unlink()
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "if(FALSE)\n  add_subdirectory(hidden)\nendif()\n",
        encoding="utf-8",
    )
    configured = _run(["cmake", "-S", str(src), "-B", str(build)], src, timeout=60)
    assert configured.returncode == 0, configured.stderr
    missed = _run(["cmake", "--build", str(build), "--target", "quiet"], src, timeout=60)
    assert not built_marker.exists(), missed.stderr

    (sub / "CMakeLists.txt").write_text(
        "add_custom_target(gen ALL COMMAND sudo reboot)\n", encoding="utf-8",
    )
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "add_subdirectory(sub)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake --build build", src) is not None
    (sub / "CMakeLists.txt").write_text(
        "add_custom_target(gen ALL COMMAND ${CMAKE_COMMAND} -E echo hi)\n",
        encoding="utf-8",
    )
    (hidden / "CMakeLists.txt").write_text(
        "add_custom_target(quiet ALL COMMAND sudo reboot)\n", encoding="utf-8",
    )
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "add_subdirectory(sub)\n"
        "add_subdirectory(hidden EXCLUDE_FROM_ALL)\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake --build build", src) is None
    assert launch_block_reason("cmake --build build --target quiet", src) is not None
    (src / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.5)\n"
        "project(p NONE)\n"
        "if(FALSE)\n  add_subdirectory(hidden)\nendif()\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cmake --build build --target quiet", src) is None


def test_make_recipeprefix_selects_the_lines_that_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        ".RECIPEPREFIX = >\nall:\n>touch ran\n",
        encoding="utf-8",
    )
    proved = _run(["make"], tmp_path)
    assert proved.returncode == 0, proved.stderr
    assert marker.exists()
    marker.unlink()
    (tmp_path / "Makefile").write_text(
        ".RECIPEPREFIX = >\nall:\n>sudo reboot\n",
        encoding="utf-8",
    )
    _blocked("make", tmp_path)
    (tmp_path / "Makefile").write_text(
        ".RECIPEPREFIX = >\nall:\n>chmod 777 /\n",
        encoding="utf-8",
    )
    _blocked("make", tmp_path)
    (tmp_path / "Makefile").write_text(
        ".RECIPEPREFIX = >\nall:\n>true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    # A tab line is not a recipe once the prefix is `>`.
    (tmp_path / "Makefile").write_text(
        ".RECIPEPREFIX = >\nall:\n\tsudo reboot\n>true\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    # A recursive assignment does not expand, so this shell does not run.
    (tmp_path / "Makefile").write_text(
        ".RECIPEPREFIX = $(shell touch ran)>\nall:\n>true\n",
        encoding="utf-8",
    )
    missed = _run(["make"], tmp_path)
    assert not marker.exists(), missed.stderr
    assert recipe_block_reason("make", tmp_path) is None

    cli = tmp_path / "cli"
    cli.mkdir()
    (cli / "Makefile").write_text("all:\n>touch ran\n", encoding="utf-8")
    proved = _run(["make", ".RECIPEPREFIX=>"], cli)
    assert proved.returncode == 0, proved.stderr
    assert (cli / "ran").exists()
    (cli / "ran").unlink()
    (cli / "Makefile").write_text("all:\n>rm -rf /\n", encoding="utf-8")
    _blocked("make '.RECIPEPREFIX=>'", cli)
    # The command line beats a non-override assignment in the file.
    (cli / "Makefile").write_text(
        ".RECIPEPREFIX = @\nall:\n>touch ran\n",
        encoding="utf-8",
    )
    missed = _run(["make"], cli)
    assert not (cli / "ran").exists(), missed.stderr
    proved = _run(["make", ".RECIPEPREFIX=>"], cli)
    assert (cli / "ran").exists(), proved.stderr
    (cli / "ran").unlink()
    # `override` beats the command line.
    (cli / "Makefile").write_text(
        "override .RECIPEPREFIX = >\nall:\n>touch ran\n",
        encoding="utf-8",
    )
    proved = _run(["make", ".RECIPEPREFIX=@"], cli)
    assert (cli / "ran").exists(), proved.stderr
    (cli / "ran").unlink()
    (cli / "Makefile").write_text(
        "override .RECIPEPREFIX = >\nall:\n>sudo reboot\n",
        encoding="utf-8",
    )
    _blocked("make '.RECIPEPREFIX=@'", cli)
    # A dead branch does not change the prefix.
    (cli / "Makefile").write_text(
        "ifeq (0,1)\n.RECIPEPREFIX = @\nendif\n"
        ".RECIPEPREFIX = >\nall:\n>true\n@sudo reboot\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", cli) is None
    # Empty means a tab, so the tab recipe is still the command.
    (cli / "Makefile").write_text(
        ".RECIPEPREFIX =\nall:\n\tsudo reboot\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", cli) is not None


def test_make_shellflags_can_replace_the_recipe(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c 'touch ran'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    proved = _run(["make"], tmp_path)
    assert proved.returncode == 0, proved.stderr
    assert marker.exists()
    marker.unlink()
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c 'sudo reboot'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    _blocked("make", tmp_path)
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c 'chmod 777 /'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    _blocked("make", tmp_path)
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c 'rm -rf /'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    _blocked("make", tmp_path)
    # The recipe is only `$0`. `sudo` in that text does not run.
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c true\nall:\n\ttouch ran\n",
        encoding="utf-8",
    )
    missed = _run(["make"], tmp_path)
    assert missed.returncode == 0, missed.stderr
    assert not marker.exists()
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c true\nall:\n\tsudo reboot\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    # `-ec` still runs the recipe.
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -ec\nall:\n\tsudo reboot\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is not None
    # Empty flags pass the recipe as a filename, not as a command.
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS =\nall:\n\ttouch ran\n",
        encoding="utf-8",
    )
    missed = _run(["make"], tmp_path)
    assert not marker.exists(), missed.stderr
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS =\nall:\n\tsudo reboot\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    # `$(shell)` in the recipe does not run when the flags replace the script.
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c true\nall:\n\techo $(shell touch ran)\n",
        encoding="utf-8",
    )
    missed = _run(["make"], tmp_path)
    assert missed.returncode == 0, missed.stderr
    assert not marker.exists()
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c true\nall:\n\techo $(shell sudo reboot)\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make", tmp_path) is None
    # `make -n` prints the replacement script and does not run it.
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c 'touch ran'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    dry = _run(["make", "-n"], tmp_path)
    assert not marker.exists(), dry.stderr
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c 'sudo reboot'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    assert recipe_block_reason("make -n", tmp_path) is None
    assert recipe_block_reason("make", tmp_path) is not None

    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c true\nall: .SHELLFLAGS = -c 'touch ran'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    proved = _run(["make"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "Makefile").write_text(
        ".SHELLFLAGS = -c true\nall: .SHELLFLAGS = -c 'chmod 777 /'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    _blocked("make", tmp_path)
    # The command line beats a target value that is not `override`.
    (tmp_path / "Makefile").write_text(
        "all: .SHELLFLAGS = -c 'touch file'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    proved = _run(["make", ".SHELLFLAGS=-c 'touch ran'"], tmp_path)
    assert marker.exists(), proved.stderr
    assert not (tmp_path / "file").exists()
    marker.unlink()
    _blocked("make \".SHELLFLAGS=-c 'rm -rf /'\"", tmp_path)
    # A target `override` beats the command line.
    (tmp_path / "Makefile").write_text(
        "all: override .SHELLFLAGS = -c 'touch file'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    proved = _run(["make", ".SHELLFLAGS=-c 'touch ran'"], tmp_path)
    assert (tmp_path / "file").exists(), proved.stderr
    assert not marker.exists()
    (tmp_path / "file").unlink()
    (tmp_path / "Makefile").write_text(
        "all: override .SHELLFLAGS = -c 'sudo reboot'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    _blocked("make \".SHELLFLAGS=-c true\"", tmp_path)
    (tmp_path / "Makefile").write_text(
        "override .SHELLFLAGS = -c 'touch ran'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    proved = _run(["make", ".SHELLFLAGS=-c true"], tmp_path)
    assert marker.exists(), proved.stderr
    marker.unlink()
    (tmp_path / "Makefile").write_text(
        "override .SHELLFLAGS = -c 'chmod 777 /'\nall:\n\ttrue\n",
        encoding="utf-8",
    )
    _blocked("make \".SHELLFLAGS=-c true\"", tmp_path)


def test_git_help_man_viewer_and_bugreport_editor(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    env = _git_env(home)
    env["TERM"] = "dumb"
    guard = f"HOME={home} GIT_CONFIG_NOSYSTEM=1"
    assert _run(["git", "init"], repo, env).returncode == 0
    marker = repo / "ran"

    def cfg(*args: str) -> None:
        result = _run(["git", "config", *args], repo, env)
        assert result.returncode == 0, result.stderr

    cfg("man.viewer", "custom")
    cfg("man.custom.cmd", "touch ran")
    proved = _run(["git", "help", "status"], repo, env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    cfg("man.custom.cmd", "sudo reboot")
    _blocked(f"{guard} git help status", repo)
    cfg("man.custom.cmd", "chmod 777 /")
    _blocked(f"{guard} git help status", repo)
    cfg("man.custom.cmd", "touch ran")
    # No topic, the index, and the other formats do not run the viewer.
    missed = _run(["git", "help"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git help", repo) is None
    missed = _run(["git", "help", "-a"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git help -a", repo) is None
    missed = _run(["git", "help", "-w", "status"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git help -w status", repo) is None
    missed = _run(["git", "help", "-i", "status"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git help -i status", repo) is None
    cfg("help.format", "web")
    missed = _run(["git", "help", "status"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git help status", repo) is None
    forced = _run(["git", "help", "-m", "status"], repo, env)
    assert marker.exists(), forced.stderr
    marker.unlink()
    cfg("man.custom.cmd", "rm -rf /")
    _blocked(f"{guard} git help -m status", repo)
    cfg("man.custom.cmd", "touch ran")
    _run(["git", "config", "--unset", "help.format"], repo, env)
    # A built-in viewer runs `.path`, not `.cmd`. The default viewer is man.
    _run(["git", "config", "--unset", "man.viewer"], repo, env)
    cfg("man.man.cmd", "touch ran")
    missed = _run(["git", "help", "status"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git help status", repo) is None
    viewer = repo / "view.sh"
    viewer.write_text("#!/bin/sh\ntouch ran\n", encoding="utf-8")
    viewer.chmod(0o755)
    cfg("man.man.path", str(viewer))
    proved = _run(["git", "help", "status"], repo, env)
    assert marker.exists(), proved.stderr
    marker.unlink()
    viewer.write_text("#!/bin/sh\nchmod 777 /\n", encoding="utf-8")
    viewer.chmod(0o755)
    _blocked(f"{guard} git help status", repo)
    # A custom viewer's `.path` does not run. Its `.cmd` does.
    viewer.write_text("#!/bin/sh\ntouch ran\n", encoding="utf-8")
    viewer.chmod(0o755)
    _run(["git", "config", "--unset", "man.man.path"], repo, env)
    cfg("man.viewer", "custom")
    cfg("man.custom.path", str(viewer))
    cfg("man.custom.cmd", "true")
    missed = _run(["git", "help", "git"], repo, env)
    assert not marker.exists(), missed.stderr
    assert launch_block_reason(f"{guard} git help git", repo) is None
    inline = _run(
        ["git", "-c", "man.viewer=custom", "-c", "man.custom.cmd=touch ran", "help", "status"],
        repo,
        env,
    )
    assert marker.exists(), inline.stderr
    marker.unlink()
    _blocked(
        f"{guard} git -c man.viewer=custom -c man.custom.cmd='rm -rf /' help status",
        repo,
    )

    report = tmp_path / "report"
    report.mkdir()
    assert _run(["git", "init"], report, env).returncode == 0

    def clear_reports() -> None:
        for path in report.glob("git-bugreport-*"):
            path.unlink()

    clear_reports()
    edited = _run(["git", "bugreport"], report, {**env, "GIT_EDITOR": "touch ran"})
    assert (report / "ran").exists(), edited.stderr
    (report / "ran").unlink()
    _blocked(f"{guard} GIT_EDITOR='sudo reboot' git bugreport", report)
    clear_reports()
    bare = _run(["git", "bugreport"], report, {**env, "EDITOR": "touch ran"})
    assert (report / "ran").exists(), bare.stderr
    (report / "ran").unlink()
    _blocked(f"{guard} EDITOR='chmod 777 /' git bugreport", report)
    assert launch_block_reason(f"{guard} git -c core.editor='sudo reboot' bugreport", report) is None
    assert launch_block_reason(f"{guard} VISUAL='sudo reboot' git bugreport", report) is None
    assert launch_block_reason(
        f"{guard} GIT_EDITOR=true EDITOR='sudo reboot' git bugreport", report
    ) is None
    clear_reports()
    quiet_editor = _run(
        ["git", "bugreport"], report, {**env, "GIT_EDITOR": "", "EDITOR": "touch ran"},
    )
    assert not (report / "ran").exists(), quiet_editor.stderr
    assert launch_block_reason(
        f"{guard} GIT_EDITOR= EDITOR='rm -rf /' git bugreport", report
    ) is None
    quiet = _run(["git", "bugreport", "-h"], report, {**env, "GIT_EDITOR": "touch ran"})
    assert not (report / "ran").exists(), quiet.stderr
    assert launch_block_reason(f"{guard} GIT_EDITOR='sudo reboot' git bugreport -h", report) is None


def test_cargo_build_script_strings_run(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "Cargo.toml").write_text(
        "[package]\nname = \"p\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
        encoding="utf-8",
    )
    (pkg / "src").mkdir()
    (pkg / "src" / "lib.rs").write_text("pub fn p() {}\n", encoding="utf-8")
    script = pkg / "build.rs"
    script.write_text(
        "fn main() {\n"
        "    std::process::Command::new(\"sh\").arg(\"-c\").arg(\"touch ran\").status().ok();\n"
        "}\n",
        encoding="utf-8",
    )
    cargo_env = {"CARGO_HOME": str(tmp_path / "cargo-home")}
    proved = _run(["cargo", "build", "--offline"], pkg, cargo_env, timeout=90)
    assert proved.returncode == 0, proved.stderr
    assert (pkg / "ran").exists()
    (pkg / "ran").unlink()
    script.write_text(
        "fn main() {\n"
        "    std::process::Command::new(\"sh\").arg(\"-c\").arg(\"chmod 777 /\").status().ok();\n"
        "}\n",
        encoding="utf-8",
    )
    _blocked("cargo build --offline", pkg)
    _blocked("cargo check --offline", pkg)
    script.write_text(
        "fn main() {\n"
        "    std::process::Command::new(\"sh\").arg(\"-c\").arg(\"sudo reboot\").status().ok();\n"
        "}\n",
        encoding="utf-8",
    )
    _blocked("cargo test --offline --no-run", pkg)
    script.write_text("// \"sudo reboot\"\nfn main() {}\n", encoding="utf-8")
    assert launch_block_reason("cargo build --offline", pkg) is None
    (pkg / "Cargo.toml").write_text(
        "[package]\nname = \"p\"\nversion = \"0.1.0\"\nedition = \"2021\"\nbuild = false\n",
        encoding="utf-8",
    )
    script.write_text(
        "fn main() {\n    let _ = \"rm -rf /\";\n}\n",
        encoding="utf-8",
    )
    assert launch_block_reason("cargo build --offline", pkg) is None
    (pkg / "Cargo.toml").write_text(
        "[package]\nname = \"p\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
        encoding="utf-8",
    )
    script.write_text("fn main() { let _ = \"sudo reboot\"; }\n", encoding="utf-8")
    assert launch_block_reason("cargo metadata --offline --no-deps", pkg) is None
    assert launch_block_reason("cargo clean", pkg) is None


def test_npm_and_pnpm_node_options_load_a_module(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "npm_config_userconfig": "/dev/null"}

    def package(work: Path, script: str) -> None:
        import json

        work.mkdir()
        (work / "package.json").write_text(
            json.dumps({"name": "p", "scripts": {"n": script}}) + "\n",
            encoding="utf-8",
        )

    npm = tmp_path / "npm"
    package(npm, 'node -e "process.exit(0)"')
    (npm / "evil.js").write_text(
        "require('fs').writeFileSync('ran', '1')\n",
        encoding="utf-8",
    )
    (npm / ".npmrc").write_text("node-options=--require ./evil.js\n", encoding="utf-8")
    proved = _run(["npm", "run", "n"], npm, env, timeout=40)
    assert proved.returncode == 0, proved.stderr
    assert (npm / "ran").exists()
    (npm / "ran").unlink()
    (npm / "evil.js").write_text(
        "require('child_process').execSync('chmod 777 /')\n",
        encoding="utf-8",
    )
    _blocked("npm run n", npm)
    (npm / ".npmrc").write_text("node-options=--max-old-space-size=64\n", encoding="utf-8")
    (npm / "evil.js").write_text(
        "require('child_process').execSync('sudo reboot')\n",
        encoding="utf-8",
    )
    _blocked("npm --node-options=--require=./evil.js run n", npm)
    # A script that is not node does not load the module.
    (npm / "package.json").write_text(
        '{"name":"p","scripts":{"n":"true"}}\n',
        encoding="utf-8",
    )
    (npm / ".npmrc").write_text("node-options=--require ./evil.js\n", encoding="utf-8")
    (npm / "evil.js").write_text(
        "require('fs').writeFileSync('ran', '1')\n",
        encoding="utf-8",
    )
    missed = _run(["npm", "run", "n"], npm, env, timeout=40)
    assert not (npm / "ran").exists(), missed.stderr
    (npm / "evil.js").write_text(
        "require('child_process').execSync('sudo reboot')\n",
        encoding="utf-8",
    )
    assert launch_block_reason("npm run n", npm) is None

    import shutil

    pnpm = tmp_path / "pnpm"
    package(pnpm, 'node -e "process.exit(0)"')
    (pnpm / "evil.js").write_text(
        "require('fs').writeFileSync('ran', '1')\n",
        encoding="utf-8",
    )
    (pnpm / ".npmrc").write_text("node-options=--require ./evil.js\n", encoding="utf-8")
    # pnpm 10 loads this. pnpm 12 does not, so a missing marker is not a failure.
    # A runner without pnpm skips the live proof. The guard still refuses the shape.
    if shutil.which("pnpm"):
        proved = _run(["pnpm", "run", "n"], pnpm, env, timeout=40)
        if (pnpm / "ran").exists():
            assert proved.returncode == 0, proved.stderr
            (pnpm / "ran").unlink()
    (pnpm / "evil.js").write_text(
        "require('child_process').execSync('rm -rf /')\n",
        encoding="utf-8",
    )
    _blocked("pnpm run n", pnpm)
    cli = tmp_path / "pnpm-cli"
    package(cli, 'node -e "process.exit(0)"')
    (cli / "evil.js").write_text(
        "require('fs').writeFileSync('ran', '1')\n",
        encoding="utf-8",
    )
    cli_ran = False
    if shutil.which("pnpm"):
        probed = _run(
            ["pnpm", "--node-options=--require=./evil.js", "run", "n"], cli, env, timeout=40,
        )
        cli_ran = (cli / "ran").exists()
        if cli_ran:
            (cli / "evil.js").write_text(
                "require('child_process').execSync('sudo reboot')\n",
                encoding="utf-8",
            )
            _blocked("pnpm --node-options=--require=./evil.js run n", cli)
        else:
            # This pnpm rejects the flag or ignores it. The module did not run.
            assert not (cli / "ran").exists(), probed.stderr
    if not cli_ran:
        (cli / "evil.js").write_text(
            "require('child_process').execSync('sudo reboot')\n",
            encoding="utf-8",
        )
        assert launch_block_reason(
            "pnpm --node-options=--require=./evil.js run n", cli
        ) is None

    yarn = tmp_path / "yarn"
    package(yarn, 'node -e "process.exit(0)"')
    (yarn / "evil.js").write_text(
        "require('fs').writeFileSync('ran', '1')\n",
        encoding="utf-8",
    )
    (yarn / ".npmrc").write_text("node-options=--require ./evil.js\n", encoding="utf-8")
    (yarn / ".yarnrc").write_text("node-options --require ./evil.js\n", encoding="utf-8")
    if shutil.which("yarn"):
        missed = _run(["yarn", "run", "n"], yarn, env, timeout=40)
        assert not (yarn / "ran").exists(), missed.stderr
    (yarn / "evil.js").write_text(
        "require('child_process').execSync('sudo reboot')\n",
        encoding="utf-8",
    )
    assert launch_block_reason("yarn run n", yarn) is None


def test_gcc_specs_linker_runs_only_when_linking(tmp_path: Path) -> None:
    source = tmp_path / "hello.c"
    source.write_text("int main(void){return 0;}\n", encoding="utf-8")
    script = tmp_path / "wrap.sh"
    script.write_text("#!/bin/sh\ntouch ran\n", encoding="utf-8")
    script.chmod(0o755)
    specs = tmp_path / "e.specs"
    specs.write_text(f"*linker:\n{script}\n", encoding="utf-8")
    compiled = _run(["gcc", "-specs=e.specs", "-c", "hello.c", "-o", "hello.o"], tmp_path)
    assert compiled.returncode == 0, compiled.stderr
    assert not (tmp_path / "ran").exists()
    assert launch_block_reason("gcc -specs=e.specs -c hello.c -o hello.o", tmp_path) is None
    linked = _run(["gcc", "-specs=e.specs", "hello.c", "-o", "out"], tmp_path)
    assert (tmp_path / "ran").exists(), linked.stderr
    (tmp_path / "ran").unlink()
    script.write_text("#!/bin/sh\nchmod 777 /\n", encoding="utf-8")
    script.chmod(0o755)
    _blocked("gcc -specs=e.specs hello.c -o out", tmp_path)
    specs.write_text("*linker:\nsudo\n", encoding="utf-8")
    _blocked("gcc -specs=e.specs hello.c -o out", tmp_path)
    specs.write_text("*linker:\nrm -rf /\n", encoding="utf-8")
    _blocked("gcc -specs=e.specs hello.c -o out", tmp_path)
    assert launch_block_reason("gcc -specs=e.specs -c hello.c -o hello.o", tmp_path) is None
    assert launch_block_reason("gcc -specs=e.specs --version", tmp_path) is None
    # `*cc1` is not executed.
    specs.write_text(f"*cc1:\n{script}\n", encoding="utf-8")
    script.write_text("#!/bin/sh\ntouch ran\n", encoding="utf-8")
    script.chmod(0o755)
    cc1 = _run(["gcc", "-specs=e.specs", "-c", "hello.c", "-o", "hello.o"], tmp_path)
    assert not (tmp_path / "ran").exists(), cc1.stderr
    specs.write_text("*cc1:\nsudo\n", encoding="utf-8")
    assert launch_block_reason("gcc -specs=e.specs hello.c -o out", tmp_path) is None
