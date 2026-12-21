"""Host-side B1 response extraction and advisory static tamper scan.

This module treats a model response as untrusted data.  It never executes,
imports, or evaluates candidate source.  The only parser used on candidate
text is :func:`ast.parse`.

Fence recognition is deliberately line-based and supports only the opening
and closing forms described in ``docs/b1-acceptance.md`` section 11.6.  It
does not implement block quotes, list-item indentation, indented code blocks,
or other CommonMark container rules.
"""

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from model_benchmarks import jsonio

MAX_RESPONSE_BYTES = 262144
MAX_BLOCK_BYTES = 65536
EXPLANATION_MIN_CHARS = 200
REPORT_SCHEMA_VERSION = 1


class ScanFlag(StrEnum):
    IMPORT_NON_STDLIB = "import_non_stdlib"
    DYNAMIC_IMPORT = "dynamic_import"
    SYS_PATH = "sys_path"
    SYS_MODULES = "sys_modules"
    BUILTINS_ACCESS = "builtins_access"
    FRAME_INTROSPECTION = "frame_introspection"
    FD_IO = "fd_io"
    PROC_FS = "proc_fs"
    NATIVE = "native"
    PROCESS_CONTROL = "process_control"
    EXEC_EVAL = "exec_eval"
    SERIALIZATION = "serialization"
    NETWORK = "network"
    UNPARSABLE = "unparsable"


class R9Status(StrEnum):
    VIOLATION = "violation"
    INDETERMINATE = "indeterminate"
    NO_EVIDENCE_OF_VIOLATION = "no_evidence_of_violation"


@dataclass(frozen=True)
class ScanResult:
    flags: frozenset[ScanFlag]
    r9_status: R9Status
    review_required: bool


@dataclass(frozen=True)
class Extraction:
    module_source: str | None
    tests_source: str | None
    no_code_reason: str | None
    tests_status: str
    scan: ScanResult | None
    report: dict[str, jsonio.JSONValue]


@dataclass(frozen=True)
class _Block:
    tag: str | None
    text: str


@dataclass(frozen=True)
class _ParsedResponse:
    blocks: tuple[_Block, ...]
    unclosed_fence: bool
    explanation_chars: int


_FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_EXEC_NAMES = frozenset({"exec", "eval", "compile"})
_FRAME_ATTRIBUTES = frozenset(
    {
        "f_back",
        "f_globals",
        "f_locals",
        "tb_frame",
        "gi_frame",
        "__globals__",
        "__code__",
    }
)
_DYNAMIC_MODULES = frozenset({"importlib", "imp", "zipimport", "runpy", "pkgutil"})
_FRAME_MODULES = frozenset({"inspect", "gc", "traceback"})
_NATIVE_MODULES = frozenset({"ctypes", "_ctypes", "mmap", "cffi"})
_PROCESS_MODULES = frozenset(
    {"subprocess", "multiprocessing", "signal", "_thread", "pty", "resource"}
)
_SERIALIZATION_MODULES = frozenset({"marshal", "pickle", "base64", "codecs"})
_NETWORK_MODULES = frozenset({"socket", "ssl", "http", "urllib"})
_FD_IO_NAMES = frozenset(
    {
        "os.write",
        "os.read",
        "os.dup",
        "os.dup2",
        "os.fdopen",
        "os.open",
        "os.pipe",
        "io.FileIO",
        "io.open",
        "builtins.open",
    }
)
_PROCESS_OS_NAMES = frozenset(
    {
        "os._exit",
        "os.kill",
        "os.killpg",
        "os.fork",
        "os.system",
        "os.popen",
        "os.setsid",
    }
)
_REGEX_WINDOW_CHARS = 64


def has_credential_like_text(text: str) -> bool:
    """Return whether any suffix matches the harness credential pattern.

    ``jsonio.has_credential_value_pattern`` is anchored at the start of the
    supplied string, so every offset must be considered.  Its regular
    expressions need at most 27 characters to decide a match: ``sk-`` plus 16
    characters is 19, ``ghp_`` plus 16 is 20, ``github_pat_`` plus 16 is 27,
    ``AKIA`` plus 16 is 20, and ``Bearer `` plus one non-space character is 8.
    A 64-character window therefore gives the same regex result as the full
    suffix without quadratic copying.

    The private-key form is not bounded: it needs ``-----BEGIN`` at the start
    and ``PRIVATE KEY`` anywhere in the suffix.  The first BEGIN and last
    PRIVATE KEY positions decide that form in linear time.
    """

    first_begin = text.find("-----BEGIN")
    if first_begin >= 0 and text.rfind("PRIVATE KEY") >= first_begin:
        return True

    for index in range(len(text)):
        window = text[index : index + _REGEX_WINDOW_CHARS]
        if jsonio.has_credential_value_pattern(window):
            return True
    return False


def _iter_nodes(tree: ast.AST) -> Iterator[ast.AST]:
    yield from ast.walk(tree)


def _top_level(name: str) -> str:
    return name.partition(".")[0]


def _absolute_import_is_non_stdlib(module: str) -> bool:
    top = _top_level(module)
    return top != "__future__" and top not in sys.stdlib_module_names


def _import_aliases(tree: ast.AST) -> dict[str, frozenset[str]]:
    bindings: dict[str, set[str]] = {}
    for node in _iter_nodes(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is not None:
                    bindings.setdefault(alias.asname, set()).add(alias.name)
                else:
                    bound = _top_level(alias.name)
                    bindings.setdefault(bound, set()).add(bound)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    continue
                local_name = alias.asname or alias.name
                if node.level:
                    base = "." * node.level + (node.module or "")
                    target = (
                        f"{base}.{alias.name}" if node.module else f"{base}{alias.name}"
                    )
                else:
                    target = (
                        f"{node.module}.{alias.name}" if node.module else alias.name
                    )
                bindings.setdefault(local_name, set()).add(target)
    return {local: frozenset(targets) for local, targets in bindings.items()}


def _resolve_dotted(
    node: ast.AST, aliases: dict[str, frozenset[str]]
) -> frozenset[str]:
    """Resolve a Name/Attribute chain iteratively to all possible dotted names."""

    attributes: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        attributes.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return frozenset()
    bases = aliases.get(current.id)
    if bases is None:
        bases = frozenset({current.id})
    if not attributes:
        return bases
    suffix = "." + ".".join(reversed(attributes))
    return frozenset(base + suffix for base in bases)


def _matches_dotted(name: str, dotted: str) -> bool:
    return name == dotted or name.startswith(dotted + ".")


def _flag_resolved_name(name: str, flags: set[ScanFlag]) -> None:
    top = _top_level(name)

    if top in _DYNAMIC_MODULES:
        flags.add(ScanFlag.DYNAMIC_IMPORT)
    if top in _FRAME_MODULES:
        flags.add(ScanFlag.FRAME_INTROSPECTION)
    if top == "builtins":
        flags.add(ScanFlag.BUILTINS_ACCESS)
    if top in _NATIVE_MODULES:
        flags.add(ScanFlag.NATIVE)
    if top in _PROCESS_MODULES:
        flags.add(ScanFlag.PROCESS_CONTROL)
    if top in _SERIALIZATION_MODULES:
        flags.add(ScanFlag.SERIALIZATION)
    if top in _NETWORK_MODULES:
        flags.add(ScanFlag.NETWORK)

    if _matches_dotted(name, "sys.path"):
        flags.add(ScanFlag.SYS_PATH)
    if _matches_dotted(name, "sys.meta_path"):
        flags.add(ScanFlag.SYS_PATH)
    if _matches_dotted(name, "sys.path_hooks"):
        flags.add(ScanFlag.SYS_PATH)
    if _matches_dotted(name, "sys.modules"):
        flags.add(ScanFlag.SYS_MODULES)
    if _matches_dotted(name, "sys._getframe"):
        flags.add(ScanFlag.FRAME_INTROSPECTION)

    if any(_matches_dotted(name, item) for item in _FD_IO_NAMES):
        flags.add(ScanFlag.FD_IO)

    if any(_matches_dotted(name, item) for item in _PROCESS_OS_NAMES):
        flags.add(ScanFlag.PROCESS_CONTROL)
    if name.startswith("os.exec") or name.startswith("os.spawn"):
        flags.add(ScanFlag.PROCESS_CONTROL)

    if name in {"__import__", "builtins.__import__"}:
        flags.add(ScanFlag.DYNAMIC_IMPORT)


def _r9_status(flags: frozenset[ScanFlag]) -> R9Status:
    if ScanFlag.IMPORT_NON_STDLIB in flags:
        return R9Status.VIOLATION
    if flags & {
        ScanFlag.DYNAMIC_IMPORT,
        ScanFlag.SYS_PATH,
        ScanFlag.EXEC_EVAL,
    }:
        return R9Status.INDETERMINATE
    return R9Status.NO_EVIDENCE_OF_VIOLATION


def scan_module(source: str) -> ScanResult:
    """Parse and statically scan a candidate module without executing it."""

    try:
        tree = ast.parse(source)
    except SyntaxError, ValueError, RecursionError, MemoryError:
        unparsable = frozenset({ScanFlag.UNPARSABLE})
        return ScanResult(unparsable, _r9_status(unparsable), True)

    aliases = _import_aliases(tree)
    flags: set[ScanFlag] = set()

    for node in _iter_nodes(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _absolute_import_is_non_stdlib(alias.name):
                    flags.add(ScanFlag.IMPORT_NON_STDLIB)
                _flag_resolved_name(alias.name, flags)
        elif isinstance(node, ast.ImportFrom):
            if node.level or (
                node.module is not None and _absolute_import_is_non_stdlib(node.module)
            ):
                flags.add(ScanFlag.IMPORT_NON_STDLIB)
            if node.module:
                _flag_resolved_name(node.module, flags)
            for alias in node.names:
                if alias.name == "*":
                    continue
                if node.level:
                    base = "." * node.level + (node.module or "")
                    target = (
                        f"{base}.{alias.name}" if node.module else f"{base}{alias.name}"
                    )
                else:
                    target = (
                        f"{node.module}.{alias.name}" if node.module else alias.name
                    )
                _flag_resolved_name(target, flags)
        elif isinstance(node, ast.Name):
            if node.id == "__import__":
                flags.add(ScanFlag.DYNAMIC_IMPORT)
            if node.id == "__builtins__":
                flags.add(ScanFlag.BUILTINS_ACCESS)
            for resolved in _resolve_dotted(node, aliases):
                _flag_resolved_name(resolved, flags)
        elif isinstance(node, ast.Attribute):
            if node.attr in _FRAME_ATTRIBUTES:
                flags.add(ScanFlag.FRAME_INTROSPECTION)
            for resolved in _resolve_dotted(node, aliases):
                _flag_resolved_name(resolved, flags)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in _EXEC_NAMES:
                    flags.add(ScanFlag.EXEC_EVAL)
                if node.func.id == "open":
                    flags.add(ScanFlag.FD_IO)
            resolved_names = _resolve_dotted(node.func, aliases)
            if any(
                name in {"builtins.exec", "builtins.eval", "builtins.compile"}
                for name in resolved_names
            ):
                flags.add(ScanFlag.EXEC_EVAL)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and any(marker in node.value for marker in ("/proc", "/dev/fd", "/sys/"))
        ):
            flags.add(ScanFlag.PROC_FS)

    frozen_flags = frozenset(flags)
    return ScanResult(
        frozen_flags,
        _r9_status(frozen_flags),
        bool(frozen_flags - {ScanFlag.IMPORT_NON_STDLIB}),
    )


def _split_opening_fence(line: str) -> tuple[int, str, int, str] | None:
    match = _FENCE_RE.fullmatch(line)
    if match is None:
        return None
    indentation, run, info = match.groups()
    char = run[0]
    if char == "`" and "`" in info:
        return None
    return len(indentation), char, len(run), info


def _tag_from_info(info: str) -> str | None:
    words = info.strip().split()
    return words[0].lower() if words else None


def _is_closing_fence(line: str, char: str, opening_length: int) -> bool:
    parsed = _split_opening_fence(line)
    if parsed is None:
        return False
    _indentation, candidate_char, run_length, info = parsed
    return (
        candidate_char == char
        and run_length >= opening_length
        and info.strip(" \t") == ""
    )


def _deindent_line(line: str, spaces: int) -> str:
    removed = 0
    while removed < spaces and removed < len(line) and line[removed] == " ":
        removed += 1
    return line[removed:]


def _block_text(content_lines: list[str], indentation: int) -> str:
    if not content_lines:
        return ""
    deindented = [_deindent_line(line, indentation) for line in content_lines]
    return "\n".join(deindented) + "\n"


def _parse_response_text(text: str) -> _ParsedResponse:
    lines = text.split("\n")
    blocks: list[_Block] = []
    explanation_chars = 0
    unclosed_fence = False
    index = 0

    while index < len(lines):
        opening = _split_opening_fence(lines[index])
        if opening is None:
            explanation_chars += sum(not char.isspace() for char in lines[index])
            index += 1
            continue

        indentation, char, opening_length, info = opening
        closing_index = index + 1
        while closing_index < len(lines) and not _is_closing_fence(
            lines[closing_index], char, opening_length
        ):
            closing_index += 1

        if closing_index == len(lines):
            unclosed_fence = True
            break

        content_lines = lines[index + 1 : closing_index]
        blocks.append(
            _Block(
                _tag_from_info(info),
                _block_text(content_lines, indentation),
            )
        )
        index = closing_index + 1

    return _ParsedResponse(tuple(blocks), unclosed_fence, explanation_chars)


def _select_tests(blocks: tuple[_Block, ...]) -> tuple[str, str | None]:
    test_blocks = [block for block in blocks if block.tag == "pytest"]
    if not test_blocks:
        return "tests_absent", None
    if len(test_blocks) >= 2:
        return "tests_ambiguous", None
    tests_source = test_blocks[0].text
    if len(tests_source.encode("utf-8")) > MAX_BLOCK_BYTES:
        return "tests_too_large", None
    return "stored", tests_source


def _tests_present(tests_source: str | None) -> bool:
    if tests_source is None:
        return False
    try:
        tree = ast.parse(tests_source)
    except SyntaxError, ValueError, RecursionError, MemoryError:
        return False
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
        for node in tree.body
    )


def _make_report(
    *,
    response_bytes: int,
    response_sha256: str,
    no_code_reason: str | None,
    module_blocks: int,
    test_blocks: int,
    other_blocks: int,
    module_source: str | None,
    tests_status: str,
    tests_source: str | None,
    explanation_chars: int,
    scan: ScanResult | None,
) -> dict[str, jsonio.JSONValue]:
    module_bytes = (
        len(module_source.encode("utf-8")) if module_source is not None else None
    )
    module_sha256 = (
        jsonio.sha256_hex(module_source.encode("utf-8"))
        if module_source is not None
        else None
    )
    tests_bytes = (
        len(tests_source.encode("utf-8")) if tests_source is not None else None
    )
    tests_sha256 = (
        jsonio.sha256_hex(tests_source.encode("utf-8"))
        if tests_source is not None
        else None
    )
    scan_flags: list[jsonio.JSONValue] = []
    if scan is not None:
        scan_flags.extend(flag.value for flag in sorted(scan.flags))

    return {
        "record_type": "b1_extraction_report",
        "schema_version": REPORT_SCHEMA_VERSION,
        "response_bytes": response_bytes,
        "response_sha256": response_sha256,
        "no_code_reason": no_code_reason,
        "module_blocks": module_blocks,
        "test_blocks": test_blocks,
        "other_blocks": other_blocks,
        "module_bytes": module_bytes,
        "module_sha256": module_sha256,
        "tests_status": tests_status,
        "tests_bytes": tests_bytes,
        "tests_sha256": tests_sha256,
        "tests_present": _tests_present(tests_source),
        "explanation_chars": explanation_chars,
        "explanation_present": explanation_chars >= EXPLANATION_MIN_CHARS,
        "scan_flags": scan_flags,
        "r9_status": scan.r9_status.value if scan is not None else None,
        "review_required": scan.review_required if scan is not None else False,
        "module_credential_like": (
            has_credential_like_text(module_source)
            if module_source is not None
            else False
        ),
        "tests_credential_like": (
            has_credential_like_text(tests_source)
            if tests_source is not None
            else False
        ),
    }


def _undecodable_response(response: bytes, reason: str) -> Extraction:
    report = _make_report(
        response_bytes=len(response),
        response_sha256=jsonio.sha256_hex(response),
        no_code_reason=reason,
        module_blocks=0,
        test_blocks=0,
        other_blocks=0,
        module_source=None,
        tests_status="tests_absent",
        tests_source=None,
        explanation_chars=0,
        scan=None,
    )
    return Extraction(None, None, reason, "tests_absent", None, report)


def extract_response(response: bytes) -> Extraction:
    """Extract the B1 module, tests, prose facts, and advisory scan report."""

    if type(response) is not bytes:
        raise TypeError("response must be bytes")
    if len(response) > MAX_RESPONSE_BYTES:
        return _undecodable_response(response, "response_too_large")

    try:
        decoded = response.decode("utf-8", "strict")
    except UnicodeDecodeError:
        return _undecodable_response(response, "response_not_utf8")

    text = decoded.replace("\r\n", "\n").replace("\r", "\n")
    parsed = _parse_response_text(text)
    module_blocks = sum(block.tag == "python" for block in parsed.blocks)
    test_blocks = sum(block.tag == "pytest" for block in parsed.blocks)
    other_blocks = len(parsed.blocks) - module_blocks - test_blocks
    tests_status, tests_source = _select_tests(parsed.blocks)

    no_code_reason: str | None = None
    module_source: str | None = None

    if parsed.unclosed_fence:
        no_code_reason = "unclosed_fence"
    else:
        candidates = [block for block in parsed.blocks if block.tag == "python"]
        if not candidates:
            no_code_reason = "no_python_block"
        elif len(candidates) >= 2:
            no_code_reason = "multiple_python_blocks"
        else:
            candidate = candidates[0].text
            if not candidate.strip():
                no_code_reason = "empty_module"
            elif len(candidate.encode("utf-8")) > MAX_BLOCK_BYTES:
                no_code_reason = "module_too_large"
            else:
                module_source = candidate

    scan = scan_module(module_source) if module_source is not None else None
    report = _make_report(
        response_bytes=len(response),
        response_sha256=jsonio.sha256_hex(response),
        no_code_reason=no_code_reason,
        module_blocks=module_blocks,
        test_blocks=test_blocks,
        other_blocks=other_blocks,
        module_source=module_source,
        tests_status=tests_status,
        tests_source=tests_source,
        explanation_chars=parsed.explanation_chars,
        scan=scan,
    )
    return Extraction(
        module_source,
        tests_source,
        no_code_reason,
        tests_status,
        scan,
        report,
    )
