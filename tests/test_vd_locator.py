"""Validity task 2: the symbol locator and static test resolution (R10, R11.1 to R11.3; V2, V3)."""
import hashlib

import pytest
from hypothesis import given, strategies as st

from backend import validity as v
from backend.validity import Located, Reason, locate

# A Click-shaped testing.py (history H10): __init__ in four classes before CliRunner, black-style signatures.
CLICK = '''\
import io


class EchoingStdin:
    def __init__(
        self,
        input: t.BinaryIO,
        output: t.BinaryIO,
    ) -> None:
        self._input = input
        self._output = output

    def read(self, n: int = -1) -> bytes:
        return self._input.read(n)


class _NamedTextIOWrapper(io.TextIOWrapper):
    def __init__(
        self, buffer: t.BinaryIO, name: str, mode: str, **kwargs: t.Any
    ) -> None:
        super().__init__(buffer, **kwargs)
        self._name = name


class StreamMixer:
    def __init__(self) -> None:
        self.output = io.BytesIO()


class Result:
    def __init__(
        self,
        runner: "CliRunner",
        stdout_bytes: bytes,
    ) -> None:
        #: The runner that created the result
        self.runner = runner
        self.stdout_bytes = stdout_bytes


class CliRunner:
    """The CLI runner provides functionality to invoke a Click command line."""

    def __init__(
        self,
        charset: str = "utf-8",
        env: cabc.Mapping[str, str | None] | None = None,
        echo_stdin: bool = False,
        catch_exceptions: bool = True,
    ) -> None:
        self.charset = charset
        self.env = env or {}

        self.echo_stdin = echo_stdin
        self.catch_exceptions = catch_exceptions

    def get_default_prog_name(self, cli: Command) -> str:
        return cli.name or "root"


def __init__():
    return "a module-level function of the same name"
'''


def lines_of(text, hit):
    return text.split("\n")[hit.start - 1: hit.end]


def test_dotted_symbol_hashes_cliRunners_own_init():
    hit = locate(CLICK, "python", "CliRunner.__init__")
    assert isinstance(hit, Located)
    got = lines_of(CLICK, hit)
    assert got[0] == "    def __init__(" and got[-1] == "        self.catch_exceptions = catch_exceptions"
    assert "self.echo_stdin = echo_stdin" in [g.strip() for g in got] and "get_default_prog_name" not in "\n".join(got)


def test_an_edit_to_echoingstdin_init_leaves_cliRunner_init_unchanged():
    before = locate(CLICK, "python", "CliRunner.__init__").sha
    edited = CLICK.replace("        self._output = output", "        self._output = output\n        self._paused = False")
    assert locate(edited, "python", "CliRunner.__init__").sha == before
    assert locate(edited, "python", "EchoingStdin.__init__").sha != locate(CLICK, "python", "EchoingStdin.__init__").sha


def test_an_edit_to_cliRunner_init_changes_its_hash():
    edited = CLICK.replace('charset: str = "utf-8"', 'charset: str = "latin-1"')
    assert locate(edited, "python", "CliRunner.__init__").sha != locate(CLICK, "python", "CliRunner.__init__").sha
    body = CLICK.replace("        self.env = env or {}", "        self.env = dict(env or {})")
    assert locate(body, "python", "CliRunner.__init__").sha != locate(CLICK, "python", "CliRunner.__init__").sha


def test_undotted_symbol_takes_the_first_match_and_reports_candidates():
    hit = locate(CLICK, "python", "__init__")
    assert lines_of(CLICK, hit)[0] == "    def __init__(" and hit.start == 5 and hit.candidates == 6


def test_v3_dotted_never_resolves_outside_its_class_or_into_a_nested_function():
    src = "class A:\n    def other(self):\n        def target():\n            pass\n\n\ndef target():\n    pass\n"
    assert locate(src, "python", "A.target") is Reason.SYMBOL_NOT_FOUND
    assert locate(src, "python", "B.target") is Reason.SYMBOL_NOT_FOUND
    assert locate("class A:\n    x = 1\n", "python", "A.f") is Reason.SYMBOL_NOT_FOUND


def test_nested_class_path():
    src = "class A:\n    class B:\n        def f(self):\n            return 1\n    def f(self):\n        return 2\n"
    hit = locate(src, "python", "A.B.f")
    assert lines_of(src, hit) == ["        def f(self):", "            return 1"]


def test_header_rule_keeps_the_body_of_a_formatted_signature():
    src = "def f(\n    a,\n    b,\n) -> None:\n    return a + b\n\n\ndef g():\n    pass\n"
    assert lines_of(src, locate(src, "python", "f")) == ["def f(", "    a,", "    b,", ") -> None:", "    return a + b"]


def test_one_line_def_async_def_class_and_trailing_blank_lines():
    src = "async def f(): return 1\n\n\nclass K:\n    pass\n\n\n\n"
    assert lines_of(src, locate(src, "python", "f")) == ["async def f(): return 1"]
    assert lines_of(src, locate(src, "python", "K")) == ["class K:", "    pass"]
    assert locate(src, "python", "f_") is Reason.SYMBOL_NOT_FOUND
    assert locate("def ff():\n    pass\n", "python", "f") is Reason.SYMBOL_NOT_FOUND


def test_brackets_in_strings_and_comments_do_not_confuse_the_header():
    src = 'def f(a="(", b=\')\'):  # ) (\n    return a\nx = 1\n'
    assert lines_of(src, locate(src, "python", "f")) == ['def f(a="(", b=\')\'):  # ) (', "    return a"]


# ---- V2, R10.7, R10.8: normalisation -------------------------------------------

BODY = "def f(x):\n    if x:\n        return 1\n    return 2\n"


@given(st.lists(st.sampled_from(["", " ", "\t", "  \t"]), min_size=4, max_size=4), st.booleans(), st.booleans())
def test_v2_crlf_trailing_whitespace_and_bom_leave_the_hash_unchanged(trail, crlf, bom):
    lines = BODY.split("\n")
    noisy = "\n".join(ln + (trail[i] if i < 4 else "") for i, ln in enumerate(lines))
    if crlf:
        noisy = noisy.replace("\n", "\r\n")
    if bom:
        noisy = "\ufeff" + noisy
    assert locate(noisy.encode(), "python", "f").sha == locate(BODY, "python", "f").sha


def test_an_indentation_change_alters_the_hash():
    assert locate(BODY.replace("        return 1", "      return 1"), "python", "f").sha != locate(BODY, "python", "f").sha


def test_non_utf8_bytes_hash_deterministically():
    src = b"# caf\xe9\ndef f():\n    return '\xff'\n"
    a, b = locate(src, "python", "f"), locate(bytes(src), "python", "f")
    assert isinstance(a, Located) and a.sha == b.sha
    assert locate(src.replace(b"\xff", b"\xfe"), "python", "f").sha != a.sha


def test_golden_hashes_pin_the_normalisation():
    """If this fails, every recorded span_sha would read as drift. Change LOCATOR_VERSION and the data, not this test."""
    assert v.LOCATOR_VERSION == 1
    assert locate(BODY, "python", "f").sha == hashlib.sha256(BODY.rstrip("\n").encode()).hexdigest()
    assert locate(CLICK, "python", "CliRunner.__init__") == \
        Located(44, 55, "9e5104ad479af617e3c7552e2ebf4214eebebf6648856fa27cdf02fecea7e98e", 1)
    assert v.span_hash(["a  ", "\tb\t", "", ""]) == hashlib.sha256(b"a\n\tb").hexdigest()


# ---- brace languages (H15), R10.6 ----------------------------------------------

TS = """\
export async function load(id: string): Promise<User> {
  const q = { id, nested: { deep: true } };
  if (q) {
    return fetchUser(q);
  }
  return null;
}

export const LIMIT = 10;

const handler = (e) => {
  return `brace in template ${e}`;
};
"""


def test_typescript_function_const_and_arrow():
    assert lines_of(TS, locate(TS, "js", "load"))[-1] == "}"
    assert lines_of(TS, locate(TS, "js", "LIMIT")) == ["export const LIMIT = 10;"]
    assert lines_of(TS, locate(TS, "js", "handler"))[-1] == "};"


def test_go_func_and_unsupported_cases():
    go = "package x\n\nfunc Add(a, b int) int {\n\treturn a + b\n}\n\nfunc (r *T) M() {}\n"
    assert lines_of(go, locate(go, "go", "Add")) == ["func Add(a, b int) int {", "\treturn a + b", "}"]
    assert locate(go, "go", "M") is Reason.SYMBOL_NOT_FOUND
    assert locate(TS, "js", "A.load") is Reason.UNSUPPORTED_SYMBOL
    assert locate(TS, None, "load") is Reason.UNSUPPORTED_LANGUAGE


def test_brace_cap_of_400_lines():
    long = "function big() {\n" + "  x();\n" * 450 + "}\n"
    assert locate(long, "js", "big") is Reason.CAP_EXCEEDED
    ok = "function small() {\n" + "  x();\n" * 300 + "}\n"
    assert isinstance(locate(ok, "js", "small"), Located)


def test_language_of_extensions():
    assert [v.language_of(p) for p in ("a.py", "b.TS", "c.tsx", "d.mjs", "e.go", "f.rb")] == \
        ["python", "js", "js", "js", "go", None]


# ---- R11: static test resolution -----------------------------------------------

TESTS = "class TestPay:\n    def test_refund(self):\n        assert 1\n\n\ndef test_charge():\n    pass\n\n\ndef helper():\n    pass\n"


@pytest.mark.parametrize("parts,want", [
    (("test_charge",), True),
    (("test_charge[usd-1]",), True),
    (("TestPay", "test_refund"), True),
    (("TestPay", "test_charge"), False),
    (("test_refund",), True),          # undotted: first match anywhere, as decided
    (("test_deleted",), False),
    ((), False),
])
def test_selector_resolution(parts, want):
    assert v.test_selector_resolves(TESTS, parts) is want


def test_the_locator_contains_no_model_random_or_clock():
    import inspect
    src = inspect.getsource(v._locate_python) + inspect.getsource(v._locate_brace) + inspect.getsource(v.locate)
    for bad in ("random", "time.", "datetime", "secrets"):
        assert bad not in src


def test_a_docstring_with_column_zero_lines_does_not_cut_the_span():
    src = 'def f():\n    """Doc.\ncol0 line inside string\n    """\n    a = 1\n    b = 2\n'
    got = locate(src, "python", "f")
    assert isinstance(got, Located) and (got.start, got.end) == (1, 6)
    edited = src.replace("b = 2", "b = 99")
    assert locate(edited, "python", "f").sha != got.sha


def test_brackets_inside_a_docstring_do_not_corrupt_the_depth():
    src = 'def f(a=(1, 2)):\n    """Not a call: foo([1])."""\n    return a\n'
    got = locate(src, "python", "f")
    assert isinstance(got, Located) and (got.start, got.end) == (1, 3)


def test_braces_inside_strings_and_comments_do_not_move_the_span():
    assert locate('function g() {\n  const s = "{";\n  return s;\n}\n', "js", "g").end == 4
    assert locate('function g() {\n  const s = "}";\n  return 1;\n}\n', "js", "g").end == 4
    assert locate('function g() { // {\n  return 1;\n}\n', "js", "g").end == 3
    assert locate('func g() string {\n\ts := `}{`\n\treturn s\n}\n', "go", "g").end == 4
