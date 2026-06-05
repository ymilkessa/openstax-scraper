"""Presentation-MathML -> LaTeX.

OpenStax delivers equations as MathML only (presentation MathML in the
``<mrow>``, content MathML in a sibling ``<annotation-xml>``); there is no
embedded LaTeX. This module converts the *presentation* tree to LaTeX with a
small recursive walker covering exactly the element set observed across the
OpenStax math books (verified inventory: ``mi mn mo mrow mtext msup msub
msubsup mfrac msqrt mroot mspace mtable mtr mtd mstyle semantics``).

Public API:

* ``mathml_to_latex(math_el)`` -> LaTeX string (no delimiters)
* ``convert_math_element(math_el)`` -> LaTeX wrapped in ``$...$`` or ``$$...$$``
  according to the node's ``display`` attribute.

Unknown elements degrade gracefully to the concatenation of their children, so
a novel construct yields slightly-off LaTeX rather than a crash.
"""

from __future__ import annotations

import re

from lxml import etree

# Unicode -> LaTeX for symbols that appear in <mi>/<mn>/<mo>/<mtext> text.
_SYMBOLS: dict[str, str] = {
    "−": "-",          # minus sign
    "–": "-",          # en dash sometimes used as minus
    "×": r"\times",
    "·": r"\cdot",
    "⋅": r"\cdot",
    "∘": r"\circ",
    "◦": r"\circ",
    "≤": r"\leq",
    "≥": r"\geq",
    "≠": r"\neq",
    "±": r"\pm",
    "∈": r"\in",
    "∉": r"\notin",
    "∞": r"\infty",
    "→": r"\to",
    "⇒": r"\Rightarrow",
    "…": r"\ldots",
    "⋯": r"\cdots",
    "∑": r"\sum",
    "∏": r"\prod",
    "∫": r"\int",
    "∂": r"\partial",
    "∇": r"\nabla",
    "√": r"\sqrt",
    "≅": r"\cong",
    "≈": r"\approx",
    "≡": r"\equiv",
    "∩": r"\cap",
    "∪": r"\cup",
    "∅": r"\emptyset",
    "∀": r"\forall",
    "∃": r"\exists",
    "¬": r"\neg",
    "∧": r"\wedge",
    "∨": r"\vee",
    "°": r"^{\circ}",
    "′": "'",          # prime
    "″": "''",
    "{": r"\{",        # literal set braces (LaTeX braces are grouping chars)
    "}": r"\}",
    # Blackboard / common sets
    "ℝ": r"\mathbb{R}",
    "ℤ": r"\mathbb{Z}",
    "ℚ": r"\mathbb{Q}",
    "ℕ": r"\mathbb{N}",
    "ℂ": r"\mathbb{C}",
    # Greek lowercase
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma",
    "δ": r"\delta", "ε": r"\epsilon", "ζ": r"\zeta",
    "η": r"\eta", "θ": r"\theta", "ι": r"\iota",
    "κ": r"\kappa", "λ": r"\lambda", "μ": r"\mu",
    "ν": r"\nu", "ξ": r"\xi", "π": r"\pi",
    "ρ": r"\rho", "σ": r"\sigma", "τ": r"\tau",
    "υ": r"\upsilon", "φ": r"\phi", "χ": r"\chi",
    "ψ": r"\psi", "ω": r"\omega", "ϕ": r"\varphi",
    # Greek uppercase
    "Γ": r"\Gamma", "Δ": r"\Delta", "Θ": r"\Theta",
    "Λ": r"\Lambda", "Π": r"\Pi", "Σ": r"\Sigma",
    "Φ": r"\Phi", "Ψ": r"\Psi", "Ω": r"\Omega",
}

# Invisible operators MathML inserts; they carry no visible LaTeX.
_INVISIBLE = {
    "⁡",  # function application
    "⁢",  # invisible times
    "⁣",  # invisible separator
    "⁤",  # invisible plus
    "​",  # zero-width space
}

_FENCES = set("()[]{}|")

# Multi-letter commands we emit. A control word (``\`` + letters) is terminated
# in TeX by the first non-letter, so we match the *maximal* letter run and then
# decide whether it is a known command (see ``_cleanup``). Tracking the real
# names lets us split ``\leqy`` -> ``\leq y`` without mangling ``\infty`` (whose
# prefix ``\in`` is itself a command).
_COMMAND_NAMES: set[str] = {"frac", "sqrt", "text", "begin", "end", "array",
                            "mathbf", "left", "right"}
for _v in _SYMBOLS.values():
    _COMMAND_NAMES.update(re.findall(r"\\([a-zA-Z]+)", _v))
# A backslash followed by a maximal run of letters (one candidate control word).
_CTRL_WORD_RE = re.compile(r"\\([A-Za-z]+)")


def _ln(el) -> str:
    return etree.QName(el.tag).localname


def _map_text(text: str | None) -> str:
    if not text:
        return ""
    out = []
    for ch in text:
        if ch in _INVISIBLE:
            continue
        out.append(_SYMBOLS.get(ch, ch))
    return "".join(out)


def _atom(latex: str) -> str:
    """Wrap a sub-expression in braces unless it is already a single token."""
    s = latex.strip()
    if len(s) <= 1:
        return s or "{}"
    # already a single braced/grouped/command token like \pi or {...}
    if re.fullmatch(r"\\[a-zA-Z]+", s) or (s.startswith("{") and s.endswith("}")):
        return s
    return "{" + s + "}"


def _children(el) -> str:
    parts: list[str] = []
    if el.text and el.text.strip():
        parts.append(_map_text(el.text))
    for child in el:
        parts.append(_node(child))
        if child.tail and child.tail.strip():
            parts.append(_map_text(child.tail))
    return "".join(parts)


def _kids(el) -> list:
    return [c for c in el if _ln(c) != "annotation-xml" and _ln(c) != "annotation"]


def _node(el) -> str:
    tag = _ln(el)

    if tag in ("annotation", "annotation-xml"):
        return ""
    if tag in ("math", "semantics", "mstyle", "mrow", "mpadded", "menclose"):
        return "".join(_node(c) for c in _kids(el))
    if tag in ("mi", "mn"):
        return _map_text(el.text)
    if tag == "mo":
        op = _map_text(el.text).strip()
        return op
    if tag == "mtext":
        raw = el.text or ""
        stripped = raw.strip()
        if not stripped:
            return r"\ " if raw else ""
        # Single symbol authored as text (e.g. a unary "−") -> map it directly.
        if len(stripped) == 1 and stripped in _SYMBOLS:
            return _SYMBOLS[stripped]
        return r"\text{" + stripped + "}"
    if tag == "mspace":
        return r"\,"
    if tag == "msup":
        k = _kids(el)
        base = _node(k[0]) if k else ""
        exp = _node(k[1]) if len(k) > 1 else ""
        return _atom(base) + "^{" + exp + "}"
    if tag == "msub":
        k = _kids(el)
        base = _node(k[0]) if k else ""
        sub = _node(k[1]) if len(k) > 1 else ""
        return _atom(base) + "_{" + sub + "}"
    if tag == "msubsup":
        k = _kids(el)
        base = _node(k[0]) if k else ""
        sub = _node(k[1]) if len(k) > 1 else ""
        sup = _node(k[2]) if len(k) > 2 else ""
        return _atom(base) + "_{" + sub + "}^{" + sup + "}"
    if tag in ("munder", "mover", "munderover"):
        # Render the base; accents/limits are approximated by the base only.
        k = _kids(el)
        return _atom(_node(k[0])) if k else ""
    if tag == "mfrac":
        k = _kids(el)
        num = _node(k[0]) if k else ""
        den = _node(k[1]) if len(k) > 1 else ""
        return r"\frac{" + num + "}{" + den + "}"
    if tag == "msqrt":
        return r"\sqrt{" + "".join(_node(c) for c in _kids(el)) + "}"
    if tag == "mroot":
        k = _kids(el)
        base = _node(k[0]) if k else ""
        idx = _node(k[1]) if len(k) > 1 else ""
        return r"\sqrt[" + idx + "]{" + base + "}"
    if tag == "mtable":
        return _table(el)
    if tag == "mtr":
        return " & ".join(_node(c) for c in _kids(el))
    if tag == "mtd":
        return "".join(_node(c) for c in _kids(el))
    # Unknown element: best-effort concat of children.
    return _children(el)


def _table(el) -> str:
    rows = [_node(r) for r in _kids(el) if _ln(r) == "mtr"]
    body = r" \\ ".join(rows)
    ncols = max((len(_kids(r)) for r in _kids(el) if _ln(r) == "mtr"), default=1)
    cols = "l" * ncols
    return r"\begin{array}{" + cols + "} " + body + r" \end{array}"


def _space_control_word(m: re.Match) -> str:
    """Disambiguate one ``\\`` + letter-run so it reads as the intended command.

    ``m.group(1)`` is the maximal letter run (TeX terminates a control word at
    the first non-letter, so any char after the match is a non-letter).
    """
    run = m.group(1)
    if run in _COMMAND_NAMES:
        # A real command. The following char is a non-letter; only a digit or
        # another command (``\``) needs a separating space ("\leq5" -> "\leq 5",
        # "\in\mathbb" -> "\in \mathbb"). Braces/parens/punctuation are fine.
        rest = m.string[m.end() : m.end() + 1]
        if rest.isdigit() or rest == "\\":
            return "\\" + run + " "
        return m.group(0)
    # Not a command on its own (e.g. "\leqy"): split at the longest known-command
    # prefix so the command is recovered and the trailing letters stand alone.
    for k in range(len(run) - 1, 0, -1):
        if run[:k] in _COMMAND_NAMES:
            return "\\" + run[:k] + " " + run[k:]
    return m.group(0)

def _cleanup(latex: str) -> str:
    """
    This cleanup is important. I had a bug that caused \\infty to be read as \\in fty because the \\in itself
    is a valid latex symbol. So this step of adding spaces in places to avoid ambiguity is crucial!
    """
    # A command glued to following letters/digits/commands would parse as a
    # different (often undefined) control word; insert a separating space.
    latex = _CTRL_WORD_RE.sub(_space_control_word, latex)
    latex = re.sub(r"[ \t]+", " ", latex)
    return latex.strip()


def mathml_to_latex(math_el) -> str:
    """Convert a ``<math>`` lxml element to a LaTeX string (no delimiters)."""
    return _cleanup("".join(_node(c) for c in _kids(math_el)))


def convert_math_element(math_el) -> str:
    """LaTeX wrapped in inline ``$...$`` or display ``$$...$$`` delimiters."""
    latex = mathml_to_latex(math_el)
    if math_el.get("display") == "block":
        return f"$$ {latex} $$"
    return f"${latex}$"
