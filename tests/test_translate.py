"""Run each translator on a small file, with a stand-in for the Nativ API."""
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


class FakeNativ:
    calls = []

    def translate_batch(self, texts, **options):
        FakeNativ.calls.append((list(texts), options))
        return [SimpleNamespace(translated_text=f"[{text}]") for text in texts]

    def close(self):
        pass


@pytest.fixture
def run(tmp_path, monkeypatch):
    FakeNativ.calls = []

    def translate(script, name, content):
        module = importlib.import_module(script)
        monkeypatch.setattr(module, "Nativ", FakeNativ)
        (tmp_path / name).write_text(content, encoding="utf-8")
        monkeypatch.setattr(sys, "argv", [
            script, "--source-file", str(tmp_path / name),
            "--output-file", str(tmp_path / "out"), "--target-language", "French",
        ])
        module.main()
        return (tmp_path / "out").read_text(encoding="utf-8")

    return translate


def test_json_keys_can_contain_dots_and_brackets(run):
    source = {"home.title": "Hi", "a": {"b.c": ["One", {"d[0]": "Two"}]}, "n": 1, "empty": ""}
    assert json.loads(run("translate_json", "en.json", json.dumps(source))) == {
        "home.title": "[Hi]", "a": {"b.c": ["[One]", {"d[0]": "[Two]"}]}, "n": 1, "empty": "",
    }
    texts, options = FakeNativ.calls[0]
    assert texts == ["Hi", "One", "Two"] and options["shared_context"] is True


def test_yaml_keeps_its_order(run):
    yaml = pytest.importorskip("yaml")
    out = run("translate_yaml", "en.yml", "en:\n  zebra: Z\n  apple.pie: A\n")
    assert yaml.safe_load(out) == {"en": {"zebra": "[Z]", "apple.pie": "[A]"}}
    assert out.index("zebra") < out.index("apple")


def test_po_quotes_plurals_and_neighbours(run):
    out = run("translate_po", "en.po", r'''msgid ""
msgstr "Language: en\n"

msgid "Say \"hi\"\n"
msgstr ""

msgid "%d item"
msgid_plural "%d items"
msgstr[0] ""
msgstr[1] ""

msgid "Next"
msgstr ""
''')
    assert r'msgstr "[Say \"hi\"\n]"' in out
    assert 'msgid "Next"\nmsgstr "[Next]"' in out
    assert 'msgstr[0] ""' in out and 'msgstr "Language: en\\n"' in out
    assert FakeNativ.calls[0][0] == ['Say "hi"\n', "Next"]


def test_plain_text(run):
    assert run("translate_lines", "en.txt", "One\n\nTwo\n") == "[One]\n\n[Two]\n"
