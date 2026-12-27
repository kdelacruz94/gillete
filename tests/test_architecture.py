"""The shape of the code: what may import what. docs/architecture.md explains why."""
import ast
from importlib import import_module
from pathlib import Path
import re

from PySide6.QtCore import QObject

from gillete.mapping_view import MODEL_NAMES
from gillete.model import CONTROL_NAMES, CONTROLS, MODELS

ROOT = Path(__file__).resolve().parents[1] / 'src/gillete'


def name(path):
    parts = path.relative_to(ROOT).with_suffix('').parts
    return '.'.join(parts[:-1] if parts[-1] == '__init__' else parts)


MODULES = {name(path): path for path in ROOT.rglob('*.py')}


def imported(module, node):
    """The gillete modules one import statement names, as dotted names below the package."""
    if isinstance(node, ast.Import):
        return {alias.name.removeprefix('gillete.') for alias in node.names if alias.name.startswith('gillete.')}
    if not isinstance(node, ast.ImportFrom):
        return set()
    if node.level:
        package = module.split('.') if MODULES[module].stem == '__init__' and module else module.split('.')[:-1]
        base = package[:len(package) - node.level + 1]
    elif node.module and node.module.split('.')[0] == 'gillete':
        base = []
    else:
        return set()
    base += [part for part in (node.module or '').split('.') if part and part != 'gillete']
    inside = {'.'.join([*base, alias.name]) for alias in node.names} & set(MODULES)
    return inside or {'.'.join(base)}


def graph():
    return {module: {target for node in ast.walk(ast.parse(path.read_text()))
                     for target in imported(module, node) if target and target in MODULES}
            for module, path in MODULES.items()}


GRAPH = graph()


def reachable(start):
    seen, todo = set(), [start]
    while todo:
        module = todo.pop()
        if module not in seen:
            seen.add(module)
            todo += GRAPH[module]
    return seen


def test_the_import_graph_is_read_correctly():
    assert 'supervisor' in GRAPH['service'] and 'model' in reachable('service')
    assert 'lab.control_validation' in GRAPH['lab.control_pad'] and 'mouse_state' in GRAPH['lab.dpi_sensor_probe']


def test_no_module_imports_itself_through_others():
    # Local imports count too: one inside a function hides a cycle, it does not remove it.
    cycles = {module for module, targets in GRAPH.items() if any(module in reachable(target) for target in targets)}
    assert not cycles


def test_nothing_that_ships_as_a_feature_depends_on_the_hands_on_checks():
    users = {module for module, targets in GRAPH.items()
             if not module.startswith('lab') and any(target.startswith('lab') for target in targets)}
    assert not users


def test_the_guide_to_the_code_names_every_module():
    text = (ROOT.parents[1] / 'docs/architecture.md').read_text()
    named = set(re.findall(r'`([a-z0-9_*]+)(?:\.[\w.]+)?`', text))
    missing = [module for module in MODULES if module and not module.startswith('lab')
               and module not in named and module != '_build'  # The build adds that one: its commit.
               and not module.startswith('gui_native_')]
    assert not missing and 'gui_native_*' in named
    gone = [word for word in named if word.startswith(('gui_', 'native_', 'profile_', 'macro_', 'mouse_', 'device_'))
            and word not in {*MODULES, 'gui_native_*'} and not (ROOT.parents[1] / f'tests/{word}.py').exists()]
    assert not gone


def test_no_test_file_is_another_one_s_library():
    # What several of them use is in the *_helpers modules, so a test file can change without breaking another.
    tests = Path(__file__).resolve().parent
    names = {path.stem for path in tests.glob('test_*.py')}
    borrowed = {(path.name, module) for path in tests.glob('*.py') for node in ast.walk(ast.parse(path.read_text()))
                for module in ([node.module] if isinstance(node, ast.ImportFrom)
                               else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
                if module in names}
    assert not borrowed


def test_only_the_command_line_and_the_hands_on_checks_are_programs():
    # An experiment that the app shares code with is changed as an experiment, and breaks the app.
    programs = {module for module, path in MODULES.items() if '__main__' in path.read_text()}
    assert {module for module in programs if not module.startswith('lab.')} == {'cli'}


def test_the_service_never_loads_the_window_toolkit():
    # The daemon must run, and be tested, without a display.
    def uses_qt(module):
        return any('PySide6' in ((getattr(node, 'module', None) or '') if isinstance(node, ast.ImportFrom)
                                 else ' '.join(alias.name for alias in node.names))
                   for node in ast.walk(ast.parse(MODULES[module].read_text()))
                   if isinstance(node, (ast.Import, ast.ImportFrom)))
    assert not {module for module in reachable('service') if uses_qt(module)}


def test_modules_stay_small_enough_to_read():
    # Not a target: a prompt to split before one file collects several jobs again.
    lengths = {module: len(path.read_text().splitlines()) for module, path in MODULES.items()}
    assert {module: length for module, length in lengths.items() if length > 1200} == {}


def test_every_table_is_one_that_tab_can_leave():
    # A plain QTableWidget keeps the keyboard focus: Tab only moves between its cells.
    plain = {module for module, path in MODULES.items() if module != 'gui_widgets'
             for node in ast.walk(ast.parse(path.read_text()))
             if isinstance(node, (ast.Name, ast.alias)) and 'QTableWidget' in (getattr(node, 'id', ''), getattr(node, 'name', ''))}
    assert not plain


def test_buttons_and_mice_have_one_name_each():
    """A name made from the key ("Dpi Up") differs from the one everywhere else ("DPI up")."""
    assert set(CONTROL_NAMES) == CONTROLS and set(MODEL_NAMES) == set(MODELS)
    made_up = [f'{module}:{node.lineno}' for module, path in MODULES.items() if not module.startswith('lab')
               for node in ast.walk(ast.parse(path.read_text()))
               if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'replace'
               and ast.unparse(node).endswith((".replace('_', ' ')", ".replace('_', '-')"))
               and ast.unparse(node.func.value).split('.')[-1] in ('control', 'model', 'm', 'selected')]
    assert made_up == []


def test_no_widget_hides_a_method_of_its_qt_class():
    """Shared code calls widget.window() on whatever it is given; an attribute of that name is not callable."""
    hidden = {}
    for module, path in MODULES.items():
        if not module.startswith('gui'):
            continue
        namespace = vars(import_module('gillete.' + module))
        for node in ast.parse(path.read_text()).body:
            widget = namespace[node.name] if isinstance(node, ast.ClassDef) else None
            if widget is None or not issubclass(widget, QObject):
                continue
            base = next(parent for parent in widget.__mro__ if parent.__module__.startswith('PySide6'))
            assigned = {target.attr for target in ast.walk(node) if isinstance(target, ast.Attribute)
                        and isinstance(target.ctx, ast.Store) and isinstance(target.value, ast.Name) and target.value.id == 'self'}
            if names := sorted(name for name in assigned if hasattr(base, name)):
                hidden[widget.__name__] = names
    assert hidden == {}
