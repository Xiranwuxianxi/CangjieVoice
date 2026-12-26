"""每个文件里用到的名字，都得有地方定义或引进来：漏写一句 import，平时看不出，走到那一行才崩。"""
import builtins
import symtable
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KNOWN = {*dir(builtins), "__file__", "__doc__", "__path__", "__conditional_annotations__"}


def missing(source: str, name: str = "x.py") -> set:
    tables, i = [symtable.symtable(source, name, "exec")], 0
    while i < len(tables):
        tables += tables[i].get_children()
        i += 1
    have = {s.get_name() for s in tables[0].get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    have |= {s.get_name() for t in tables for s in t.get_symbols() if s.is_declared_global() and s.is_assigned()}
    return {s.get_name() for t in tables for s in t.get_symbols() if s.is_referenced() and (s.is_global() and not s.is_local() or t is tables[0])} - have - KNOWN


class NameTests(unittest.TestCase):
    def test_the_check_itself_works(self):
        self.assertEqual({"re"}, missing("import os\ndef f():\n    return re.match(os.sep, '')\n"))
        self.assertEqual(set(), missing("def f(a):\n    global g\n    g = a\n    return [g for b in a if b]\n"))
        self.assertEqual({"os"}, missing("class A:\n    def top(self):\n        return os, self\n"))      # 叫 top 的函数，symtable 会错当成整个文件那一层

    def test_nothing_is_used_without_being_defined(self):
        for p in [*ROOT.glob("*.py"), *(ROOT / "desktop").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]:
            with self.subTest(p.name):
                self.assertEqual(set(), missing(p.read_text("utf-8"), str(p)))


if __name__ == "__main__":
    unittest.main()
