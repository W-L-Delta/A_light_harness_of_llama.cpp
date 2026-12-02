# -*- coding: utf-8 -*-
"""模块引用守卫（拆分后最容易踩的坑）：

1. `from X import name` 的每个 name 在目标模块里真的存在（facade 漏导出 / 改名后漏改导入）
2. `api/*.py` 里的 `A.<name>` / `h._<name>` 真的存在（路由依赖 app / Handler 的属性）
3. 函数体里引用的全局名字能解析（拆分时漏 import —— 这类只有跑到那行才 NameError）

这三类问题在 2026-12 的大拆分里都出现过（`time` 漏 import、facade 漏导出、路由属性改名），
所以固化成测试。
"""
import ast
import builtins
import importlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
sys.path.insert(0, str(PANEL))

LOCAL_ROOTS = {
    "config", "core", "trust", "models", "api", "tools", "i18n",
    "ctl", "ops", "httpbase", "modelcards", "modelsidecar", "modelnames",
}
BUILTINS = set(dir(builtins)) | {
    "__name__", "__file__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__",
}


def iter_modules():
    for p in sorted(PANEL.rglob("*.py")):
        rel = p.relative_to(PANEL)
        if "__pycache__" in rel.parts:
            continue
        mod = ".".join(rel.with_suffix("").parts)
        if mod == "__init__":
            mod = ""
        yield p, mod


def import_quiet(mod):
    try:
        return importlib.import_module(mod)
    except Exception:  # noqa: BLE001 —— 导入失败由别的检查负责，这里只跳过
        return None


class ImportResolutionTest(unittest.TestCase):
    def test_from_import_names_exist(self):
        missing = []
        checked = 0
        for path, mod in iter_modules():
            if not mod:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                target = node.module or ""
                if node.level:
                    base = mod.rsplit(".", node.level)[0] if mod.count(".") >= node.level else ""
                    target = (base + "." + target).strip(".")
                if target.split(".")[0] not in LOCAL_ROOTS:
                    continue
                target_mod = import_quiet(target) if target else None
                if target_mod is None:
                    continue
                checked += 1
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    if not hasattr(target_mod, alias.name):
                        missing.append(f"{path.relative_to(PANEL)}:{node.lineno} "
                                       f"{target}.{alias.name}")
        self.assertGreater(checked, 100, "应该检查到上百条本地 import，脚本逻辑可能失效了")
        self.assertEqual(missing, [], "这些 import 的目标名字不存在：\n  " + "\n  ".join(missing))


class ApiAttributeTest(unittest.TestCase):
    def test_api_references_exist(self):
        import app  # noqa: E402

        api_files = sorted((PANEL / "api").glob("*.py"))
        app_names, handler_names = set(), set()
        for p in api_files:
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "A"):
                    app_names.add(node.attr)
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "h"):
                    handler_names.add(node.attr)
        self.assertGreater(len(app_names), 30, "应该扫到几十个 A.xxx 引用")
        bad = [f"A.{n}" for n in sorted(app_names) if not hasattr(app, n)]
        bad += [f"h.{n}" for n in sorted(handler_names)
                if n.startswith("_") and not hasattr(app.Handler, n)]
        self.assertEqual(bad, [], "路由引用的属性不存在：\n  " + "\n  ".join(bad))


def _collect_locals(fn_node, into):
    """Python 的局部变量是静态的：函数里任何位置赋值的名字都算局部。"""
    a = fn_node.args
    for arg in list(getattr(a, "posonlyargs", [])) + a.args + a.kwonlyargs:
        into.add(arg.arg)
    if a.vararg:
        into.add(a.vararg.arg)
    if a.kwarg:
        into.add(a.kwarg.arg)

    class V(ast.NodeVisitor):
        def visit_Name(self, n):
            if isinstance(n.ctx, (ast.Store, ast.Del)):
                into.add(n.id)

        def visit_FunctionDef(self, n):
            into.add(n.name)
            self.generic_visit(n)

        def visit_AsyncFunctionDef(self, n):
            into.add(n.name)
            self.generic_visit(n)

        def visit_ClassDef(self, n):
            into.add(n.name)
            self.generic_visit(n)

        def visit_Import(self, n):
            for al in n.names:
                into.add((al.asname or al.name).split(".")[0])

        def visit_ImportFrom(self, n):
            for al in n.names:
                into.add(al.asname or al.name)

        def visit_ExceptHandler(self, n):
            if n.name:
                into.add(n.name)
            self.generic_visit(n)

        def visit_comprehension(self, n):
            self.visit(n.target)
            self.generic_visit(n)

    V().visit(fn_node)


def _check_undefined(fn_node, outer, module_names, path, modname, problems):
    local = set()
    _collect_locals(fn_node, local)
    visible = set(outer) | local | module_names | BUILTINS

    def walk(node, visible_now):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                _check_undefined(child, set(outer) | local, module_names, path, modname, problems)
                continue
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                if child.id not in visible_now:
                    problems.append(f"{path.relative_to(PANEL)}:{child.lineno} "
                                    f"{modname}(): {child.id}")
            walk(child, visible_now)

    walk(fn_node, visible)


class UndefinedGlobalTest(unittest.TestCase):
    def test_no_undefined_globals(self):
        problems = []
        functions = 0
        for path, mod in iter_modules():
            if not mod:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            module_names = set()
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    module_names.add(node.name)
                elif isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            module_names.add(t.id)
                        elif isinstance(t, ast.Tuple):
                            module_names.update(e.id for e in t.elts if isinstance(e, ast.Name))
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    module_names.add(node.target.id)
                elif isinstance(node, ast.Import):
                    for al in node.names:
                        module_names.add((al.asname or al.name).split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for al in node.names:
                        module_names.add(al.asname or al.name)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    functions += 1
                    _check_undefined(node, set(), module_names, path, mod, problems)
        self.assertGreater(functions, 250, "应该检查到几百个函数")
        self.assertEqual(problems, [], "函数里引用了未定义的名字（漏 import？）：\n  "
                         + "\n  ".join(problems))


if __name__ == "__main__":
    unittest.main()
