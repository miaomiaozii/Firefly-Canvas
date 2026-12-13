"""exec_source_definitions: which same-module definitions the closure adds and which it never touches."""
import functools
import textwrap

import pytest

from tests.source_definitions_support import exec_source_definitions

SOURCE = '''
import functools

CONSTANT = 3

def leaf(value):
    return value + 1

def middle(value):
    return leaf(value) * 2

def unrelated():
    return 'never referenced'

def shadowed(value: NotInNamespace):
    return value

def entry(shadowed):
    return middle(shadowed)

def only_for_stubbed():
    return 'production dependency'

def stubbed():
    return only_for_stubbed()

def uses_stub():
    return stubbed()

@functools.cache
def decorated():
    return 'decorated'

@functools.total_ordering
class DecoratedClass:
    pass

def uses_decorated_and_constant():
    return decorated(), DecoratedClass, CONSTANT
'''


@pytest.fixture
def definitions_source(tmp_path):
    path = tmp_path / 'module_under_test.py'
    path.write_text(textwrap.dedent(SOURCE), encoding='utf-8')
    return path


def source_definitions_user_names(ns):
    return [name for name in ns if not name.startswith('__')]


def test_source_definitions_add_unlisted_helpers_transitively(definitions_source):
    ns = exec_source_definitions(definitions_source, {'entry'}, {})
    assert ns['entry'](1) == 4
    # Source order; a parameter that merely shares a module-level name does not pull that def in.
    assert source_definitions_user_names(ns) == ['leaf', 'middle', 'entry']


def test_source_definitions_never_replace_namespace_stubs(definitions_source):
    ns = exec_source_definitions(definitions_source, {'uses_stub'}, {'stubbed': lambda: 'stub'})
    assert ns['uses_stub']() == 'stub'
    assert 'only_for_stubbed' not in ns


def test_source_definitions_skip_decorated_and_assignments(definitions_source):
    ns = exec_source_definitions(definitions_source, {'uses_decorated_and_constant'}, {})
    assert source_definitions_user_names(ns) == ['uses_decorated_and_constant']
    with pytest.raises(NameError, match="'decorated'"):
        ns['uses_decorated_and_constant']()

    # Listing them explicitly still binds them.
    ns = exec_source_definitions(definitions_source, {'uses_decorated_and_constant', 'CONSTANT', 'decorated'},
                                 {'functools': functools, 'DecoratedClass': object})
    assert ns['uses_decorated_and_constant']() == ('decorated', object, 3)


@pytest.mark.parametrize('require,names,ok', [
    ('all', {'leaf', 'missing'}, False),
    ('once', {'leaf', 'missing'}, False),
    ('all', {'leaf', 'CONSTANT'}, True),
    ('once', {'leaf', 'CONSTANT'}, True),
])
def test_source_definitions_require_listed_names(definitions_source, require, names, ok):
    if ok:
        exec_source_definitions(definitions_source, names, {}, require=require)
    else:
        with pytest.raises(AssertionError):
            exec_source_definitions(definitions_source, names, {}, require=require)
