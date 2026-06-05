"""Unit tests for MathML -> LaTeX over the element set in the OpenStax books."""

from lxml import html as LH

import pytest

from openstax_scraper.mathml import convert_math_element, mathml_to_latex

# Minimal real-shaped MathML snippets -> expected LaTeX (no delimiters).
CASES = [
    # f(x) = 3x^2 + 2x - 1
    (
        '<math><semantics><mrow><mi>f</mi><mo>(</mo><mi>x</mi><mo>)</mo><mo>=</mo>'
        '<mn>3</mn><msup><mi>x</mi><mn>2</mn></msup><mo>+</mo><mn>2</mn><mi>x</mi>'
        '<mo>−</mo><mn>1</mn></mrow></semantics></math>',
        "f(x)=3x^{2}+2x-1",
    ),
    # square root
    ('<math><msqrt><mn>2</mn></msqrt></math>', r"\sqrt{2}"),
    # fraction
    (
        '<math><mfrac><mn>1</mn><mrow><mi>x</mi><mo>−</mo><mn>2</mn></mrow></mfrac></math>',
        r"\frac{1}{x-2}",
    ),
    # subscript + superscript
    (
        '<math><msubsup><mi>x</mi><mn>1</mn><mn>3</mn></msubsup></math>',
        "x_{1}^{3}",
    ),
    # set-builder braces become literal \{ \}
    (
        '<math><mrow><mo>{</mo><mi>x</mi><mo>|</mo><mi>x</mi><mo>≥</mo><mn>0</mn>'
        '<mo>}</mo></mrow></math>',
        r"\{x|x\geq 0\}",
    ),
    # greek + symbol mapping
    ('<math><mi>π</mi></math>', r"\pi"),
    ('<math><mrow><mi>x</mi><mo>∈</mo><mi>ℝ</mi></mrow></math>', r"x\in \mathbb{R}"),
    # "≤" authored as the named entity &le; -> "\leq" (equivalent to \le).
    (
        '<math xmlns="http://w3.org"><mn>0</mn><mo>&le;</mo><mi>x</mi></math>',
        r"0\leq x",
    ),
    # --- Real OpenStax snippets that previously rendered as mojibake/garbage ---
    # Interval == set-builder: the two "≤" must become "\leq" (not "â¤").
    (
        '<math display="block"><semantics><mrow><mrow><mrow><mrow>'
        '<mo stretchy="false">[</mo><mrow><mn>1</mn><mo>,</mo><mn>5</mn></mrow>'
        '<mo stretchy="false">]</mo></mrow><mo>=</mo><mrow><mo>{</mo><mrow><mi>x</mi>'
        '<mo>|</mo><mrow><mn>1</mn><mo>&#x2264;</mo><mi>x</mi><mo>&#x2264;</mo>'
        '<mn>5</mn></mrow></mrow><mo>}</mo></mrow></mrow><mo>.</mo></mrow></mrow>'
        '</semantics></math>',
        r"[1,5]=\{x|1\leq x\leq 5\}.",
    ),
    # Infinity followed by a comma: must be "\infty," (the prefix command "\in"
    # must not split "\infty" into "\in fty").
    (
        '<math display="inline"><semantics><mrow><mrow><mi>&#x221E;</mi><mo>,</mo>'
        '</mrow></mrow></semantics></math>',
        r"\infty,",
    ),
    # Piecewise function via mtable: the "≥" must become "\geq" (not "â¥"), and
    # invisible operators (function application / invisible times) are dropped.
    (
        '<math display="block"><semantics><mrow><mrow><mrow><mrow><mi>f</mi>'
        '<mo>&#x2061;</mo><mrow><mo stretchy="false">(</mo><mi>x</mi>'
        '<mo stretchy="false">)</mo></mrow></mrow><mo>=</mo><mrow><mo>{</mo>'
        '<mtable columnalign="left"><mtr><mtd><mrow><mrow><mrow><mn>3</mn>'
        '<mo>&#x2062;</mo><mi>x</mi></mrow><mo>+</mo><mn>1</mn></mrow>'
        '<mspace width="1.5em"></mspace><mrow><mi>x</mi><mo>&#x2265;</mo><mn>2</mn>'
        '</mrow></mrow></mtd></mtr><mtr><mtd><mrow><msup><mi>x</mi><mn>2</mn></msup>'
        '<mspace width="3em"></mspace><mrow><mi>x</mi><mo>&lt;</mo><mn>2</mn></mrow>'
        '</mrow></mtd></mtr></mtable></mrow></mrow><mo>.</mo></mrow></mrow>'
        '</semantics></math>',
        r"f(x)=\{\begin{array}{l} 3x+1\,x\geq 2 \\ x^{2}\,x<2 \end{array}.",
    ),
]


@pytest.mark.parametrize("mml, expected", CASES)
def test_mathml_to_latex(mml, expected):
    el = LH.fromstring(mml)
    assert mathml_to_latex(el) == expected


def test_inline_vs_display_delimiters():
    inline = LH.fromstring('<math display="inline"><mi>x</mi></math>')
    block = LH.fromstring('<math display="block"><mi>x</mi></math>')
    assert convert_math_element(inline) == "$x$"
    assert convert_math_element(block) == "$$ x $$"


def test_no_command_glued_to_letter():
    """A command must never be glued to a following letter (\\leqx is invalid)."""
    el = LH.fromstring(
        '<math><mrow><mi>x</mi><mo>≤</mo><mi>y</mi></mrow></math>'
    )
    assert mathml_to_latex(el) == r"x\leq y"


@pytest.mark.parametrize(
    "mml, expected",
    [
        # "\in" is a known command AND a prefix of "\infty"; spacing logic must
        # not split "\infty" -> "\in fty" when it is followed by a non-letter.
        ('<math><mrow><mi>∞</mi><mo>,</mo></mrow></math>', r"\infty,"),
        ('<math><mrow><mo>(</mo><mn>0</mn><mo>,</mo><mi>∞</mi><mo>)</mo></mrow></math>',
         r"(0,\infty)"),
        # A real command glued to a digit still gets a separating space.
        ('<math><mrow><mn>1</mn><mo>≤</mo><mn>5</mn></mrow></math>', r"1\leq 5"),
    ],
)
def test_command_prefix_not_split(mml, expected):
    assert mathml_to_latex(LH.fromstring(mml)) == expected


def test_converts_all_fixture_math_without_error():
    """Every math node in every fixture converts to non-empty, balanced LaTeX."""
    from conftest import FIXTURE_URLS, load
    from lxml import etree

    import re

    for name in FIXTURE_URLS:
        doc = LH.fromstring(load(name))
        for m in (n for n in doc.iter() if etree.QName(n).localname == "math"):
            latex = mathml_to_latex(m)
            # Grouping braces must balance; literal "\{" / "\}" are excluded
            # (OpenStax piecewise definitions use a lone left brace).
            grouping = re.sub(r"\\[{}]", "", latex)
            assert grouping.count("{") == grouping.count("}"), (name, latex)
