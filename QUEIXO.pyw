"""QUEIXO — interface local para a Maratona de Programação."""

import ctypes
from ctypes import wintypes
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from http.client import HTTPException
from io import BytesIO
from itertools import zip_longest
import json
from math import cos, sin, tau
from pathlib import Path, PurePosixPath
import os
from queue import Empty, Queue
from random import random
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, font as tkfont, ttk
from zipfile import BadZipFile, ZipFile
from zlib import compressobj, decompress, error as DecompressionError

from queixo_catalogo import Catalog, CatalogError


BG = "#000000"
PANEL = "#100d0f"
EDGE = "#634550"
PINK = "#d2738a"
SAND = "#c1b492"
LIGHT = "#e8dece"
MUTED = "#a49890"
MONO = "Cascadia Mono"
CORNER_FONT = ("Terminal", -10)
TERMINAL = "#080609"
TERMINAL_GREEN = "#65ff82"
TERMINAL_RED = "#ff5264"
BUTTON_PINK = "#8d354d"
SOURCE_TYPES = (".cpp", ".cc", ".cxx")
DEFAULT_TIME_LIMIT_MS = 1000
BLOCK_SIZE = 64 * 1024
DETAIL_PAGE_SIZE = 8192
DIFF_PAGE_LINES = 160
VICTORY_GIF = Path(__file__).with_name("vitoria.gif")
TIMEOUT_GIF = Path(__file__).with_name("tempo-limite.gif")
FAILURE_IMAGE = Path(__file__).with_name("erro-saida.png")
FAILURE_MESSAGE = "Alguma saída não está certa, conserta aí!"
BUNDLED_COMPILER = Path(__file__).with_name("MinGW64") / "bin" / "g++.exe"
SCROLLBAR_STYLE = "Queixo.Vertical.TScrollbar"
HORIZONTAL_SCROLLBAR_STYLE = "Queixo.Horizontal.TScrollbar"


@dataclass(frozen=True)
class LastRun:
    source: Path
    package: Path
    problem: tuple[str, ...] | None
    limit_ms: int | None
    last_case: str | None = None
    title: str | None = None

    @classmethod
    def load(cls, path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            source, package = data["source"], data["package"]
            problem, limit_ms = data["problem"], data["limit_ms"]
            if not isinstance(source, str) or not isinstance(package, str):
                return None
            if problem is not None and (
                not isinstance(problem, list) or not all(isinstance(part, str) for part in problem)
            ):
                return None
            if limit_ms is not None and (type(limit_ms) is not int or not 0 < limit_ms <= 999999999):
                return None
            last_case = data.get("last_case")
            if not isinstance(last_case, str) or not last_case:
                last_case = None
            title = data.get("title")
            if not isinstance(title, str):
                title = None
            return cls(Path(source), Path(package), None if problem is None else tuple(problem),
                       limit_ms, last_case, title)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, prefix="ultimo-", suffix=".tmp", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump({
                    "source": str(self.source), "package": str(self.package),
                    "problem": self.problem, "limit_ms": self.limit_ms, "last_case": self.last_case,
                    "title": self.title,
                }, stream, ensure_ascii=False)
            temporary.replace(path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def last_run_path():
    app_data = os.environ.get("LOCALAPPDATA")
    root = Path(app_data) if app_data else Path.home() / ".config"
    return root / "QUEIXO" / "ultimo-teste.json"


class JudgingError(Exception):
    pass


class Cancelled(Exception):
    pass


def check_cancel(cancel):
    if cancel.is_set():
        raise Cancelled()


def copy_stream(source, destination, cancel):
    with destination.open("wb") as target:
        while block := source.read(BLOCK_SIZE):
            check_cancel(cancel)
            target.write(block)


def find_compiler():
    if BUNDLED_COMPILER.is_file():
        return str(BUNDLED_COMPILER)
    compiler = shutil.which("g++")
    if compiler:
        return compiler
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        folder = os.environ.get(variable)
        if folder:
            candidate = Path(folder) / "Dev-Cpp" / "MinGW64" / "bin" / "g++.exe"
            if candidate.is_file():
                return str(candidate)
    raise JudgingError("Compilador g++ não encontrado no sistema nem no Dev-C++.")


TEST_FOLDER_NAMES = {"teste", "testes", "test", "tests"}


def collect_problems(members, package=None):
    layouts = {}
    direct_question = package is not None and package.stem.casefold().endswith("_testes")
    for name, member in members:
        parts = PurePosixPath(name.replace("\\", "/")).parts
        filename = parts[-1]
        if len(parts) >= 2 and parts[-2].lower() in ("input", "output"):
            location, kind = parts[:-2], parts[-2].lower()
            priority = 1
        elif PurePosixPath(filename).suffix.lower() in (".in", ".sol", ".out"):
            file = PurePosixPath(filename)
            location, kind = parts[:-1], "input" if file.suffix.lower() == ".in" else "output"
            filename = file.stem
            priority = 0
        else:
            continue
        root = location
        for index, part in enumerate(location):
            if part.casefold().endswith("_testes"):
                root = location[:index + 1]
                break
        else:
            if direct_question:
                root = ()
            elif location and location[-1].casefold() in TEST_FOLDER_NAMES:
                root = location[:-1]
        choices = layouts.setdefault(root, {})
        group = choices.setdefault((priority, location), {"input": {}, "output": {}})
        files = group[kind]
        if filename in files:
            raise JudgingError(f"Arquivo de teste duplicado. {name}")
        files[filename] = member
    if not layouts:
        raise JudgingError("Use pastas input e output ou pares .in/.sol ou .in/.out.")
    groups = {}
    for root, choices in layouts.items():
        ordered = sorted(choices, key=lambda item: (item[0], len(item[1]), item[1]))
        for key in ordered:
            group = choices[key]
            if group["input"] and group["input"].keys() == group["output"].keys():
                break
        else:
            group = choices[ordered[0]]
        groups[root] = group
    return groups


def folder_members(folder):
    return ((file.relative_to(folder).as_posix(), file)
            for file in folder.rglob("*") if file.is_file())


def zip_members(archive):
    return ((member.filename, member) for member in archive.infolist() if not member.is_dir())


def problem_cases(groups, source, chosen=None):
    if chosen is not None:
        if chosen not in groups:
            # Earlier versions saved the nested test directory as the question identifier.
            legacy_roots = [root for root in groups if chosen[:len(root)] == root and (
                root or len(groups) == 1
            )]
            if len(legacy_roots) != 1:
                raise JudgingError("A questão selecionada não está mais no pacote de testes.")
            chosen = legacy_roots[0]
        group = groups[chosen]
    elif len(groups) == 1:
        group = next(iter(groups.values()))
    else:
        identifier = re.fullmatch(r"([A-Z])[-_](\d{4})", source.stem, re.IGNORECASE)
        matches = []
        if identifier:
            letter, year = identifier.groups()
            for prefix, candidate in groups.items():
                folder = prefix[-1] if prefix else ""
                if re.match(rf"^{letter}[_-]", folder, re.IGNORECASE) and re.search(
                    rf"(?<!\d){year}(?!\d)", folder
                ):
                    matches.append(candidate)
        if len(matches) != 1:
            raise JudgingError(
                "Os testes reúnem várias questões. Selecione a pasta da questão ou use um nome como E-2024.cpp."
            )
        group = matches[0]

    inputs, outputs = group["input"], group["output"]
    if not inputs or inputs.keys() != outputs.keys():
        difference = sorted(inputs.keys() ^ outputs.keys())
        examples = ", ".join(difference[:4])
        raise JudgingError(f"Há testes sem um par de entrada e saída. {examples}".strip())

    def case_order(name):
        return [int(part) if index % 2 else part.casefold()
                for index, part in enumerate(re.split(r"(\d+)", name))]

    return [(name, inputs[name], outputs[name]) for name in sorted(inputs, key=case_order)]


def run_process(command, cancel, *, folder, stdin, stdout, stderr, timeout=None):
    check_cancel(cancel)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    bundle = getattr(sys, "_MEIPASS", None) if os.name == "nt" else None
    env = None
    if bundle:
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join((str(BUNDLED_COMPILER.parent), env.get("PATH", "")))
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        process = subprocess.Popen(
            command, cwd=folder, stdin=stdin, stdout=stdout, stderr=stderr,
            creationflags=flags, env=env,
        )
    finally:
        if bundle:
            ctypes.windll.kernel32.SetDllDirectoryW(bundle)
    with process:
        started = monotonic()
        try:
            while True:
                check_cancel(cancel)
                if timeout is not None and monotonic() - started >= timeout:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    return process.wait(timeout=0.05), monotonic() - started
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                process.kill()


def first_output_error(actual, expected, cancel):
    for number, (received, reference) in enumerate(zip_longest(actual, expected), 1):
        check_cancel(cancel)
        if received is None:
            return number, "Faltou esta linha na saída do programa."
        if reference is None:
            return number, "O programa imprimiu uma linha extra."
        if received.replace(b"\r\n", b"\n") != reference.replace(b"\r\n", b"\n"):
            return number, ""
    return None, ""


def diagnostics(path):
    with path.open("rb") as stream:
        data = stream.read(8193)
    return data[:8192].decode("utf-8", errors="replace").strip() + (
        "\n[Saída abreviada.]" if len(data) > 8192 else ""
    )


def text_line(data):
    if data is None:
        return ""
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


@dataclass(frozen=True)
class TestFile:
    preview: str
    data: bytes
    size: int

    @classmethod
    def capture(cls, path, cancel):
        compressor = compressobj(level=1)
        chunks = []
        size = 0
        with path.open("rb") as stream:
            first = stream.read(BLOCK_SIZE)
            preview = text_line(first.split(b"\n", 1)[0][:120]).removesuffix("\r")
            block = first
            while block:
                check_cancel(cancel)
                size += len(block)
                chunks.append(compressor.compress(block))
                block = stream.read(BLOCK_SIZE)
        chunks.append(compressor.flush())
        return cls(preview, b"".join(chunks), size)

    def text(self):
        return text_line(decompress(self.data))


@dataclass(frozen=True)
class TestResult:
    name: str
    verdict: str
    input_file: TestFile | None = None
    output_file: TestFile | None = None
    expected_file: TestFile | None = None
    error_line: int | None = None
    details: str = ""
    single_input: bool = False

    @property
    def result_text(self):
        if self.verdict == "YES":
            return "YES"
        if self.verdict in ("Erro de memória", "Runtime Error"):
            title = "ERRO DE MEMÓRIA" if self.verdict == "Erro de memória" else "ERRO DE EXECUÇÃO"
            return f"☠ {title} ☠"
        location = f" · linha {self.error_line}" if self.error_line is not None else ""
        return f"☠ ERRADO ☠{location}"


class OutputComparison:
    def __init__(self, actual, expected):
        self.actual = self.read_lines(actual)
        self.expected = self.actual if actual is expected else self.read_lines(expected)
        self.blocks = []
        self.total = 0
        self.first_difference = None

        common = min(len(self.actual), len(self.expected))
        prefix = 0
        while prefix < common and self.actual[prefix] == self.expected[prefix]:
            prefix += 1
        suffix = 0
        while suffix < common - prefix and self.actual[-1 - suffix] == self.expected[-1 - suffix]:
            suffix += 1
        actual_end = len(self.actual) - suffix
        expected_end = len(self.expected) - suffix
        self.add_block("equal", 0, prefix, 0, prefix)

        # A bounded alignment keeps very large or repetitive outputs responsive.
        if max(actual_end - prefix, expected_end - prefix) <= 1200:
            matcher = SequenceMatcher(
                None, self.actual[prefix:actual_end], self.expected[prefix:expected_end], autojunk=False,
            )
            for tag, a, b, c, d in matcher.get_opcodes():
                self.add_block(tag, a + prefix, b + prefix, c + prefix, d + prefix)
        else:
            self.add_block("replace", prefix, actual_end, prefix, expected_end)
        self.add_block("equal", actual_end, len(self.actual), expected_end, len(self.expected))

    @staticmethod
    def read_lines(file):
        return [line.replace(b"\r\n", b"\n") for line in BytesIO(decompress(file.data))]

    def add_block(self, tag, actual_start, actual_end, expected_start, expected_end):
        length = max(actual_end - actual_start, expected_end - expected_start)
        if not length:
            return
        self.blocks.append((self.total, length, tag, actual_start, actual_end, expected_start, expected_end))
        if tag != "equal" and self.first_difference is None:
            self.first_difference = self.total
        self.total += length

    def page(self, start, count):
        for offset, length, tag, a, b, c, d in self.blocks:
            if offset >= start + count:
                break
            for delta in range(max(start - offset, 0), min(start + count - offset, length)):
                left = a + delta if a + delta < b else None
                right = c + delta if c + delta < d else None
                actual = self.actual[left] if left is not None else None
                expected = self.expected[right] if right is not None else None
                yield left, actual, right, expected, tag != "equal" and actual != expected


class InputPages:
    def __init__(self, file):
        self.data = decompress(file.data) if file is not None else b""
        newlines = self.data.count(b"\n")
        self.line_count = newlines + int(bool(self.data) and not self.data.endswith(b"\n"))
        self.offsets = [0]
        position = 0
        for _ in range((self.line_count - 1) // DIFF_PAGE_LINES):
            for _ in range(DIFF_PAGE_LINES):
                position = self.data.index(b"\n", position) + 1
            self.offsets.append(position)

    def page(self, index):
        start = self.offsets[index]
        end = self.offsets[index + 1] if index + 1 < len(self.offsets) else len(self.data)
        return enumerate(BytesIO(self.data[start:end]), index * DIFF_PAGE_LINES)


def display_diff_line(number, data, width, different, *, limit=DETAIL_PAGE_SIZE):
    if number is None:
        return f"{'':>{width}} │ —\n"
    line = data[:limit].decode("utf-8", errors="backslashreplace").removesuffix("\n")
    line = line.replace("\r", "\\r").replace("\x00", "\\0")
    if limit is None and len(line) > DETAIL_PAGE_SIZE:
        continuation = f"\n{'↳':>{width}} │ "
        line = continuation.join(
            line[start:start + DETAIL_PAGE_SIZE] for start in range(0, len(line), DETAIL_PAGE_SIZE)
        )
    elif limit is not None and len(data) > limit:
        line += " … [linha abreviada]"
    elif different:
        content = line.rstrip(" \t")
        trailing = line[len(content):].replace(" ", "·").replace("\t", "→")
        line = content + trailing
        if not data.endswith(b"\n"):
            line += " [sem quebra]"
    return f"{number + 1:>{width}} │ {line}\n"


def debug_source(source):
    if not getattr(sys, "frozen", False):
        dependencies = Path(__file__).resolve().parent.parent / "work" / "queixo-debug-deps" / "python"
        if dependencies.is_dir() and str(dependencies) not in sys.path:
            sys.path.append(str(dependencies))
    from tree_sitter import Language, Parser
    import tree_sitter_cpp

    source = source.removeprefix(b"\xef\xbb\xbf")
    root = Parser(Language(tree_sitter_cpp.language())).parse(source).root_node
    pending = [root]
    edits = {}
    while pending:
        node = pending.pop()
        if node.type != "function_definition":
            if node.type in ("translation_unit", "preproc_if", "preproc_ifdef",
                             "preproc_else", "preproc_elif"):
                pending.extend(reversed(node.named_children))
            continue
        declarator = node.child_by_field_name("declarator")
        while declarator is not None and declarator.type != "identifier":
            declarator = declarator.child_by_field_name("declarator")
        body = node.child_by_field_name("body")
        if declarator is None or declarator.text != b"main" or body is None:
            continue
        edits.setdefault(body.start_byte + 1, []).append(b"queixo_debug_prepare();")
        edits.setdefault(body.end_byte - 1, []).append(b"queixo_debug_checkpoint();")
        statements = list(body.named_children)
        while statements:
            statement = statements.pop()
            if statement.type in ("lambda_expression", "class_specifier", "struct_specifier",
                                  "union_specifier", "function_definition"):
                continue
            if statement.type == "return_statement":
                expression = next((child for child in statement.named_children
                                   if child.type != "comment"), None)
                if expression is not None:
                    grouped = expression.type != "initializer_list"
                    edits.setdefault(expression.start_byte, []).append(
                        b"queixo_debug_return_value((" if grouped else b"queixo_debug_return_value("
                    )
                    edits.setdefault(expression.end_byte, []).append(b"))" if grouped else b")")
                continue
            if statement.type == "compound_statement" and any(
                child.type == "declaration" for child in statement.named_children
            ):
                line = statement.end_point.row + 1
                edits.setdefault(statement.end_byte - 1, []).append(
                    f"queixo_debug_scope({line},queixo_debug_output_position());".encode("ascii")
                )
            statements.extend(statement.named_children)
    if not edits:
        raise JudgingError("O depurador não encontrou uma definição de main no arquivo.")
    for offset, insertions in sorted(edits.items(), reverse=True):
        source = source[:offset] + b"".join(insertions) + source[offset:]
    return (
        b'extern "C" void queixo_debug_prepare();\n'
        b'extern "C" void queixo_debug_checkpoint();\n'
        b'extern "C" long queixo_debug_output_position();\n'
        b'extern "C" void queixo_debug_scope(int, long);\n'
        b'extern "C" int queixo_debug_return_value(int);\n'
        b'#line 1 "solucao.cpp"\n' + source
    )


def inspect_last_input(compiler, source, include_dir, folder, cancel, error_line):
    debugger = next((str(path) for path in (
        Path(__file__).with_name("debugger") / "gdb.exe",
        Path(__file__).resolve().parent.parent / "work" / "queixo-debug-deps" / "debugger" / "gdb.exe",
        Path(compiler).with_name("gdb.exe"),
    ) if path.is_file()), None) or shutil.which("gdb")
    if not debugger:
        return "GDB não encontrado. Use o QUEIXO.exe com o depurador incluído."

    debug_cpp = folder / "debug.cpp"
    helper = folder / "debug-hook.cpp"
    log = folder / "debug-log.txt"
    script = folder / "debug.gdb"
    try:
        debug_cpp.write_bytes(debug_source(source.read_bytes()))
        helper.write_text(
            '#include <cstdio>\n'
            'extern "C" void queixo_debug_prepare() {\n'
            '    std::freopen("entrada", "r", stdin);\n'
            '    std::freopen("debug-saida", "w", stdout);\n'
            '}\n'
            'extern "C" void queixo_debug_checkpoint() {}\n'
            'extern "C" long queixo_debug_output_position() {\n'
            '    return std::fflush(stdout) == 0 ? std::ftell(stdout) : -1;\n'
            '}\n'
            'extern "C" void queixo_debug_scope(int line, long position) {}\n'
            'extern "C" int queixo_debug_return_value(int value) { return value; }\n',
            encoding="ascii",
        )
        with log.open("wb") as messages:
            code, _ = run_process(
                [compiler, "-O0", "-g", "-fno-inline", "-static", "-iquote", str(include_dir),
                 debug_cpp.name, helper.name, "-o", "debug.exe"],
                cancel, folder=folder, stdin=subprocess.DEVNULL,
                stdout=messages, stderr=subprocess.STDOUT,
            )
        if code:
            return f"Não foi possível compilar para depuração.\n\n{diagnostics(log)}"
        commands = ["set pagination off", "set confirm off", "set auto-load off",
                    "set print elements 32", "set print pretty on", "set print static-members off"]
        commands.extend([
            "break queixo_debug_scope", "commands", "silent",
            r'printf "QUEIXO_SCOPE %d %ld\n", line, position', "up-silently", "info locals",
            r"echo QUEIXO_VALUES_END\n", "continue", "end",
        ])
        for checkpoint in ("queixo_debug_return_value", "queixo_debug_checkpoint"):
            commands.extend([f"break {checkpoint}", "commands", "silent",
                             r"echo QUEIXO_VALUES_BEGIN\n", "up-silently",
                             "info args", "info locals", r"echo QUEIXO_VALUES_END\n", "quit", "end"])
        commands.extend(["run", "backtrace 6"])
        script.write_text("\n".join(commands) + "\n", encoding="ascii")
        timed_out = False
        with log.open("wb") as messages:
            try:
                run_process(
                    [debugger, "--batch", "-nx", "-q", "-x", script.name, "debug.exe"],
                    cancel, folder=folder, stdin=subprocess.DEVNULL,
                    stdout=messages, stderr=subprocess.STDOUT, timeout=15,
                )
            except subprocess.TimeoutExpired:
                timed_out = True
        error_position = None
        if error_line is not None:
            with (folder / "obtido").open("rb") as output:
                for number, _ in enumerate(output, 1):
                    check_cancel(cancel)
                    if number == error_line:
                        error_position = output.tell()
                        break
        return debug_values(log, timed_out, error_line, error_position)
    except ImportError:
        return "A versão em Python precisa de tree-sitter e tree-sitter-cpp para depurar."
    except (JudgingError, OSError, ValueError) as error:
        return f"Falha na depuração.\n\n{error}"


def debug_values(log, timed_out, error_line, error_position):
    snapshots = {}
    final = None
    section = None
    position = None
    near_error = None
    values = []
    with log.open(encoding="utf-8", errors="replace") as stream:
        for raw in stream:
            line = raw.rstrip("\r\n")
            if line.startswith("QUEIXO_SCOPE "):
                _, block, offset = line.split()
                section, position, values = int(block), int(offset), []
            elif line == "QUEIXO_VALUES_BEGIN":
                section, values = "main", []
            elif line == "QUEIXO_VALUES_END" and section is not None:
                rendered = "\n".join(values)
                if section == "main":
                    final = rendered
                elif rendered:
                    snapshots.setdefault(section, deque(maxlen=2)).append(rendered)
                    if near_error is None and error_position is not None and position >= error_position:
                        near_error = (section, rendered)
                section = None
            elif section is not None and line not in ("No arguments.", "No locals."):
                values.append(line)

    sections = []
    if timed_out:
        sections.append("A depuração atingiu 15 s. Os valores abaixo são parciais.")
    if near_error is not None:
        block, rendered = near_error
        sections.append(f"Após a saída da linha {error_line} · fim do bloco na linha {block}\n{rendered}")
    if final is not None:
        sections.append(f"Fim de main\n{final or 'Nenhuma variável local visível.'}")
    for line, recent in sorted(snapshots.items()):
        for index, rendered in enumerate(reversed(recent)):
            when = "última passagem" if index == 0 else "passagem anterior"
            sections.append(f"Fim do bloco · linha {line} · {when}\n{rendered}")
    if not timed_out and final is None:
        sections.append(f"O programa não chegou ao retorno de main.\n\n{diagnostics(log)}")
    return "\n\n".join(sections)


def judge(source, package, limit_ms, cancel, report, chosen=None, only_case=None):
    compiler = find_compiler()
    with TemporaryDirectory(prefix="queixo-") as temporary:
        folder = Path(temporary)
        local_source = folder / "solucao.cpp"
        local_zip = folder / "testes.zip"
        executable = folder / "solucao.exe"
        log = folder / "mensagens.txt"
        report("progress", "Preparando arquivos…")
        with source.open("rb") as stream:
            copy_stream(stream, local_source, cancel)
        is_folder = package.is_dir()
        if not is_folder:
            with package.open("rb") as stream:
                copy_stream(stream, local_zip, cancel)

        with (nullcontext() if is_folder else ZipFile(local_zip)) as archive:
            members = folder_members(package) if is_folder else zip_members(archive)
            cases = problem_cases(collect_problems(members, package), source, chosen)
            indexed_cases = list(enumerate(cases, 1))
            if only_case is not None:
                indexed_cases = [(index, case) for index, case in indexed_cases if case[0] == only_case]
                if not indexed_cases:
                    raise JudgingError(f"O arquivo de teste {only_case} não está mais no pacote.")
            test_count = len(indexed_cases)
            open_test = archive.open if archive else lambda file: file.open("rb")
            report("progress", "Compilando C++…")
            with log.open("wb") as messages:
                code, _ = run_process(
                    [compiler, "-O2", "-static", "-iquote", str(source.parent),
                     str(local_source), "-o", str(executable)],
                    cancel, folder=folder, stdin=subprocess.DEVNULL,
                    stdout=messages, stderr=subprocess.STDOUT,
                )
            if code:
                return "Compilation Error", diagnostics(log), False

            test_input = folder / "entrada"
            expected_output = folder / "esperado"
            actual_output = folder / "obtido"
            passed = 0
            slowest_seconds = -1.0
            for number, (index, (name, input_member, output_member)) in enumerate(indexed_cases, 1):
                report("progress", f"Teste {number}/{test_count} · {name}")
                with open_test(input_member) as stream:
                    copy_stream(stream, test_input, cancel)
                with open_test(output_member) as stream:
                    copy_stream(stream, expected_output, cancel)
                details = ""
                error_line = None
                with test_input.open("rb") as stdin, actual_output.open("wb") as stdout, log.open("wb") as stderr:
                    report("case_started", name)
                    code, elapsed = run_process(
                        [str(executable)], cancel, folder=folder,
                        stdin=stdin, stdout=stdout, stderr=stderr,
                    )
                if limit_ms is not None and elapsed * 1000 > limit_ms:
                    report("timeout", (elapsed, limit_ms))
                if code:
                    status = code & 0xFFFFFFFF
                    memory_errors = {
                        0xC0000005: "Violação de acesso à memória.",
                        0xC00000FD: "Estouro de pilha.",
                        0xC0000374: "Corrupção de memória no heap.",
                        0xC0000409: "O Windows encerrou o programa por uma falha de segurança, possivelmente corrupção de memória.",
                    }
                    reason = memory_errors.get(status) if os.name == "nt" else None
                    verdict = "Erro de memória" if reason else "Runtime Error"
                    explanation = reason or "O programa encerrou com erro durante a execução."
                    details = (
                        f"{explanation}\nCódigo de saída 0x{status:08X} ({code}).\n"
                        "A saída pode estar incompleta ou vazia porque o programa encerrou antes de gravá-la."
                    )
                    messages = diagnostics(log)
                    if messages:
                        details += f"\n\n{messages}"
                    report("runtime_error", explanation)
                else:
                    with actual_output.open("rb") as actual, expected_output.open("rb") as expected:
                        error_line, details = first_output_error(actual, expected, cancel)
                    verdict = "YES" if error_line is None else "Wrong Answer"
                expected = TestFile.capture(expected_output, cancel)
                result = TestResult(
                    f"Teste #{index} · {name}", verdict,
                    TestFile.capture(test_input, cancel),
                    expected if verdict == "YES" else TestFile.capture(actual_output, cancel),
                    expected, error_line, details, single_input=len(cases) == 1,
                )
                report("elapsed", elapsed)
                report("result", result)
                if elapsed > slowest_seconds:
                    slowest_seconds = elapsed
                    report("slowest", (index, elapsed, result))
                if error_line is not None:
                    report("line_error", True)
                if only_case is not None:
                    report("progress", "Depurando o último arquivo…")
                    values = inspect_last_input(compiler, local_source, source.parent, folder, cancel, error_line)
                    report("debug", (result.name, values))
                if verdict != "YES":
                    break
                passed += 1
            return f"{passed}/{test_count} testes passaram", "", passed == test_count


class WindowsDrop:
    """Accept files from Explorer on a Tk widget using WM_DROPFILES."""

    MESSAGE = 0x0233

    def __init__(self, widget, on_drop):
        self.widget = widget
        self.on_drop = on_drop
        self.pending = deque()
        self.hwnd = widget.winfo_id()
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        user = ctypes.WinDLL("user32", use_last_error=True)

        pointer = ctypes.c_ssize_t
        self.callback_type = ctypes.WINFUNCTYPE(
            pointer, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )
        self.set_window_proc = getattr(
            user, "SetWindowLongPtrW" if ctypes.sizeof(pointer) == 8 else "SetWindowLongW"
        )
        self.set_window_proc.argtypes = (wintypes.HWND, ctypes.c_int, pointer)
        self.set_window_proc.restype = pointer
        self.call_window_proc = user.CallWindowProcW
        self.call_window_proc.argtypes = (
            ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )
        self.call_window_proc.restype = pointer

        self.shell.DragAcceptFiles.argtypes = (wintypes.HWND, wintypes.BOOL)
        self.shell.DragAcceptFiles.restype = None
        self.shell.DragQueryFileW.argtypes = (
            wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT
        )
        self.shell.DragQueryFileW.restype = wintypes.UINT
        self.shell.DragFinish.argtypes = (wintypes.HANDLE,)
        self.shell.DragFinish.restype = None

        self.callback = self.callback_type(self.window_proc)
        self.previous = self.set_window_proc(
            self.hwnd, -4, ctypes.cast(self.callback, ctypes.c_void_p).value
        )
        if not self.previous:
            raise ctypes.WinError(ctypes.get_last_error())
        self.shell.DragAcceptFiles(self.hwnd, True)
        self.poll_id = self.widget.after(50, self.deliver_pending)

    def window_proc(self, hwnd, message, wparam, lparam):
        if message != self.MESSAGE:
            return self.call_window_proc(self.previous, hwnd, message, wparam, lparam)

        try:
            query = self.shell.DragQueryFileW
            paths = []
            for index in range(query(wparam, 0xFFFFFFFF, None, 0)):
                buffer = ctypes.create_unicode_buffer(query(wparam, index, None, 0) + 1)
                query(wparam, index, buffer, len(buffer))
                paths.append(Path(buffer.value))
            self.pending.append(paths)
        finally:
            self.shell.DragFinish(wparam)
        return 0

    def deliver_pending(self):
        self.poll_id = self.widget.after(50, self.deliver_pending)
        while self.pending:
            self.on_drop(self.pending.popleft())

    def close(self):
        self.widget.after_cancel(self.poll_id)
        self.shell.DragAcceptFiles(self.hwnd, False)
        self.set_window_proc(self.hwnd, -4, self.previous)


def label(parent, text, *, color=LIGHT, size=11, bold=False, background=BG):
    return tk.Label(
        parent, text=text, fg=color, bg=background, anchor="w",
        font=(MONO, size, "bold" if bold else "normal"),
    )


def button(parent, text, command, *, foreground=SAND, background=PANEL):
    return tk.Button(
        parent, text=text, command=command, font=(MONO, 10, "bold"),
        fg=foreground, bg=background, activeforeground=BG, activebackground=PINK,
        disabledforeground=MUTED, relief="flat", borderwidth=0,
        highlightthickness=1, highlightbackground=EDGE, highlightcolor=PINK,
        padx=12, pady=7, cursor="hand2",
    )


def configure_scrollbars(window):
    style = ttk.Style(window)
    style.theme_use("clam")
    for scrollbar_style in (SCROLLBAR_STYLE, HORIZONTAL_SCROLLBAR_STYLE):
        style.configure(
            scrollbar_style, background=EDGE, troughcolor=TERMINAL, bordercolor=BG,
            lightcolor=EDGE, darkcolor=EDGE, arrowcolor=SAND, arrowsize=11,
        )
        style.map(
            scrollbar_style, background=[("pressed", BUTTON_PINK), ("active", PINK)],
            arrowcolor=[("pressed", LIGHT), ("active", BG)],
        )


class TerminalResults(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=TERMINAL, highlightthickness=1, highlightbackground=EDGE)
        self.rows = []
        self.columns = []
        self.follow_end = True
        self.rowconfigure(1, weight=1)
        for index, heading in enumerate(("ENTRADA", "SAÍDA", "RESULTADO")):
            self.columnconfigure(index, weight=int(index < 2), uniform="data" if index < 2 else "")
            label(self, heading, color=PINK, size=10, bold=True, background=PANEL).grid(
                row=0, column=index, sticky="ew", padx=(1, 0), ipady=5
            )
            column = tk.Listbox(
                self, bg=TERMINAL, fg=SAND, font=(MONO, 10, "bold" if index == 2 else "normal"),
                width=24 if index == 2 else 1, height=7, relief="flat",
                highlightthickness=1, highlightbackground=EDGE, highlightcolor=PINK,
                selectbackground=EDGE, selectforeground=LIGHT, exportselection=False,
                activestyle="none", cursor="hand2",
            )
            column.grid(row=1, column=index, sticky="nsew")
            column.bind("<<ListboxSelect>>", self.sync_selection)
            column.bind("<ButtonRelease-1>", self.open_clicked)
            column.bind("<Return>", self.open_selected)
            column.bind("<MouseWheel>", self.scroll_wheel)
            for key, step in (("Up", -1), ("Down", 1), ("Prior", -7), ("Next", 7)):
                column.bind(f"<{key}>", lambda event, delta=step: self.move_selection(event, delta))
            self.columns.append(column)
        scroll = ttk.Scrollbar(self, style=SCROLLBAR_STYLE, command=self.scroll)
        scroll.grid(row=1, column=3, sticky="ns")
        self.columns[0].configure(yscrollcommand=scroll.set)
        self.columns[0].bind("<Configure>", lambda event: self.follow_latest())

    def follow_latest(self):
        if self.follow_end:
            for column in self.columns:
                column.see("end")

    def scroll(self, *args):
        for column in self.columns:
            column.yview(*args)
        self.follow_end = self.columns[0].yview()[1] >= 1

    def scroll_wheel(self, event):
        self.scroll("scroll", -max(1, abs(event.delta) // 120) * (1 if event.delta > 0 else -1), "units")
        return "break"

    def sync_selection(self, event):
        selected = event.widget.curselection()
        if selected:
            index = selected[0]
            for column in self.columns:
                if column.curselection() != (index,):
                    column.selection_clear(0, "end")
                    column.selection_set(index)
                column.see(index)
            self.follow_end = self.columns[0].yview()[1] >= 1

    def move_selection(self, event, delta):
        selected = event.widget.curselection()
        if self.rows:
            index = min(len(self.rows) - 1, max(0, (selected[0] if selected else 0) + delta))
            event.widget.selection_clear(0, "end")
            event.widget.selection_set(index)
            self.sync_selection(event)
        return "break"

    def clear(self):
        self.rows.clear()
        self.follow_end = True
        for column in self.columns:
            column.delete(0, "end")

    def add_result(self, result):
        index = len(self.rows)
        self.rows.append(result)
        test_input = f"{result.name}  >  {result.input_file.preview}" if result.input_file else result.name
        output = result.output_file.preview if result.output_file else result.details.split("\n", 1)[0]
        if not output and result.verdict in ("Erro de memória", "Runtime Error"):
            output = result.details.split("\n", 1)[0]
        for column, text in zip(self.columns, (test_input, output, result.result_text)):
            column.insert("end", " " + text.expandtabs(4))
        color = TERMINAL_GREEN if result.verdict == "YES" else TERMINAL_RED
        self.columns[-1].itemconfigure(index, foreground=color, selectforeground=color)
        self.follow_latest()

    def open_clicked(self, event):
        column = event.widget
        index = column.nearest(event.y)
        bounds = column.bbox(index) if self.rows else None
        if bounds and bounds[1] <= event.y < bounds[1] + bounds[3]:
            self.show_details(self.rows[index])

    def open_selected(self, event):
        selected = event.widget.curselection()
        if selected:
            self.show_details(self.rows[selected[0]])

    def show_details(self, result, *, compare=True):
        if compare and result.single_input and result.output_file is not None and result.expected_file is not None:
            self.show_output_comparison(result)
            return
        window = tk.Toplevel(self)
        window.title(f"QUEIXO — {result.name}")
        window.configure(bg=BG)
        window.geometry("690x495")
        window.transient(self.winfo_toplevel())
        color = TERMINAL_GREEN if result.verdict == "YES" else TERMINAL_RED
        label(window, f"{result.name}   {result.result_text}", color=color, bold=True).pack(
            fill="x", padx=16, pady=12
        )
        content = tk.Frame(window, bg=BG)
        content.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        panel = tk.Text(
            content, bg=TERMINAL, fg=LIGHT, font=(MONO, 10), relief="flat", padx=12, pady=10,
        )
        scroll = ttk.Scrollbar(content, style=SCROLLBAR_STYLE, command=panel.yview)
        scroll.pack(side="right", fill="y")
        panel.configure(yscrollcommand=scroll.set)
        panel.pack(side="left", fill="both", expand=True)
        panel.tag_configure("heading", foreground=PINK)
        files = [("Entrada", result.input_file), ("Saída do programa", result.output_file),
                 ("Saída esperada", result.expected_file)]
        files = [(title, file) for title, file in files if file is not None]
        if sum(file.size for _, file in files) > DETAIL_PAGE_SIZE:
            self.show_paged_details(window, content, panel, files, result.details)
            return
        for title, file in files:
            panel.insert("end", title.upper() + "\n", "heading")
            panel.insert("end", (file.text() or "∅") + "\n\n")
        if result.details:
            panel.insert("end", "MENSAGENS\n", "heading")
            panel.insert("end", result.details)
        panel.configure(state="disabled")

    def show_output_comparison(self, result):
        window = tk.Toplevel(self)
        window.title(f"QUEIXO — Comparação · {result.name}")
        window.configure(bg=BG)
        window.geometry("1140x580")
        window.minsize(730, 360)
        window.transient(self.winfo_toplevel())
        window.bind("<Escape>", lambda _event: window.destroy())

        header = tk.Frame(window, bg=BG)
        header.pack(fill="x", padx=16, pady=(12, 8))
        color = TERMINAL_GREEN if result.verdict == "YES" else TERMINAL_RED
        label(header, f"{result.name}   {result.result_text}", color=color, bold=True).pack(side="left")
        button(header, "Detalhes", lambda: self.show_details(result, compare=False)).pack(side="right")
        if result.details:
            label(window, result.details.splitlines()[0], color=PINK, size=10).pack(
                fill="x", padx=16, pady=(0, 8),
            )

        content = tk.Frame(window, bg=BG)
        content.pack(fill="both", expand=True, padx=16)
        content.columnconfigure((0, 1, 2), weight=1, uniform="files")
        content.rowconfigure(0, weight=1)
        panels = []
        for column, heading in enumerate(("Entrada", "Saída do programa", "Saída esperada")):
            frame = tk.Frame(content, bg=EDGE, padx=1, pady=1)
            frame.grid(row=0, column=column, sticky="nsew", padx=(0, 5))
            label(frame, heading, color=PINK, bold=True, size=10, background=PANEL).pack(fill="x", ipady=5)
            panel = tk.Text(frame, bg=TERMINAL, fg=LIGHT, font=(MONO, 10), wrap="none",
                            width=1, relief="flat", padx=8, pady=8, highlightthickness=0)
            panel.configure(state="disabled")
            horizontal = ttk.Scrollbar(frame, orient="horizontal", style=HORIZONTAL_SCROLLBAR_STYLE,
                                       command=panel.xview)
            panel.configure(xscrollcommand=horizontal.set)
            horizontal.pack(side="bottom", fill="x")
            if column == 0:
                input_scroll = ttk.Scrollbar(frame, style=SCROLLBAR_STYLE, command=panel.yview)
                input_scroll.pack(side="right", fill="y")
                panel.configure(yscrollcommand=input_scroll.set)
            else:
                panel.tag_configure("different", foreground=TERMINAL_RED, background="#2d121a")
            panel.pack(fill="both", expand=True)
            panels.append(panel)
        input_panel, *outputs = panels
        vertical = ttk.Scrollbar(content, style=SCROLLBAR_STYLE, command=outputs[0].yview)
        vertical.grid(row=0, column=3, sticky="ns")

        def scroll_together(origin, first, last):
            vertical.set(first, last)
            for panel in outputs:
                if panel is not origin and panel.yview()[0] != float(first):
                    panel.yview_moveto(first)

        for panel in outputs:
            panel.configure(yscrollcommand=lambda first, last, p=panel: scroll_together(p, first, last))

        navigation = tk.Frame(window, bg=BG)
        navigation.pack(fill="x", padx=16, pady=12)
        input_navigation = tk.Frame(navigation, bg=BG)
        input_navigation.pack(side="left")
        input_status = label(input_navigation, "Lendo entrada…", color=SAND, size=10)
        input_status.pack(side="left", padx=(0, 8))
        output_navigation = tk.Frame(navigation, bg=BG)
        output_navigation.pack(side="right")
        pages = label(output_navigation, "Comparando saídas…", color=SAND, size=10)
        pages.pack(side="left", padx=(0, 8))
        current_input_page = 0
        current_page = 0
        input_pages = None
        comparison = None

        def show_input_page(page):
            nonlocal current_input_page
            current_input_page = page
            width = len(str(max(1, input_pages.line_count)))
            lines = "".join(
                display_diff_line(number, data.replace(b"\r\n", b"\n"), width, False, limit=None)
                for number, data in input_pages.page(page)
            )
            input_panel.configure(state="normal")
            input_panel.delete("1.0", "end")
            input_panel.insert("1.0", lines or "∅")
            input_panel.configure(state="disabled")
            input_panel.yview_moveto(0)
            input_panel.xview_moveto(0)
            count = len(input_pages.offsets)
            input_status.configure(text=f"Entrada · página {page + 1} de {count}")
            previous_input.configure(state="normal" if page else "disabled")
            following_input.configure(state="normal" if page + 1 < count else "disabled")

        def show_page(page, focus=None):
            nonlocal current_page
            current_page = page
            start = page * DIFF_PAGE_LINES
            row_count = min(DIFF_PAGE_LINES, comparison.total - start)
            width = len(str(max(1, len(comparison.actual), len(comparison.expected))))
            lines = list(comparison.page(start, row_count))
            for panel_index, panel in enumerate(outputs):
                panel.configure(state="normal")
                panel.delete("1.0", "end")
                for left, actual, right, expected, different in lines:
                    number, data = (left, actual) if panel_index == 0 else (right, expected)
                    styles = ("different",) if different else ()
                    panel.insert("end", display_diff_line(number, data, width, different), styles)
                if not lines:
                    panel.insert("end", "∅")
                panel.configure(state="disabled")
                panel.yview_moveto(0)
                panel.xview_moveto(0)
            if focus is not None:
                outputs[0].see(f"{focus - start + 1}.0")
            page_count = max(1, (comparison.total + DIFF_PAGE_LINES - 1) // DIFF_PAGE_LINES)
            pages.configure(text=f"Saídas · página {current_page + 1} de {page_count}")
            previous.configure(state="normal" if page else "disabled")
            following.configure(state="normal" if page + 1 < page_count else "disabled")

        previous_input = button(input_navigation, "Anterior", lambda: show_input_page(current_input_page - 1))
        previous_input.configure(state="disabled")
        previous_input.pack(side="left", padx=(0, 5))
        following_input = button(input_navigation, "Próxima", lambda: show_input_page(current_input_page + 1))
        following_input.configure(state="disabled")
        following_input.pack(side="left")
        following = button(output_navigation, "Próxima", lambda: show_page(current_page + 1))
        following.configure(state="disabled")
        following.pack(side="right")
        previous = button(output_navigation, "Anterior", lambda: show_page(current_page - 1))
        previous.configure(state="disabled")
        previous.pack(side="right", padx=(0, 8))

        ready = Queue()

        def compare_outputs():
            try:
                ready.put((InputPages(result.input_file), OutputComparison(result.output_file, result.expected_file)))
            except (DecompressionError, MemoryError) as error:
                ready.put(error)

        def show_when_ready():
            nonlocal comparison, input_pages
            try:
                value = ready.get_nowait()
            except Empty:
                window.after(40, show_when_ready)
                return
            if isinstance(value, Exception):
                input_status.configure(text="Falha ao ler os arquivos.", fg=PINK)
                pages.configure(text="Falha ao comparar as saídas.", fg=PINK)
                return
            input_pages, comparison = value
            show_input_page(0)
            focus = comparison.first_difference
            show_page((focus or 0) // DIFF_PAGE_LINES, focus=focus)

        Thread(target=compare_outputs, daemon=True).start()
        window.after(40, show_when_ready)

    def show_paged_details(self, window, content, panel, files, details):
        sections = [(title, file.text) for title, file in files]
        if details:
            sections.append(("Mensagens", lambda: details))
        panel.configure(wrap="char")
        tabs = tk.Frame(window, bg=BG)
        tabs.pack(before=content, fill="x", padx=16, pady=(0, 8))
        navigation = tk.Frame(window, bg=BG)
        navigation.pack(fill="x", padx=16, pady=(0, 12))
        page_label = label(navigation, "", color=MUTED, size=10)
        page_label.pack(side="left")
        current_text = ""
        current_page = 0

        def show_page(index):
            nonlocal current_page
            page_count = max(1, (len(current_text) + DETAIL_PAGE_SIZE - 1) // DETAIL_PAGE_SIZE)
            current_page = max(0, min(index, page_count - 1))
            start = current_page * DETAIL_PAGE_SIZE
            panel.configure(state="normal")
            panel.delete("1.0", "end")
            panel.insert("1.0", current_text[start:start + DETAIL_PAGE_SIZE] or "∅")
            panel.configure(state="disabled")
            panel.yview_moveto(0)
            page_label.configure(text=f"Página {current_page + 1} de {page_count}")
            previous.configure(state="normal" if current_page else "disabled")
            following.configure(state="normal" if current_page + 1 < page_count else "disabled")

        def select_section(index):
            nonlocal current_text
            current_text = sections[index][1]()
            for number, tab in enumerate(section_buttons):
                tab.configure(bg=BUTTON_PINK if number == index else PANEL)
            show_page(0)

        following = button(navigation, "Próxima", lambda: show_page(current_page + 1))
        following.pack(side="right")
        previous = button(navigation, "Anterior", lambda: show_page(current_page - 1))
        previous.pack(side="right", padx=(0, 8))
        section_buttons = []
        for index, (title, _) in enumerate(sections):
            tab = button(tabs, title, lambda number=index: select_section(number))
            tab.pack(side="left", padx=(0, 6))
            section_buttons.append(tab)
        select_section(0)


class FileCard(tk.Frame):
    def __init__(self, parent, title, hint, icon, accept_file, clear_file):
        super().__init__(parent, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        self.hint = hint
        self.icon = icon
        self.accept_file = accept_file
        self.path = None
        self.caption = None

        label(self, title, size=14, bold=True, background=PANEL).pack(
            fill="x", padx=18, pady=(17, 10)
        )
        self.zone = tk.Canvas(self, height=142, bg=BG, highlightthickness=0, cursor="hand2")
        self.zone.pack(fill="both", expand=True, padx=18)
        self.zone.bind("<Configure>", self.draw_zone)
        self.zone.bind("<Button-1>", lambda event: self.choose())

        actions = tk.Frame(self, bg=PANEL)
        actions.pack(fill="x", padx=18, pady=(14, 17))
        button(actions, "Escolher arquivo", self.choose).pack(side="left")
        self.remove_button = button(actions, "Remover", clear_file)
        self.remove_button.configure(state="disabled")
        self.remove_button.pack(side="right")

    def draw_zone(self, event=None):
        width = self.zone.winfo_width()
        height = self.zone.winfo_height()
        middle = height / 2
        self.zone.delete("all")
        self.zone.create_rectangle(
            1, 1, width - 2, height - 2, outline=PINK if self.path else EDGE, dash=(4, 4)
        )
        self.zone.create_text(
            width / 2, middle - 33, text=self.icon, fill=PINK, font=(MONO, 20, "bold")
        )
        self.zone.create_text(
            width / 2, middle + 4, text=self.caption or (self.path.name if self.path else "Arraste aqui"),
            fill=LIGHT, font=(MONO, 11, "bold"), width=max(1, width - 26), justify="center",
        )
        self.zone.create_text(
            width / 2, middle + 37, text="Selecionado nesta sessão" if self.path else self.hint,
            fill=MUTED, font=(MONO, 9),
        )

    def choose(self):
        filename = filedialog.askopenfilename(parent=self, filetypes=self.filetypes)
        if filename:
            self.accept_file([Path(filename)])

    def set_path(self, path, caption=None):
        self.path = path
        self.caption = caption
        self.remove_button.configure(state="normal" if path else "disabled")
        self.draw_zone()


class ReturnCard(tk.Frame):
    def __init__(self, parent, open_slowest):
        super().__init__(parent, bg=PANEL, highlightthickness=1, highlightbackground=EDGE)
        label(self, "Retorno", size=14, bold=True, background=PANEL).pack(
            fill="x", padx=18, pady=(17, 10)
        )
        self.display = tk.Frame(self, bg=TERMINAL, highlightthickness=1, highlightbackground=EDGE)
        self.display.pack(fill="both", expand=True, padx=18, pady=(0, 9))
        self.display.pack_propagate(False)
        self.message = tk.Label(
            self.display, bg=TERMINAL, fg=SAND, font=(MONO, 10, "bold"), justify="center",
        )
        self.laughter = tk.Canvas(self.display, bg=TERMINAL, height=20, highlightthickness=0)
        self.ha = [
            self.laughter.create_text(0, 0, text="HA!", fill=PINK, font=(MONO, 9, "bold"))
            for _ in range(3)
        ]
        self.laugh_colors = tuple(
            tuple(channel // 257 for channel in self.winfo_rgb(color)) for color in (TERMINAL, PINK)
        )
        self.repeat_top = tk.Frame(self.display, bg=TERMINAL)
        self.repeat_bottom = tk.Frame(self.display, bg=TERMINAL)
        self.repeat_feedback = False
        self.repeat_frames = ()
        self.timeout_heading = tk.Label(
            self.display, text="Tempo excedido", bg=TERMINAL, fg=TERMINAL_RED, font=(MONO, 9, "bold"),
        )
        self.time = tk.Label(self.display, bg=TERMINAL, fg=MUTED, font=(MONO, 9))
        self.time.pack(fill="x", padx=8, pady=(3, 0))
        self.over_limit = tk.Label(
            self.display, bg=TERMINAL, fg=PINK, font=(MONO, 9), justify="center",
        )
        self.average_time = tk.Label(self.display, bg=TERMINAL, fg=MUTED, font=(MONO, 9))
        self.average_time.pack(fill="x", padx=8)
        self.slowest = tk.Button(
            self.display, command=open_slowest, bg=TERMINAL, fg=PINK, font=(MONO, 9, "underline"),
            activebackground=TERMINAL, activeforeground=LIGHT, borderwidth=0, padx=0, pady=0,
            highlightthickness=1, highlightbackground=TERMINAL, highlightcolor=PINK, cursor="hand2",
        )
        self.picture_space = tk.Frame(self.display, bg=TERMINAL)
        self.picture_space.pack(fill="both", expand=True)
        self.picture_space.pack_propagate(False)
        self.picture = tk.Label(self.picture_space, bg=TERMINAL, borderwidth=0)
        self.picture.pack(fill="both", expand=True)
        self.picture_space.bind("<Configure>", lambda event: self.show_failure_image())
        self.failure_image = None
        self.failure_preview = None
        self.failure_scale = None
        self.showing_failure = False
        self.display.bind("<Configure>", self.resize_message)
        self.frames = []
        self.timeout_frames = {}
        self.animation = None
        self.animate_message("aguardando envio", centered=True)

    def resize_message(self, event):
        width = max(1, event.width - 18)
        self.message.configure(wraplength=width)
        self.over_limit.configure(wraplength=width)
        self.slowest.configure(wraplength=width)
        if self.repeat_feedback:
            self.resize_repeat_picture()

    def stop_animation(self):
        if self.animation is not None:
            self.after_cancel(self.animation)
            self.animation = None

    def animate_message(self, text, *, centered=False):
        self.stop_animation()
        self.showing_failure = False
        if self.repeat_feedback:
            self.repeat_feedback = False
            self.repeat_top.pack_forget()
            self.repeat_bottom.pack_forget()
            self.picture_space.configure(height=0)
            self.picture_space.pack_configure(fill="both", expand=True)
            self.laughter.configure(height=20)
            for item in self.ha:
                self.laughter.itemconfigure(item, font=(MONO, 9, "bold"))
        self.laughter.pack_forget()
        self.over_limit.pack_forget()
        self.timeout_heading.pack_forget()
        self.slowest.pack_forget()
        self.picture.configure(image="")
        self.message.configure(fg=SAND, font=(MONO, 10, "bold"))
        self.time.pack(before=self.picture_space, fill="x", padx=8, pady=(3, 0))
        self.average_time.pack(before=self.picture_space, fill="x", padx=8)
        self.message.pack_forget()
        if centered:
            self.message.place(relx=0.5, rely=0.5, anchor="center")
            self.message.lift()
        else:
            self.message.place_forget()
            self.message.pack(before=self.time, fill="x", padx=8, pady=(5, 0))
        self.animate_dots(text)

    def animate_dots(self, text, index=0):
        self.message.configure(text=f"{text} {'.' * (index + 1)}")
        self.animation = self.after(480, self.animate_dots, text, (index + 1) % 3)

    @staticmethod
    def format_milliseconds(seconds):
        return f"{seconds * 1000:,.1f}".translate(str.maketrans(",.", ".,"))

    def set_time(self, seconds, *, timed_out=False):
        milliseconds = self.format_milliseconds(seconds)
        skull = " ☠" if timed_out else ""
        heading = "Execução mais lenta" if timed_out else "Execução total"
        self.time.configure(
            text=f"{heading}  {milliseconds} ms{skull}", fg=TERMINAL_RED if timed_out else MUTED,
        )

    def set_average_time(self, total_seconds, test_count):
        value = f"{self.format_milliseconds(total_seconds / test_count)} ms" if test_count else "—"
        self.average_time.configure(text=f"Média por teste  {value}")

    def set_slowest(self, number, seconds):
        milliseconds = self.format_milliseconds(seconds)
        self.slowest.configure(text=f"Teste Mais Lento #{number} · {milliseconds} ms")
        self.slowest.pack(before=self.picture_space, fill="x", padx=8)

    def show_timeout_time(self, seconds, limit_ms):
        self.set_time(seconds, timed_out=True)
        excess = max(0, (seconds * 1000 - limit_ms) / limit_ms * 100)
        percentage = f"{excess:.2f}".rstrip("0").rstrip(".").replace(".", ",")
        self.over_limit.configure(text=f"seu código está {percentage}% mais lento que o limite")
        self.over_limit.pack(before=self.average_time, fill="x", padx=8)

    def finish(self, success, *, timeout=None, line_error=False, failure_message=None, repeat_error=False):
        self.stop_animation()
        self.showing_failure = False
        self.picture.configure(image="")
        if success is None:
            self.message.configure(text="Execução cancelada.", fg=SAND)
        elif timeout is not None:
            self.message.configure(text="Não sabe otimizar o código", fg=PINK)
            self.message.pack_forget()
            self.message.pack(before=self.picture_space, side="bottom", fill="x", padx=8, pady=(0, 5))
            self.laughter.pack(before=self.picture_space, side="bottom", fill="x", padx=8)
            self.timeout_heading.pack(before=self.time, fill="x", padx=8, pady=(5, 0))
            self.show_timeout_time(*timeout)
            self.start_laughter()
        elif not success:
            if line_error:
                self.time.pack_forget()
                self.average_time.pack_forget()
                self.slowest.pack_forget()
            if line_error and repeat_error:
                self.show_repeat_feedback()
            else:
                self.message.configure(
                    text=failure_message or FAILURE_MESSAGE, fg=PINK, font=(MONO, 14, "bold"),
                )
                self.showing_failure = True
                self.show_failure_image()
        else:
            self.message.configure(text="Todos os testes passaram!", fg=TERMINAL_GREEN)
            if not self.frames:
                try:
                    self.frames = [
                        tk.PhotoImage(master=self, file=str(VICTORY_GIF), format=f"gif -index {index}").subsample(2)
                        for index in range(8)
                    ]
                except tk.TclError:
                    return
            self.animate_victory()

    def show_failure_image(self):
        if not self.showing_failure:
            return
        if self.failure_image is None:
            try:
                self.failure_image = tk.PhotoImage(master=self, file=str(FAILURE_IMAGE))
            except tk.TclError:
                return
        width = min(280, self.picture_space.winfo_width())
        height = min(280, self.picture_space.winfo_height())
        if min(width, height) < 2:
            return
        original = self.failure_image
        scale = max((original.width() + width - 1) // width,
                    (original.height() + height - 1) // height)
        if scale != self.failure_scale:
            self.failure_preview = original.subsample(scale)
            self.failure_scale = scale
        self.picture.configure(image=self.failure_preview)

    def animate_victory(self, index=0):
        self.picture.configure(image=self.frames[index])
        self.animation = self.after(80, self.animate_victory, (index + 1) % len(self.frames))

    def prepare_timeout_frames(self):
        if self.timeout_frames:
            return
        try:
            originals = [
                tk.PhotoImage(master=self, file=str(TIMEOUT_GIF), format=f"gif -index {index}")
                for index in range(16)
            ]
            self.timeout_frames = {
                scale: [frame.subsample(scale) for frame in originals] for scale in (2, 3, 4, 5, 6, 8, 10, 12)
            }
        except tk.TclError:
            pass

    def start_laughter(self):
        self.prepare_timeout_frames()
        if self.repeat_feedback:
            self.resize_repeat_picture()
        self.animate_timeout(monotonic())

    def show_repeat_feedback(self):
        self.repeat_feedback = True
        self.message.configure(text="Não está conseguindo?", fg=PINK, font=(MONO, 16, "bold"))
        self.repeat_top.pack(before=self.message, expand=True)
        self.message.pack_configure(pady=(0, 9))
        self.picture_space.pack_configure(fill="x", expand=False)
        self.laughter.configure(height=27)
        for item in self.ha:
            self.laughter.itemconfigure(item, font=(MONO, 11, "bold"))
        self.laughter.pack(after=self.picture_space, fill="x", padx=8, pady=(5, 0))
        self.repeat_bottom.pack(expand=True)
        self.start_laughter()

    def resize_repeat_picture(self):
        if not self.timeout_frames:
            return
        width = self.display.winfo_width() - 20
        height = self.display.winfo_height() - self.message.winfo_reqheight() - self.laughter.winfo_reqheight() - 26
        self.repeat_frames = next(
            (frames for frames in self.timeout_frames.values()
             if frames[0].width() <= width and frames[0].height() <= height),
            self.timeout_frames[12],
        )
        self.picture_space.configure(height=self.repeat_frames[0].height())

    def animate_timeout(self, started):
        elapsed = monotonic() - started
        phase = min(1.0, max(0.0, (cos(tau * elapsed / 3.4) + 0.65) / 1.3))
        alpha = phase * phase * (3 - 2 * phase)
        center = self.laughter.winfo_width() / 2
        middle_y = self.laughter.winfo_height() / 2
        spacing = 46 if self.repeat_feedback else 40
        for index, item in enumerate(self.ha):
            x = center + (index - (1 + alpha) / 2) * spacing + 1.2 * sin(tau * elapsed * 2 + index)
            y = middle_y + 1.0 * sin(tau * elapsed * 2.4 + index)
            self.laughter.coords(item, x, y)
        background, pink = self.laugh_colors
        shade = tuple(round(low + (high - low) * alpha) for low, high in zip(background, pink))
        self.laughter.itemconfigure(self.ha[-1], fill="#%02x%02x%02x" % shade)
        if self.timeout_frames:
            available = self.picture.winfo_height()
            frames = self.repeat_frames if self.repeat_feedback else next(
                (frames for scale, frames in self.timeout_frames.items()
                 if scale >= 4 and frames[0].height() <= available),
                self.timeout_frames[12],
            )
            self.picture.configure(image=frames[int(elapsed / 0.065) % len(frames)])
        self.animation = self.after(30, self.animate_timeout, started)


class CatalogPanel(tk.Frame):
    MENU = {
        "dificuldade": ("Questões por dificuldade", "Dificuldade"),
        "ano": ("Questões por ano", "Ano"),
        "assunto": ("Questões por assunto", "Assunto"),
    }

    def __init__(self, parent, app):
        super().__init__(parent, bg=PANEL, highlightthickness=1, highlightbackground=PINK, highlightcolor=PINK)
        self.app = app
        self.catalog = Catalog(app.last_run_file.parent)
        try:
            self.solved = self.catalog.solved_questions()
        except (OSError, sqlite3.Error):
            self.solved = set()
        self.path = None
        self.caption = None
        self.in_competition = False
        self.category = None
        self.group = None
        self.entries = []
        self.search_visible = False
        self.searching = False
        self.question_rows = False
        self.last_question_click = None
        self.content_width = 1
        self.has_progress_column = False
        self.progress_cells = {}
        self.progress_bars = {}
        self.redraw_id = None
        self.busy = False
        self.download_cancel = Event()
        self.pending = Queue()
        self.poll_id = None

        label(self, "Escolha a Questão", size=14, bold=True, background=PANEL).pack(
            fill="x", padx=18, pady=(17, 10),
        )
        self.toolbar = tk.Frame(self, bg=PANEL)
        self.toolbar.pack(fill="x", padx=18, pady=(0, 6))
        self.toolbar.columnconfigure(0, weight=1)
        self.location = label(self.toolbar, "Catálogo", color=PINK, size=9, background=PANEL)
        self.location.grid(row=0, column=0, sticky="ew")
        self.search_query = tk.StringVar(self)
        self.search_field = tk.Entry(
            self.toolbar, textvariable=self.search_query, width=20, font=(MONO, 10),
            bg=TERMINAL, fg="#ffffff", insertbackground="#ffffff", relief="flat",
            highlightthickness=1, highlightbackground=PINK, highlightcolor=PINK,
        )
        self.search_field.grid(row=0, column=1, sticky="e", ipady=3, padx=(6, 0))
        self.search_field.grid_remove()
        self.search_icon = tk.Canvas(
            self.toolbar, width=22, height=22, bg=PANEL, highlightthickness=1,
            highlightbackground=PANEL, highlightcolor=PINK, cursor="hand2", takefocus=True,
        )
        self.search_icon.create_oval(4, 4, 14, 14, outline=PINK, width=2)
        self.search_icon.create_line(13, 13, 19, 19, fill=PINK, width=2, capstyle="round")
        self.search_icon.grid(row=0, column=1, sticky="e")
        self.search_icon.bind("<Button-1>", self.open_search)
        self.search_icon.bind("<Return>", self.open_search)
        self.search_icon.bind("<space>", self.open_search)
        self.search_field.bind("<Escape>", self.close_search)
        self.search_field.bind("<Return>", lambda event: self.activate() if self.searching else None)
        self.toolbar.bind("<Configure>", self.resize_toolbar)

        pane = self.pane = tk.Frame(self, bg=BG, highlightthickness=1, highlightbackground=PINK, highlightcolor=PINK)
        pane.pack(fill="both", expand=True, padx=18)
        pane.grid_propagate(False)
        pane.columnconfigure(0, weight=1)
        pane.rowconfigure(0, weight=1)
        style = ttk.Style(self)
        self.row_height = 25
        style.configure("Catalog.Treeview", background=TERMINAL, fieldbackground=TERMINAL,
                        foreground=LIGHT, rowheight=self.row_height, font=(MONO, 10), borderwidth=0,
                        bordercolor=PINK, lightcolor=PINK, darkcolor=PINK, focuscolor=PINK, padding=0)
        style.map("Catalog.Treeview", background=[("selected", EDGE)], foreground=[("selected", LIGHT)])
        self.row_font = tkfont.Font(self, family=MONO, size=10)
        self.rows = ttk.Treeview(pane, columns=("barra", "progresso"), show="tree", selectmode="browse", height=7,
                                 style="Catalog.Treeview", cursor="hand2")
        self.rows.column("#0", minwidth=1, width=1, stretch=False)
        progress_width = self.row_font.measure("255/255  ") + 12
        self.rows.column("barra", width=max(76, self.row_font.measure("100%") + 28), stretch=False)
        self.rows.column("progresso", width=progress_width, stretch=False, anchor="e")
        self.blank_icon = tk.PhotoImage(master=self, width=15, height=15)
        self.check_icon = tk.PhotoImage(master=self, width=15, height=15)
        for x, y in ((2, 7), (3, 8), (4, 9), (5, 10), (6, 9), (7, 8), (8, 7),
                     (9, 6), (10, 5), (11, 4), (12, 3)):
            self.check_icon.put(PINK, to=(x, y, x + 2, y + 2))
        self.yscroll = ttk.Scrollbar(pane, style=SCROLLBAR_STYLE, command=self.rows.yview)
        self.xscroll = ttk.Scrollbar(pane, orient="horizontal", style=HORIZONTAL_SCROLLBAR_STYLE,
                                     command=self.rows.xview)
        self.rows.configure(
            yscrollcommand=lambda first, last: self.scrolled(self.yscroll, first, last),
            xscrollcommand=lambda first, last: self.scrolled(self.xscroll, first, last),
        )
        self.xscroll.grid(row=1, column=0, sticky="ew")
        self.yscroll.grid(row=0, column=1, sticky="ns")
        self.xscroll.grid_remove()
        self.yscroll.grid_remove()
        self.rows.grid(row=0, column=0, sticky="nsew")
        pane.bind("<Configure>", self.adjust_scrollbars)
        self.rows.bind("<<TreeviewSelect>>", self.selection_changed)
        self.rows.bind("<Configure>", self.size_rows)
        self.rows.bind("<ButtonRelease-1>", self.open_menu_item)
        self.rows.bind("<Double-Button-1>", self.open_question_item)
        self.rows.bind("<Return>", self.activate)
        self.rows.bind("<Escape>", self.close_search)

        self.metadata = label(self, "", color=MUTED, size=9, background=PANEL)
        self.metadata.pack(fill="x", padx=18, pady=(5, 0))
        actions = tk.Frame(self, bg=PANEL)
        actions.pack(fill="x", padx=18, pady=(8, 0))
        self.back_button = button(actions, "Voltar", self.back)
        self.back_button.pack(side="left")
        self.open_button = button(actions, "Abrir", self.activate, foreground=LIGHT, background=BUTTON_PINK)
        self.open_button.pack(side="right")
        self.message = label(self, "", color=SAND, size=9, background=PANEL)
        self.message.pack(fill="x", padx=18, pady=(7, 11))
        self.bind("<Configure>", self.resize_message)
        self.search_query.trace_add("write", lambda *_: self.refresh())
        self.refresh()

    def resize_toolbar(self, event=None):
        reserved = self.search_field.winfo_reqwidth() + 6 if self.search_visible else self.search_icon.winfo_reqwidth()
        self.location.configure(wraplength=max(25, self.toolbar.winfo_width() - reserved), justify="left")

    def resize_message(self, event):
        width = max(1, event.width - 38)
        self.message.configure(wraplength=width, justify="left")
        self.metadata.configure(wraplength=width, justify="left")

    def open_search(self, event=None):
        self.search_visible = True
        self.search_icon.grid_remove()
        self.search_field.grid()
        self.resize_toolbar()
        self.selection_changed()
        self.search_field.focus_set()
        return "break"

    def close_search(self, event=None):
        if not self.search_visible:
            return
        self.search_visible = False
        self.search_field.grid_remove()
        self.search_icon.grid()
        if self.search_query.get():
            self.search_query.set("")
        self.resize_toolbar()
        self.selection_changed()
        self.search_icon.focus_set()
        return "break"

    def size_rows(self, event=None):
        width = event.width if event is not None else self.rows.winfo_width()
        desired = max(self.content_width, width - self.progress_width())
        if self.rows.column("#0", "width") != desired:
            self.rows.column("#0", width=desired)
        self.schedule_progress_redraw()

    def progress_width(self):
        if not self.has_progress_column:
            return 0
        return sum(self.rows.column(column, "width") for column in ("barra", "progresso"))

    def adjust_scrollbars(self, event=None):
        width = self.pane.winfo_width() - 2
        height = self.pane.winfo_height() - 2
        if min(width, height) <= 0:
            return
        required_width = self.content_width + self.progress_width()
        required_height = len(self.entries) * self.row_height
        horizontal = required_width > width
        vertical = required_height > height - (self.xscroll.winfo_reqheight() if horizontal else 0)
        if vertical:
            horizontal = required_width > width - self.yscroll.winfo_reqwidth()
        for bar, visible in ((self.xscroll, horizontal), (self.yscroll, vertical)):
            if visible:
                bar.grid()
            else:
                bar.grid_remove()
        self.schedule_progress_redraw()

    def scrolled(self, bar, first, last):
        bar.set(first, last)
        self.schedule_progress_redraw()

    def schedule_progress_redraw(self):
        if self.redraw_id is None and (self.progress_cells or self.progress_bars):
            self.redraw_id = self.after_idle(self.draw_progress_bars)

    def draw_progress_bars(self):
        self.redraw_id = None
        selected = self.rows.selection()
        for bar in self.progress_bars.values():
            bar.place_forget()
        for iid, (done, total) in self.progress_cells.items():
            bounds = self.rows.bbox(iid, "barra")
            if not bounds:
                continue
            x, y, width, height = bounds
            bar = self.progress_bars.get(iid)
            if bar is None:
                bar = self.progress_bars[iid] = tk.Canvas(self.rows, borderwidth=0,
                                                        highlightthickness=0, cursor="hand2")
                bar.bind("<Button-1>", lambda _event, item=iid: self.activate_item(item))
                bar.bind("<MouseWheel>", lambda event: self.rows.event_generate("<MouseWheel>", delta=event.delta))
            bar_width = max(1, width - 10)
            bar_height = min(16, height)
            ratio = done / total if total else 0
            bar.configure(bg=EDGE if iid in selected else TERMINAL)
            bar.delete("all")
            filled = max(1, round(bar_width * ratio)) if done else 0
            if filled:
                bar.create_rectangle(0, 0, filled, bar_height, fill=PINK, outline="")
            percent = f"{ratio * 100:.1f}".removesuffix(".0").replace(".", ",")
            bar.create_text(bar_width / 2, bar_height / 2, text=f"{percent}%", fill=LIGHT, font=(MONO, 8, "bold"))
            bar.place(x=x + 5, y=y + (height - bar_height) // 2, width=bar_width, height=bar_height)

    def question_icon(self, code):
        return self.check_icon if code in self.solved else self.blank_icon

    def refresh(self, *, keep_selection=False):
        breadcrumb = "Catálogo"
        counts = {}
        self.last_question_click = None
        query = self.search_query.get().strip()
        self.searching = bool(query)
        self.question_rows = self.searching or self.group is not None
        if self.searching:
            breadcrumb = "Resultados da busca"
            entries = [(f"{row['codigo']} · {row['titulo']}", row) for row in self.catalog.search(query)]
        elif not self.in_competition:
            entries = [("ICPC 1° Fase", None)]
            counts = self.catalog.progress(self.solved)
        elif self.category is None:
            breadcrumb = "ICPC 1° Fase"
            entries = [(caption, key) for key, (caption, _) in self.MENU.items()]
        elif self.group is None:
            breadcrumb = self.MENU[self.category][1]
            options = self.catalog.options(self.category)
            if self.category == "dificuldade":
                entries = [(f"{index} · {value}", value) for index, value in enumerate(options, 1)]
            else:
                entries = [(value, value) for value in options]
            counts = self.catalog.progress(self.solved, self.category)
        else:
            breadcrumb = f"{self.MENU[self.category][1]} · {self.group}"
            entries = [(f"{row['codigo']} · {row['titulo']}", row)
                       for row in self.catalog.search(**{self.category: self.group})]
        self.entries = entries
        self.has_progress_column = bool(counts)
        self.content_width = max((self.row_font.measure(caption) for caption, _ in entries), default=0) + 42
        self.rows.configure(displaycolumns=("barra", "progresso") if self.has_progress_column else ())
        self.location.configure(text=breadcrumb)
        old_selection = self.rows.selection() if keep_selection else ()
        old_y = self.rows.yview()[0] if keep_selection else 0
        self.rows.delete(*self.rows.get_children())
        self.progress_cells.clear()
        for index, (caption, value) in enumerate(entries):
            iid = str(index)
            image = self.question_icon(value["codigo"]) if self.question_rows else ""
            progress = ""
            if self.has_progress_column:
                solved, total = counts.get(value, (0, 0))
                progress = f"{solved}/{total}  "
                self.progress_cells[iid] = (solved, total)
            self.rows.insert("", "end", iid=iid, text=caption, image=image, values=("", progress))
        self.adjust_scrollbars()
        self.size_rows()
        self.rows.yview_moveto(old_y)
        self.rows.xview_moveto(0)
        if entries:
            item = old_selection[0] if old_selection and self.rows.exists(old_selection[0]) else "0"
            self.rows.selection_set(item)
            self.rows.focus(item)
        self.selection_changed()

    def selection_changed(self, event=None):
        selected = self.rows.selection()
        description = ""
        if self.question_rows and selected:
            question = self.entries[int(selected[0])][1]
            description = f"{question['dificuldade']} · {question['assunto']}"
        elif self.searching:
            description = "Nenhuma questão encontrada."
        self.metadata.configure(text=description)
        self.open_button.configure(text="Fazer questão" if self.question_rows else "Abrir",
                                   state="normal" if selected and not self.busy else "disabled")
        self.back_button.configure(text="Cancelar" if self.busy else "Voltar",
                                   state="normal" if self.busy or self.search_visible or self.in_competition else "disabled")
        self.schedule_progress_redraw()

    def back(self):
        if self.busy:
            self.download_cancel.set()
            self.show_message("Cancelando…")
            return
        if self.search_visible:
            self.close_search()
            return
        if self.group is not None:
            self.group = None
        elif self.category is not None:
            self.category = None
        else:
            self.in_competition = False
        self.refresh()

    def open_menu_item(self, event):
        row = self.rows.identify_row(event.y)
        if self.question_rows:
            self.last_question_click = row
        elif row:
            self.activate_item(row)

    def open_question_item(self, event):
        row = self.rows.identify_row(event.y)
        if self.question_rows and row and row == self.last_question_click:
            self.activate_item(row)
            return "break"

    def activate_item(self, row):
        self.rows.selection_set(row)
        self.activate()

    def activate(self, event=None):
        selected = self.rows.selection()
        if self.busy or not selected:
            return
        if self.app.running:
            self.show_message("Aguarde a execução dos testes.", error=True)
            return
        _, value = self.entries[int(selected[0])]
        if self.question_rows:
            self.start_question(value)
        elif not self.in_competition:
            self.in_competition = True
            self.refresh()
        elif self.category is None:
            self.category = value
            self.refresh()
        else:
            self.group = value
            self.refresh()

    def show_message(self, text, *, error=False):
        self.message.configure(text=text, fg=PINK if error else SAND)

    def set_path(self, path, caption=None):
        self.path = path
        self.caption = caption
        self.show_message(caption or "")

    def mark_solved(self, code):
        self.solved.add(code)
        if self.has_progress_column:
            self.refresh(keep_selection=True)
        elif self.question_rows:
            for index, (_, question) in enumerate(self.entries):
                if question["codigo"] == code:
                    self.rows.item(str(index), image=self.check_icon)
                    break
        self.catalog.record_solved(code)

    def start_question(self, question, *, on_ready=None):
        self.busy = True
        self.download_cancel.clear()
        self.selection_changed()
        self.app.update_status()
        code = question["codigo"]
        self.show_message(f"Carregando PDF e testes de {code}…")

        def prepare():
            try:
                pdf, tests = self.catalog.prepare(question, self.download_cancel)
                with ZipFile(tests) as archive:
                    groups = collect_problems(zip_members(archive), tests)
                if len(groups) != 1:
                    raise CatalogError("O ZIP precisa conter os testes de uma única questão.")
                problem_cases(groups, Path(code + ".cpp"))
                self.pending.put((pdf, tests, next(iter(groups))))
            except (CatalogError, JudgingError, OSError, sqlite3.Error, BadZipFile,
                    RuntimeError, ValueError, KeyError, HTTPException) as error:
                self.pending.put(error)

        def poll():
            try:
                result = self.pending.get_nowait()
            except Empty:
                self.poll_id = self.after(40, poll)
                return
            self.poll_id = None
            self.busy = False
            self.selection_changed()
            self.app.update_status()
            if self.download_cancel.is_set():
                self.show_message(self.caption or "Download cancelado.")
                return
            if isinstance(result, Exception):
                self.show_message(str(result), error=True)
                return
            pdf, tests, group = result
            if on_ready is not None:
                on_ready(tests, group)
                return
            self.app.set_test_package(tests, group, title=f"{code} · {question['titulo']}")
            try:
                os.startfile(pdf)
            except OSError:
                self.show_message(f"Testes selecionados. PDF salvo em {pdf}.", error=True)
                return
            self.app.show_status(f"{code} · Testes prontos.")

        Thread(target=prepare, daemon=True).start()
        self.poll_id = self.after(40, poll)

    def stop(self):
        self.download_cancel.set()
        if self.poll_id is not None:
            self.after_cancel(self.poll_id)
        if self.redraw_id is not None:
            self.after_cancel(self.redraw_id)


class Queixo(tk.Tk):
    def __init__(self):
        super().__init__()
        configure_scrollbars(self)
        self.title("QUEIXO")
        self.geometry("1200x900")
        if sys.platform == "win32":
            self.state("zoomed")
        self.minsize(900, 770)
        self.configure(bg=BG)
        self.events = Queue()
        self.cancel = Event()
        self.running = False
        self.closing = False
        self.chosen_problem = None
        self.last_run_file = last_run_path()
        self.last_run = LastRun.load(self.last_run_file)
        self.protocol("WM_DELETE_WINDOW", self.close)

        layout = tk.Frame(self, bg=BG)
        layout.pack(fill="both", expand=True, padx=30, pady=25)
        tk.Label(self, text="present day", font=CORNER_FONT, fg=PINK, bg=BG,
                 padx=0, pady=0, borderwidth=0).place(x=10, y=6, anchor="nw")
        tk.Label(self, text="present time", font=CORNER_FONT, fg=PINK, bg=BG,
                 padx=0, pady=0, borderwidth=0).place(relx=1, rely=1, x=-10, y=-6, anchor="se")

        header = tk.Frame(layout, bg=BG)
        header.pack(fill="x")
        label(header, "⌈ QUEIXO ⌋", color=PINK, size=30, bold=True).pack(anchor="w")
        label(header, "Juiz local da Maratona de Programação", color=SAND).pack(anchor="w")
        tk.Frame(layout, bg=EDGE, height=1).pack(fill="x", pady=(16, 19))

        cards = tk.Frame(layout, bg=BG)
        cards.pack(fill="both", expand=True)
        cards.columnconfigure((0, 1, 2), weight=1, uniform="cards")
        cards.rowconfigure(0, weight=1, minsize=355)
        self.code = FileCard(
            cards, "Código-fonte C++", ".cpp  .cc  .cxx", "</>",
            self.select_source, lambda: self.clear(self.code),
        )
        self.code.filetypes = [
            ("Código-fonte", " ".join("*" + extension for extension in SOURCE_TYPES))
        ]
        self.code.grid(row=0, column=1, sticky="nsew", padx=8)
        self.archive = CatalogPanel(cards, self)
        self.archive.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.feedback = ReturnCard(cards, self.open_slowest)
        self.feedback.grid(row=0, column=2, sticky="nsew", padx=(8, 0))
        self.elapsed_seconds = 0.0
        self.executed_tests = 0
        self.slowest_preview = None
        self.timeout = None
        self.line_error = False

        footer = tk.Frame(layout, bg=BG)
        footer.pack(fill="x", pady=(17, 0))
        limit_controls = tk.Frame(footer, bg=BG)
        limit_controls.pack(fill="x", pady=(0, 10))
        label(limit_controls, "Limite por teste", color=SAND, size=10).pack(side="left")
        self.last_time_limit_ms = DEFAULT_TIME_LIMIT_MS
        self.time_limit_enabled = tk.BooleanVar(value=True)
        self.time_limit_text = tk.StringVar(value=str(self.last_time_limit_ms))
        self.time_limit_entry = tk.Entry(
            limit_controls, textvariable=self.time_limit_text, width=8, justify="right",
            fg=LIGHT, bg=PANEL, insertbackground=LIGHT, font=(MONO, 10),
            disabledforeground=MUTED, disabledbackground=PANEL,
            relief="flat", highlightthickness=1, highlightbackground=EDGE,
            highlightcolor=PINK, validate="key",
            validatecommand=(self.register(self.valid_time_limit_input), "%P"),
        )
        self.time_limit_entry.pack(side="left", padx=(10, 5), ipady=3)
        self.time_limit_entry.bind("<FocusOut>", self.commit_time_limit)
        self.time_limit_entry.bind("<Return>", self.commit_time_limit)
        label(limit_controls, "ms", color=MUTED, size=10).pack(side="left")
        self.time_limit_toggle = tk.Checkbutton(
            limit_controls, text="Aplicar limite", variable=self.time_limit_enabled,
            command=self.toggle_time_limit, fg=SAND, bg=BG, selectcolor=PANEL,
            activeforeground=PINK, activebackground=BG, font=(MONO, 10),
            highlightthickness=1, highlightbackground=BG, highlightcolor=PINK,
        )
        self.time_limit_toggle.pack(side="left", padx=(14, 0))
        actions = tk.Frame(footer, bg=BG)
        actions.pack(fill="x", pady=(0, 10))
        repeat_actions = tk.Frame(actions, bg=BG)
        repeat_actions.pack(side="right")
        self.repeat_button = button(repeat_actions, "↻ Last Test", self.repeat_last)
        self.repeat_button.configure(state="normal" if self.last_run else "disabled")
        self.repeat_button.pack(fill="x")
        self.repeat_file_button = button(
            repeat_actions, "↻ Last Input", lambda: self.repeat_last(single_file=True),
        )
        self.repeat_file_button.configure(state="normal" if self.last_run and self.last_run.last_case else "disabled")
        self.repeat_file_button.pack(fill="x", pady=(5, 0))
        self.run_button = button(actions, "Rodar testes", self.start, foreground="#ffffff", background=BUTTON_PINK)
        self.run_button.configure(state="disabled", activeforeground="#ffffff", activebackground="#a1435d")
        self.run_button.pack(side="right", anchor="n", padx=(0, 8))
        self.cancel_button = button(actions, "Cancelar", self.cancel_run)
        self.cancel_button.configure(state="disabled")
        self.cancel_button.pack(side="right", anchor="n", padx=(0, 8))
        self.status = label(footer, "Aguardando arquivos.", color=SAND, size=10)
        self.status.pack(fill="x")
        label(footer, "Resultados", color=SAND, size=10).pack(anchor="w", pady=(10, 4))
        self.results = TerminalResults(footer)
        self.results.pack(fill="x")

        self.update_idletasks()
        self.drop_targets = []
        if sys.platform == "win32":
            self.drop_targets.append(WindowsDrop(self.code.zone, self.code.accept_file))

    @staticmethod
    def valid_time_limit_input(text):
        return text == "" or (len(text) <= 9 and text.isascii() and text.isdecimal())

    def commit_time_limit(self, event=None):
        value = int(self.time_limit_text.get() or "0")
        if value > 0:
            self.last_time_limit_ms = value
        self.time_limit_text.set(str(self.last_time_limit_ms))

    @property
    def time_limit_ms(self):
        if self.time_limit_enabled.get():
            return self.last_time_limit_ms
        return None

    def toggle_time_limit(self):
        self.commit_time_limit()
        self.time_limit_entry.configure(state="normal" if self.time_limit_enabled.get() else "disabled")

    def select_source(self, paths):
        if self.running:
            return
        if len(paths) != 1:
            self.show_status("Selecione um item por vez.", error=True)
            return
        path = paths[0]
        if not path.is_file() or path.suffix.lower() not in SOURCE_TYPES:
            self.show_status("Escolha um código-fonte C++.", error=True)
            return
        self.code.set_path(path)
        self.update_status()

    @staticmethod
    def problem_name(path, group):
        return (group[-1] if group else path.stem).removesuffix("_testes").replace("_", " ")

    def set_test_package(self, path, group, *, title=None):
        self.chosen_problem = group
        self.archive.set_path(path, title or self.problem_name(path, group))
        self.update_status()

    def clear(self, card):
        if self.running:
            return
        card.set_path(None)
        self.update_status()

    def update_status(self):
        has_code = self.code.path is not None
        has_question = self.archive.path is not None
        if has_code and has_question:
            self.show_status("Pronto para rodar os testes.")
        elif has_code:
            self.show_status("Escolha uma questão.")
        elif has_question:
            self.show_status("Selecione o código-fonte.")
        else:
            self.show_status("Selecione o código-fonte e a questão.")
        available = not (self.running or self.archive.busy)
        self.run_button.configure(state="normal" if has_code and has_question and available else "disabled")
        self.repeat_button.configure(state="normal" if self.last_run and available else "disabled")
        can_repeat_file = self.last_run and self.last_run.last_case and available
        self.repeat_file_button.configure(state="normal" if can_repeat_file else "disabled")

    def show_status(self, message, *, error=False):
        self.status.configure(text=message, fg=PINK if error else SAND)

    def start(self):
        if self.running or self.archive.busy or not (self.code.path and self.archive.path):
            return
        self.commit_time_limit()
        run = LastRun(self.code.path, self.archive.path, self.chosen_problem, self.time_limit_ms,
                      title=self.archive.caption)
        self.launch_run(run)

    def repeat_last(self, *, single_file=False):
        if self.running or self.archive.busy or self.last_run is None:
            return
        run = self.last_run
        if single_file and run.last_case is None:
            return
        if not run.source.is_file():
            self.show_status("O código da última rodada foi movido ou apagado.", error=True)
            return
        if not run.package.exists():
            try:
                question = self.archive.catalog.question_for_cached_package(run.package)
            except (OSError, sqlite3.Error) as error:
                self.show_status(f"Falha ao abrir o catálogo. {error}", error=True)
                return
            if question is None:
                self.show_status("Os testes da última rodada foram movidos ou apagados.", error=True)
                return

            def replay(tests, group):
                self.launch_repeated(replace(run, package=tests, problem=group), single_file=single_file)

            self.archive.start_question(question, on_ready=replay)
            return
        self.launch_repeated(run, single_file=single_file)

    def launch_repeated(self, run, *, single_file):
        self.code.set_path(run.source)
        self.set_test_package(run.package, run.problem, title=run.title)
        self.time_limit_enabled.set(run.limit_ms is not None)
        self.last_time_limit_ms = run.limit_ms if run.limit_ms is not None else DEFAULT_TIME_LIMIT_MS
        self.time_limit_text.set(str(self.last_time_limit_ms))
        self.toggle_time_limit()
        self.launch_run(run, only_case=run.last_case if single_file else None)

    def save_run(self):
        self.save_last_run_error = False
        try:
            self.last_run.save(self.last_run_file)
        except OSError:
            self.save_last_run_error = True

    def launch_run(self, run, *, only_case=None):
        self.last_run = run
        self.full_test_run = only_case is None
        self.save_run()
        self.latest_case = None
        self.debug_preview = None
        self.runtime_error = None
        self.running = True
        self.cancel.clear()
        self.run_button.configure(state="disabled")
        self.repeat_button.configure(state="disabled")
        self.repeat_file_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.results.clear()
        self.elapsed_seconds = 0.0
        self.executed_tests = 0
        self.slowest_preview = None
        self.timeout = None
        self.line_error = False
        self.feedback.set_time(0)
        self.feedback.set_average_time(0, 0)
        self.feedback.animate_message("testando")
        self.show_status("Preparando execução…")
        Thread(target=self.judge_in_background,
               args=(run.source, run.package, run.limit_ms, run.problem, only_case)).start()
        self.after(40, self.read_events)

    def judge_in_background(self, source, archive, limit_ms, chosen, only_case):
        def report(kind, message):
            self.events.put((kind, message))

        try:
            verdict, details, success = judge(source, archive, limit_ms, self.cancel, report, chosen, only_case)
        except Cancelled:
            verdict, details, success = "Execução cancelada.", "", None
        except (JudgingError, OSError, BadZipFile, RuntimeError, DecompressionError) as error:
            verdict, details, success = "Falha ao preparar ou executar os testes.", str(error), False
        self.events.put(("done", (verdict, details, success)))

    def open_slowest(self):
        if self.slowest_preview is not None:
            self.results.show_details(self.slowest_preview)

    def show_debug_values(self, name, values):
        window = tk.Toplevel(self)
        window.title("QUEIXO · Last Input")
        window.configure(bg=BG)
        window.geometry("670x420")
        window.minsize(360, 240)
        window.transient(self)
        window.bind("<Escape>", lambda _event: window.destroy())
        label(window, "Valores finais das variáveis", color=PINK, bold=True).pack(
            anchor="w", padx=14, pady=(14, 4)
        )
        label(window, name, color=SAND, size=10).pack(anchor="w", padx=14, pady=(0, 10))
        content = tk.Frame(window, bg=EDGE, padx=1, pady=1)
        content.pack(fill="both", expand=True, padx=14)
        panel = tk.Text(content, bg=TERMINAL, fg=LIGHT, font=(MONO, 10),
                        wrap="word", relief="flat", padx=8, pady=8, highlightthickness=0)
        scroll = ttk.Scrollbar(content, style=SCROLLBAR_STYLE, command=panel.yview)
        panel.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        panel.pack(side="left", fill="both", expand=True)
        panel.insert("1.0", values)
        panel.configure(state="disabled")
        button(window, "Fechar", window.destroy).pack(anchor="e", padx=14, pady=12)
        window.focus_set()

    def read_events(self):
        try:
            for _ in range(12):
                kind, value = self.events.get_nowait()
                if kind == "result" and not self.closing:
                    self.results.add_result(value)
                elif kind == "case_started":
                    self.latest_case = value
                elif kind == "elapsed":
                    self.elapsed_seconds += value
                    self.executed_tests += 1
                    self.feedback.set_time(self.elapsed_seconds)
                    self.feedback.set_average_time(self.elapsed_seconds, self.executed_tests)
                elif kind == "slowest":
                    number, seconds, self.slowest_preview = value
                    self.feedback.set_slowest(number, seconds)
                elif kind == "timeout":
                    if self.timeout is None or value[0] > self.timeout[0]:
                        self.timeout = value
                elif kind == "line_error":
                    self.line_error = value
                elif kind == "runtime_error":
                    self.runtime_error = value
                elif kind == "debug":
                    self.debug_preview = value
                elif kind == "progress" and not self.cancel.is_set():
                    self.show_status(value)
                elif kind == "done":
                    self.running = False
                    if self.latest_case is not None:
                        self.last_run = replace(self.last_run, last_case=self.latest_case)
                        self.save_run()
                    if self.closing:
                        self.destroy()
                        return
                    self.cancel_button.configure(state="disabled")
                    self.update_status()
                    verdict, details, success = value
                    failure_message = None
                    if self.runtime_error:
                        failure_message = f"☠ {self.runtime_error}"
                    elif details:
                        failure_message = "Erro de compilação." if verdict == "Compilation Error" else verdict
                    code = self.archive.catalog.cached_question_code(self.last_run.package)
                    repeat_error = False
                    if code is not None and success is False and self.line_error and not self.cancel.is_set():
                        try:
                            attempts = self.archive.catalog.record_wrong_answer(code)
                        except (OSError, sqlite3.Error):
                            pass
                        else:
                            repeat_error = attempts > 2 and self.timeout is None and random() < 0.5
                    self.feedback.finish(success, timeout=self.timeout, line_error=self.line_error,
                                         failure_message=failure_message, repeat_error=repeat_error)
                    if details and not self.results.rows:
                        self.results.add_result(TestResult("QUEIXO", verdict, details=details))
                        self.show_status("Execução interrompida.", error=True)
                    else:
                        self.show_status(verdict)
                    if code is not None and success and self.full_test_run and self.timeout is None and not self.cancel.is_set():
                        try:
                            self.archive.mark_solved(code)
                        except (OSError, sqlite3.Error):
                            self.show_status(f"{verdict}. Progresso salvo apenas nesta sessão.", error=True)
                    if self.save_last_run_error:
                        status = self.status.cget("text")
                        self.show_status(f"{status} A última rodada ficou salva só nesta sessão.", error=True)
                    if self.debug_preview is not None and not self.cancel.is_set():
                        self.show_debug_values(*self.debug_preview)
                    return
        except Empty:
            pass
        self.after(40, self.read_events)

    def cancel_run(self):
        self.cancel.set()
        self.cancel_button.configure(state="disabled")
        self.show_status("Cancelando execução…")

    def close(self):
        if self.running:
            self.closing = True
            self.cancel_run()
        else:
            self.destroy()

    def destroy(self):
        self.feedback.stop_animation()
        self.archive.stop()
        for target in self.drop_targets:
            target.close()
        self.drop_targets.clear()
        super().destroy()


if __name__ == "__main__":
    Queixo().mainloop()
