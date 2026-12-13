"""Execute selected top-level definitions of a production module into an isolated namespace.

Lets tests run real function bodies without importing modules that bootstrap the app or read
local configuration.
"""
import __future__
import ast
from pathlib import Path
import symtable

ROOT = Path(__file__).resolve().parents[1]


def _source_definitions_bound(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [target.id for target in node.targets if isinstance(target, ast.Name)]
    return []


def _source_definitions_globals(nodes):
    # symtable 而不是遍历 ast.Name：局部变量、参数与模块级函数同名时不能误补，
    # 误补的定义在 exec 时就会求值默认参数和注解，可能凭空报 NameError。
    pending = [symtable.symtable(ast.unparse(ast.Module(body=nodes, type_ignores=[])), '<selected>', 'exec')]
    names = set()
    while pending:
        table = pending.pop()
        names.update(s.get_name() for s in table.get_symbols() if s.is_referenced() and s.is_global())
        pending.extend(table.get_children())
    return names


def exec_source_definitions(path, names, ns, *, encoding='utf-8', classes=True, multi_target_assignments=False,
                            require=None, future_annotations=False):
    """Exec the named top-level definitions of ``path`` into ``ns`` and return ``ns``.

    Same-module helpers the selection calls are added transitively (#493: a hard-coded list goes
    red with NameError as soon as production extracts a correct new helper). Only undecorated
    def/async def/class qualify: decorators and module-level assignments run at exec time, so
    those stay opt-in through ``names``. Names already in ``ns`` are test stubs and are never
    added or overwritten by the closure. Everything runs in source order.

    ``require``: None, ``'all'`` (every name found) or ``'once'`` (every name bound by exactly
    one selected statement). ``future_annotations`` forces lazy annotations even when the source
    module does not import them.
    """
    names = set(names)
    source = ROOT / path
    tree = ast.parse(source.read_text(encoding=encoding))

    def named(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or classes and isinstance(node, ast.ClassDef):
            return node.name in names
        if isinstance(node, ast.Assign) and (multi_target_assignments or len(node.targets) == 1):
            return any(isinstance(target, ast.Name) and target.id in names for target in node.targets)
        return False

    chosen = {index for index, node in enumerate(tree.body) if named(node)}
    found = [name for index in sorted(chosen) for name in _source_definitions_bound(tree.body[index])]
    if require == 'all':
        assert names <= set(found), names - set(found)
    elif require == 'once':
        assert sorted(found) == sorted(names), (sorted(found), sorted(names))
    elif require is not None:
        raise ValueError(f'unknown require mode: {require!r}')

    candidates = {}
    for index, node in enumerate(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.decorator_list:
            candidates.setdefault(node.name, []).append(index)
    bound = set(found)
    pending = _source_definitions_globals([tree.body[index] for index in sorted(chosen)])
    while pending:
        name = pending.pop()
        if name in bound or name in ns or name not in candidates:
            continue
        bound.add(name)
        chosen.update(candidates[name])
        pending |= _source_definitions_globals([tree.body[index] for index in candidates[name]])

    module = ast.Module(body=[tree.body[index] for index in sorted(chosen)], type_ignores=[])
    flags = __future__.annotations.compiler_flag if future_annotations else 0
    # 跟随源模块自己的 __future__：注解在生产里是否求值由它决定。不跟随时，自动补进来的定义
    # 会因只在注解里出现、ns 里没有的名字（如 Optional）在 exec 时就 NameError。
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == '__future__':
            for alias in node.names:
                flags |= getattr(__future__, alias.name).compiler_flag
    exec(compile(module, str(source), 'exec', flags=flags, dont_inherit=True), ns)
    return ns
