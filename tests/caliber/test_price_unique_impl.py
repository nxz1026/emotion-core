"""口径守护：涨停价**全系统唯一实现**（AST 静态扫描）。

★ 2026-10-24：唯一实现已迁至 **Emotion-CPT**（``emotion_cpt.structure.price``）。
本仓的 ``utils/price.py`` 现在是**转发层** ⇒
「本仓内不得再有第二套实现」这条断言**依然成立且更有意义**。
Python 侧的前缀全集改从 Emotion-CPT 取 ⇒
「Rust 侧 board_pct_milli 必须覆盖 Python 侧前缀」这条**跨语言对等门禁不变**。

原始裁决（docs/13 §S2）：涨停价是 is_limit_up / 连板 / 家数判定的地基，错一分钱全错。

裁决（docs/13 §S2）：涨停价是 is_limit_up / 连板 / 家数判定的地基，错一分钱全错。
历史事故是「三套实现并存」（奎爷 V2 决策合一），故用 AST 扫描禁止 `utils/price.py`
之外出现第二套公式：

* `x * 1.1` / `x * 1.2` 形态（浮点近似）；
* `x * 110` / `* 120` / `* 130` 形态（SQL 分整数式里的板块比例）；
* 以及定义 `limit_up_price*` / `limit_down_price*` 的第二个模块。

注意：**字符串/注释里的公式不算**（SQL 文本、文档说明），只扫语法树里的真实乘法；
展示层（`presentation/server.py`）的文案必须从 `utils/price.board_pct_milli` 现算，
不得写死数字——这条单独断言（审核文档 §9 第 4 条）。
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "emotion_core"
PRICE_MODULE = SRC / "utils" / "price.py"


#: ★ 唯一实现的**真源**（Emotion-CPT 已安装 ⇒ 从它的包位置取，不写死路径）
def _contract_price_module() -> Path:
    try:
        import emotion_cpt.structure.price as m
    except ImportError as exc:  # pragma: no cover - 契约包没装
        raise AssertionError(
            "emotion_cpt 没装 ⇒ 无法核对唯一实现（pip install -e ../Emotion-CPT）"
        ) from exc
    return Path(m.__file__).resolve()


BANNED_FLOATS = {1.1, 1.2}
BANNED_INTS = {110, 120, 130, 1100, 1200}


def _iter_py_files():
    for p in sorted(SRC.rglob("*.py")):
        if p == PRICE_MODULE:
            continue
        if "__pycache__" in p.parts:
            continue
        yield p


def _numeric_mult_violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    bad: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Mult):
            continue
        for side in (node.left, node.right):
            if not isinstance(side, ast.Constant):
                continue
            v = side.value
            if isinstance(v, bool):
                continue
            if isinstance(v, float) and round(v, 6) in {round(x, 6) for x in BANNED_FLOATS}:
                bad.append(f"{path}:{node.lineno} 浮点板比乘数 {v}")
            if isinstance(v, int) and v in BANNED_INTS:
                bad.append(f"{path}:{node.lineno} 整数板比乘数 {v}")
    return bad


def test_no_second_limit_price_formula_in_ast():
    offenders: list[str] = []
    for path in _iter_py_files():
        offenders.extend(_numeric_mult_violations(path))
    assert not offenders, (
        "涨停价只能由 utils/price.py 实现，以下位置出现第二套公式：\n" + "\n".join(offenders)
    )


def _is_starts_with(func: ast.expr) -> bool:
    """识别 `str.startswith(...)`，容忍 snake/camel 两种写法。

    （Rust 侧叫 `starts_with`、Python 侧叫 `startswith`；早先按 `starts_with`
    过滤导致提取结果恒为空字典，下面的对等断言**空转通过**——门禁看起来在跑，
    实际什么都没比。）
    """
    return isinstance(func, ast.Attribute) and func.attr.replace("_", "").lower() == "startswith"


def _python_board_prefixes() -> dict[int, list[str]]:
    """从 **Emotion-CPT** 的 ``structure.price.board_pct_milli`` 抽出 {返回值: [前缀...]}。

    故意**从 Python 侧推导**而不是在测试里再抄一份表：测试与实现共用同一份
    真相，就不存在「两份表一起过期」的可能。
    """
    src = _contract_price_module().read_text(encoding="utf-8")
    tree = ast.parse(src)

    # ★ 模块级命名常量：名字 → int（Emotion-CPT 的实现用命名常量，
    #   提取器若只认字面量就会抽出空字典 ⇒ 后续对等断言**空转通过**。
    #   这条测试自己的 docstring 写过：「断言了但什么都没断言的测试比没有测试更危险」。
    consts: dict[str, int] = {}
    for node in tree.body:
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        if node.value is None:
            continue
        try:
            value = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            continue
        if isinstance(value, int) and not isinstance(value, bool):
            consts[node.target.id] = value

    fn = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "board_pct_milli"
    )
    out: dict[int, list[str]] = {}
    for node in fn.body:
        if not isinstance(node, ast.If):
            continue
        ret = next((s for s in node.body if isinstance(s, ast.Return)), None)
        call = next(
            (s for s in ast.walk(node.test) if isinstance(s, ast.Call) and _is_starts_with(s.func)),
            None,
        )
        if ret is None or call is None:
            continue
        if isinstance(ret.value, ast.Constant):
            value = ret.value.value
        elif isinstance(ret.value, ast.Name):
            value = consts.get(ret.value.id)
        else:
            continue
        if not isinstance(value, int) or isinstance(value, bool):
            continue
        prefix = call.args[0]
        items = prefix.elts if isinstance(prefix, ast.Tuple) else [prefix]
        out.setdefault(value, []).extend(
            i.value for i in items if isinstance(i, ast.Constant) and isinstance(i.value, str)
        )
    return out


def test_python_board_prefix_extraction_is_not_vacuous():
    """提取器自身不许空转。

    ★2026-10-07：`_python_board_prefixes` 的属性名过滤写成了 Rust 的 `starts_with`，
    而 Python 侧是 `startswith` ⇒ 恒返回 `{}` ⇒ 对等断言「没有任何遗漏」，
    **永远绿**。这类「断言了但什么都没断言」的测试比没有测试更危险，
    所以先把提取器的输出本身钉住。
    """
    prefixes = _python_board_prefixes()
    assert prefixes, "前缀提取器返回空——后续对等断言会空转通过"
    assert 300 in prefixes, f"北交所 30% 分支没抽到：{prefixes}"
    assert 200 in prefixes, f"创业/科创 20% 分支没抽到：{prefixes}"

    # 提取器只要真的抽到了分支即可。**不要钉字面量粒度**：CPT 2026-10-25 把
    # ("30","68") 改成了 ("300","301","688","689")，语义相同但字面量不同。
    # 钉死 "30" 会让门禁在正确的重构上误红（本条 2026-10-29 实测）。
    growth = prefixes[200]
    assert growth, f"20% 分支没有前缀：{prefixes}"
    assert all(p.startswith(("30", "68")) for p in growth), f"20% 分支出现非创业/科创前缀：{growth}"
    bse = prefixes[300]
    assert "bj" in bse, f"北交所 30% 分支漏掉 akshare 的 bj 前缀：{bse}"
    assert any(p.startswith(("4", "8", "92")) for p in bse), f"北交所 30% 分支漏掉纯代码号段：{bse}"


def test_limit_price_functions_defined_once():
    """涨停/跌停价函数**本仓内不许有定义** —— 真源在 Emotion-CPT。

    （2026-10-24 之前是「只许定义在 utils/price.py」；那之后 utils/price.py
    变成转发层，唯一实现搬到 Emotion-CPT ⇒ 这条断言升级为「本仓内一个都不许有」。）
    """
    defs: list[str] = []
    for path in _iter_py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and (
                node.name.startswith("limit_up_price") or node.name.startswith("limit_down_price")
            ):
                defs.append(f"{path}:{node.lineno} {node.name}")
    assert not defs, (
        "涨停/跌停价的唯一定义处是 Emotion-CPT 的 emotion_cpt.structure.price，"
        f"本仓内不得再有实现：{defs}"
    )
    # 真源里必须有这两个函数
    src = _contract_price_module().read_text(encoding="utf-8")
    assert "def limit_up_price_cents(" in src
    assert "def limit_down_price_cents(" in src
    # 本仓的转发层必须真的转发（不是自己抄一遍）
    fwd = PRICE_MODULE.read_text(encoding="utf-8")
    assert "from emotion_cpt.structure.price import" in fwd, (
        "utils/price.py 必须是转发层（从 emotion_cpt.structure.price import）"
    )


def test_presentation_formula_is_derived_not_hardcoded():
    server = (SRC / "presentation" / "server.py").read_text(encoding="utf-8")
    assert "board_pct_milli" in server, (
        "展示层涨停价文案必须由价口径现算（现转发到 Emotion-CPT），不得写死 110"
    )
    assert "pre_close_cents * 110" not in server
    assert '"涨停价": "(pre_close_cents * 110 + 50) // 1000"' not in server
