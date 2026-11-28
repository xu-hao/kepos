"""Deterministic shell command analysis: stable signatures, expected failures, and referenced paths."""

from __future__ import annotations

import os
import re
import shlex

PUNCTUATION = "();<>|&\n"
SEPARATOR = re.compile(r"^[();|&\n]+$")
HEREDOC = re.compile(r"<<-?\s*([\"']?)([A-Za-z_]\w*)\1")
ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*\+?=")
PYTHON = re.compile(r"^(?:python|pypy)(?:\d+(?:\.\d+)?)?$")
SUBCOMMAND = re.compile(r"^[A-Za-z][A-Za-z0-9:._-]{0,40}$")

SETUP = frozenset({
    "cd", "pushd", "popd", "export", "set", "source", ".", "mkdir", "echo", "printf", "true", ":",
    "sleep", "unset", "umask", "trap", "local", "shopt", "read", "exit", "return",
})
KEYWORDS = frozenset({"if", "then", "else", "elif", "fi", "while", "until", "do", "done", "esac", "!", "{", "}"})
WRAPPERS = frozenset({"sudo", "env", "time", "nice", "nohup", "exec", "command", "stdbuf", "timeout", "xargs"})
SUBCOMMAND_TOOLS = frozenset({
    "git", "gh", "npm", "pnpm", "yarn", "bun", "cargo", "go", "docker", "kubectl", "uv", "pip", "pip3",
    "make", "just", "agc", "kepos", "poetry", "terraform", "apt", "brew", "systemctl", "ruff",
})
OPTIONS_WITH_VALUE = frozenset({"-C", "-c", "-R", "--repo", "--git-dir", "--work-tree", "--prefix", "--directory"})
DIRECTORY_FLAGS = frozenset({"-C", "--directory", "--cwd", "--git-dir", "--work-tree", "--prefix", "--rootdir"})
DIRECTORY_FLAG_TOOLS = frozenset({"git", "make", "tar", "uv", "npm", "pnpm", "yarn", "just", "pytest"})
# Exit status 1 from these means "no match" or "different", not a fumble.
PREDICATES = frozenset({"grep", "egrep", "fgrep", "rg", "diff", "cmp", "test", "[", "[[", "which", "pgrep",
                        "git grep"})


def strip_heredocs(command: str) -> str:
    """Drop heredoc bodies and comment lines, keeping only the shell commands themselves."""

    kept: list[str] = []
    waiting: list[str] = []
    for line in command.replace("\\\n", " ").split("\n"):
        if waiting:
            if line.strip() == waiting[0]:
                waiting.pop(0)
            continue
        waiting = [match.group(2) for match in HEREDOC.finditer(line)]
        if not line.lstrip().startswith("#"):
            kept.append(line)
    return "\n".join(kept)


def _tokens(command: str) -> list[str]:
    text = strip_heredocs(command[:20000])
    lexer = shlex.shlex(text, posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return re.findall(r"[^\s;|&]+|[;|&\n]+", text)


def segments(command: str) -> list[list[str]]:
    """Split a command line into simple commands, dropping heredoc bodies."""

    found: list[list[str]] = [[]]
    for token in _tokens(command):
        if SEPARATOR.match(token):
            found.append([])
        else:
            found[-1].append(token)
    return [words for words in found if words]


def _unwrap(words: list[str]) -> list[str]:
    """Drop leading keywords, environment assignments, and transparent wrappers."""

    index = 0
    wrapped = False
    while index < len(words):
        word = words[index]
        if word in KEYWORDS or ASSIGNMENT.match(word):
            index += 1
        elif os.path.basename(word) in WRAPPERS:
            index, wrapped = index + 1, True
        elif wrapped and (word.startswith("-") or re.match(r"^\d+[smhd]?$", word)):
            index += 1
        else:
            break
    return words[index:]


def _program(word: str) -> str:
    """Keep repository-relative script paths; reduce installed or external ones to a basename."""

    trimmed = word.removeprefix("./")
    if "/" in trimmed and not trimmed.startswith(("/", "~", "..", "$")) and "bin/" not in trimmed:
        return trimmed
    return os.path.basename(trimmed) or trimmed


def _subcommands(args: list[str], depth: int) -> list[str]:
    names: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in OPTIONS_WITH_VALUE:
            skip = True
        elif not arg.startswith("-"):
            if not SUBCOMMAND.match(arg):
                break
            names.append(arg)
            if len(names) == depth:
                break
    return names


def _script(args: list[str]) -> str | None:
    return next((_program(a) for a in args if not a.startswith("-") and not a.startswith("<")), None)


def _describe_python(args: list[str], depth: int) -> str | None:
    if "-m" in args[:-1]:
        at = args.index("-m")
        module, rest = args[at + 1], args[at + 2:]
        if module in ("pytest", "pip", "ruff", "mypy", "unittest", "kepos"):
            return _describe(module, rest, depth)
        return f"python -m {module}"
    if "-c" in args:
        return "python -c"
    script = _script(args)
    return f"python {script}" if script else "python"


def _describe_shell(name: str, args: list[str], depth: int) -> str | None:
    for at, arg in enumerate(args[:-1]):
        if re.match(r"^-[a-z]*c$", arg):
            return signature(args[at + 1], depth + 1)
    script = _script(args)
    return f"{name} {script}" if script else name


def _describe(name: str, args: list[str], depth: int) -> str | None:
    if PYTHON.match(name):
        return _describe_python(args, depth)
    if name in ("bash", "sh", "zsh"):
        return _describe_shell(name, args, depth)
    if name in ("uv", "poetry") and args[:1] == ["run"]:
        rest = args[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in ("--with", "--python", "-p", "--directory") else rest[1:]
        return signature(shlex.join(rest), depth + 1) or f"{name} run"
    if name not in SUBCOMMAND_TOOLS:
        return name
    wanted = 2 if name == "gh" else 1
    names = _subcommands(args, wanted)
    if name in ("npm", "pnpm", "yarn", "bun") and names == ["run"]:
        names = _subcommands(args, 2)
    return " ".join([name, *names])


def _substantive(command: str) -> list[list[str]]:
    found = []
    for words in segments(command):
        words = _unwrap(words)
        if words and _program(words[0]) not in SETUP and not words[0].startswith(("$", "<", ">", "#")):
            if words[0] not in ("for", "case", "function"):
                found.append(words)
    return found


def signature(command: str, depth: int = 0) -> str | None:
    """Return the command class, e.g. ``pytest``, ``git rebase``, or ``bash scripts/check``."""

    if depth > 3:
        return None
    commands = _substantive(command)
    if not commands:
        return None
    return _describe(_program(commands[0][0]), commands[0][1:], depth)


def expected_failure(command: str, exit_code: int | None) -> bool:
    """Whether a non-zero status is ordinary control flow (``grep`` finding nothing)."""

    commands = _substantive(command)
    if exit_code != 1 or not commands:
        return False
    final = commands[-1]
    name = _describe(_program(final[0]), final[1:], 0)
    if name == "git diff" and {"--quiet", "--exit-code"} & set(final):
        return True
    return name in PREDICATES


def directory_changes(command: str) -> list[str | None]:
    """Return directory targets in order; ``None`` marks a target that cannot be resolved."""

    targets: list[str | None] = []
    for words in segments(command):
        words = _unwrap(words)
        if not words:
            continue
        name = os.path.basename(words[0])
        if name in ("cd", "pushd"):
            operands = [w for w in words[1:] if w == "-" or not w.startswith("-")]
            targets.append(_literal(operands[0]) if operands else "~")
        elif name in DIRECTORY_FLAG_TOOLS:
            targets.extend(_literal(value) for value in _flag_values(words[1:]))
    return targets


def _flag_values(args: list[str]) -> list[str]:
    values = []
    for at, arg in enumerate(args):
        flag, equals, value = arg.partition("=")
        if flag in DIRECTORY_FLAGS and (equals or at + 1 < len(args)):
            values.append(value if equals else args[at + 1])
    return values


def _literal(target: str) -> str | None:
    return None if target == "-" or "$" in target or "`" in target else target


def path_tokens(command: str) -> list[str]:
    """Return operands that name absolute, home-relative, or parent-relative paths."""

    found = []
    for words in segments(command):
        for word in words:
            value = word.partition("=")[2] if word.startswith("-") or ASSIGNMENT.match(word) else word
            if value.startswith(("/", "~/", "../")) or value in ("..", "~"):
                found.append(value)
    return found
