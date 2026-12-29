"""Run the action twice on small projects, with a stand-in for the Nativ API."""
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import polib
import pytest
import yaml
from nativ import NativError

sys.path.insert(0, str(Path(__file__).parent.parent))
import localize

RAILS = {"source_path": "config/locales", "file_pattern": "en.yml", "output_dir": "config/locales", "target_languages": "French,German"}


class FakeNativ:
    """Translates "Save" to "[French] Save", and forgets what is in ``loses``."""

    def __init__(self, loses="", fails_after=None, error=None):
        self.calls, self.loses, self.fails_after = [], loses, fails_after
        self.error = error or NativError("Not enough credits")

    def translate_batch(self, texts, language, **options):
        if self.fails_after is not None and len(self.calls) >= self.fails_after:
            raise self.error
        self.calls.append((list(texts), language, options))
        return [SimpleNamespace(translated_text=f"[{language}] {text.replace(self.loses, '') if self.loses else text}") for text in texts]

    @property
    def sent(self):
        return [text for texts, _, _ in self.calls for text in texts]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("GITHUB_OUTPUT", "GITHUB_EVENT_PATH"):
        monkeypatch.delenv(name, raising=False)

    def push(settings, files=(), client=None):
        """Save files, run the action, and return the stand-in with what was sent to it."""
        for name, content in dict(files).items():
            Path(name).parent.mkdir(parents=True, exist_ok=True)
            Path(name).write_text(content, encoding="utf-8")
        client = client or FakeNativ()
        client.code, client.changed = localize.run(settings, client)
        return client

    return push


def read(name):
    text = Path(name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else yaml.safe_load(text)


def rails(**strings):
    return yaml.safe_dump({"en": strings}, sort_keys=False)


def test_second_push_pays_for_new_strings_only_and_keeps_reviewed_ones(project):
    strings = {f"key_{number}": f"Text number {number}" for number in range(42)} | {"hello": "Hello %{name}"}
    first = project(RAILS, {"config/locales/en.yml": rails(**strings)})
    assert len(first.sent) == 86 and first.code == 0
    reviewed = read("config/locales/french/en.yml")
    reviewed["fr"]["key_1"] = "Relu par Marie"
    second = project(RAILS, {"config/locales/french/en.yml": yaml.safe_dump(reviewed, sort_keys=False),
                             "config/locales/en.yml": rails(**strings, added="A new string")})
    assert second.sent == ["A new string", "A new string"]
    french = read("config/locales/french/en.yml")["fr"]
    assert french["key_1"] == "Relu par Marie" and french["added"] == "[French] A new string" and len(french) == 44
    third = project(RAILS)
    assert (third.sent, third.changed) == ([], [])


def test_top_key_is_the_language_of_the_file(project):
    project({**RAILS, "target_languages": "French, pt-BR, Brazilian Portuguese"}, {"config/locales/en.yml": rails(save="Save")})
    assert read("config/locales/french/en.yml") == {"fr": {"save": "[French] Save"}}
    assert read("config/locales/pt-br/en.yml") == {"pt-BR": {"save": "[Portuguese (Brazil)] Save"}}
    assert read("config/locales/brazilian-portuguese/en.yml") == {"pt-BR": {"save": "[Brazilian Portuguese] Save"}}


def test_files_from_older_versions_keep_their_translations_and_get_the_right_key(project):
    push = project({**RAILS, "target_languages": "French"},
                   {"config/locales/en.yml": rails(save="Save", next="Next"), "config/locales/french/en.yml": rails(save="Enregistrer")})
    assert push.sent == ["Next"]
    assert read("config/locales/french/en.yml") == {"fr": {"save": "Enregistrer", "next": "[French] Next"}}


def test_changed_source_text_is_translated_again(project):
    project(RAILS, {"config/locales/en.yml": rails(trial="Free for 7 days", save="Save")})
    push = project({**RAILS, "target_languages": "French"}, {"config/locales/en.yml": rails(trial="Free for 14 days", save="Save")})
    assert push.sent == ["Free for 14 days"]
    assert read("config/locales/french/en.yml")["fr"]["trial"] == "[French] Free for 14 days"
    # German ran in another workflow. It still knows that it is behind.
    assert project({**RAILS, "target_languages": "German"}).sent == ["Free for 14 days"]


@pytest.mark.parametrize("text, lost", [("Hello %{name}", "%{name}"), ("Hi %(name)s", "%(name)s"), ("%<price>.2f euros", "%<price>.2f"), ("Hi {{name}}", "{{name}}"), ("%d left", "%d")])
def test_translation_that_lost_a_placeholder_is_not_saved(project, capsys, text, lost):
    push = project({**RAILS, "target_languages": "French"}, {"config/locales/en.yml": rails(hello=text, save="Save")}, FakeNativ(loses=lost))
    assert read("config/locales/french/en.yml") == {"fr": {"save": "[French] Save"}} and push.code == 0
    printed = capsys.readouterr().out
    assert "::warning file=config/locales/french/en.yml::" in printed and f"hello (it lost {lost})".replace("%", "%25") in printed
    assert project({**RAILS, "target_languages": "French"}).sent == [text]
    assert read("config/locales/french/en.yml")["fr"]["hello"] == f"[French] {text}"


def test_percent_sign_of_a_ruby_placeholder_counts():
    assert localize.problem("Hello %{name}", "Bonjour {name}") and not localize.problem("Hello %{name}", "Bonjour %{name}")


@pytest.mark.parametrize("text, translation", [
    ("Get 20%<br>off", "Obtenez 20 %<br>de réduction"),
    ("Save 50%<strong>today</strong>", "50 %<strong>aujourd'hui</strong>"),
    ("%<b>big</b> sale", "%<b>grandes</b> soldes"),
])
def test_a_tag_after_a_percent_sign_is_not_a_ruby_placeholder(text, translation):
    assert localize.problem(text, translation) is None
    assert localize.problem("Pay %<b>s", "Payez") == "it lost %<b>s"


def test_old_translation_stays_until_a_good_one_replaces_it(project):
    french = {**RAILS, "target_languages": "French"}
    project(french, {"config/locales/en.yml": rails(hello="Hello %{name}")})
    project(french, {"config/locales/en.yml": rails(hello="Welcome %{name}")}, FakeNativ(loses="%{name}"))
    assert read("config/locales/french/en.yml")["fr"]["hello"] == "[French] Hello %{name}"
    assert project(french).sent == ["Welcome %{name}"]


def test_codes_and_formats_are_copied_without_paying(project):
    source = "en:\n  date:\n    order: [':year', ':month']\n    format: '%d %B %Y'\n  count: 3\n  yes_no: ['Yes', 'No']\n"
    push = project({**RAILS, "target_languages": "French"}, {"config/locales/en.yml": source})
    assert push.sent == ["Yes", "No"]
    assert read("config/locales/french/en.yml")["fr"]["date"] == {"order": [":year", ":month"], "format": "%d %B %Y"}
    assert read("config/locales/french/en.yml")["fr"]["count"] == 3


def test_words_that_yaml_reads_as_booleans_stay_words(project, monkeypatch):
    monkeypatch.setattr(FakeNativ, "translate_batch", lambda self, texts, language, **options: [SimpleNamespace(translated_text="No") for _ in texts])
    project({**RAILS, "target_languages": "Spanish"}, {"config/locales/en.yml": "en:\n  'no': 'No'\n"})
    assert read("config/locales/spanish/en.yml") == {"es": {"no": "No"}}


def test_output_path_and_extra_plural_forms(project):
    settings = {"source_path": "config/locales/en.yml", "output_path": "config/locales/{lang}.yml", "target_languages": "pl"}
    source = "en:\n  items:\n    one: 1 item\n    other: '%{count} items'\n"
    project(settings, {"config/locales/en.yml": source})
    polish = read("config/locales/pl.yml")
    polish["pl"]["items"]["few"] = "%{count} rzeczy"
    push = project(settings, {"config/locales/pl.yml": yaml.safe_dump(polish), "config/locales/en.yml": source + "  save: Save\n"})
    assert push.sent == ["Save"] and read("config/locales/pl.yml")["pl"]["items"]["few"] == "%{count} rzeczy"
    assert Path("config/locales/.nativ.lock").exists()
    assert project({**settings, "output_path": "config/locales/en.yml"}).code == 1


def test_own_output_is_never_read_as_a_source(project):
    everything = {**RAILS, "file_pattern": "*.yml"}
    project(everything, {"config/locales/en.yml": rails(save="Save")})
    push = project({**everything, "target_languages": "French"}, {"config/locales/en.yml": rails(save="Save", next="Next")})
    assert push.sent == ["Next"], "the German file is not a source, even when German is no longer asked for"


def test_a_translated_folder_can_be_the_source_of_another_language(project):
    project({"source_path": "locales/en", "target_languages": "French"}, {"locales/en/app.json": '{"a": "Hi"}'})
    push = project({"source_path": "locales/french", "source_language": "French", "target_languages": "fr-CA"})
    assert push.sent == ["[French] Hi"] and read("locales/fr-ca/app.json") == {"a": "[French (Canada)] [French] Hi"}


def test_two_languages_never_share_a_file(project, capsys):
    settings = {"source_path": "locales/en", "output_path": "locales/{name}", "target_languages": "French,German"}
    push = project(settings, {"locales/en/app.json": '{"a": "Hi"}'})
    assert push.code == 1 and push.sent == [] and "Use {lang}" in capsys.readouterr().out


def test_files_with_the_same_name_keep_their_folders(project):
    settings = {"source_path": "locales/en", "target_languages": "French"}
    project(settings, {"locales/en/shop/a.json": '{"a": "Shop"}', "locales/en/blog/a.json": '{"a": "Blog"}', "locales/en/menu/b.json": '{"b": "Menu"}'})
    assert read("locales/french/shop/a.json") == {"a": "[French] Shop"} and read("locales/french/blog/a.json") == {"a": "[French] Blog"}
    assert read("locales/french/b.json") == {"b": "[French] Menu"}


def test_json_keeps_order_types_and_indentation(project):
    source = {"home.title": "Hi", "a": {"b.c": ["One", {"d[0]": "Two"}]}, "n": 1, "empty": "", "none": None}
    settings = {"source_path": "locales/en", "target_languages": "French"}
    push = project(settings, {"locales/en/app.json": json.dumps(source, indent=4)})
    assert push.sent == ["Hi", "One", "Two"] and push.calls[0][2]["shared_context"] is True
    assert push.calls[0][2]["target_language_code"] == "fr" and "home.title" in push.calls[0][2]["context_list"]
    assert read("locales/french/app.json") == {"home.title": "[French] Hi", "a": {"b.c": ["[French] One", {"d[0]": "[French] Two"}]}, "n": 1, "empty": "", "none": None}
    text = Path("locales/french/app.json").read_text()
    assert '\n    "home.title"' in text and text.endswith("}\n")


def test_force_translates_everything_again(project):
    settings = {"source_path": "locales/en", "target_languages": "French"}
    project(settings, {"locales/en/app.json": '{"a": "One", "b": "Two"}'})
    assert project({**settings, "force": "true"}).sent == ["One", "Two"]


def test_flutter_files(project):
    settings = {"source_path": "lib/l10n/app_en.arb", "output_path": "lib/l10n/app_{locale}.arb", "target_languages": "pt-BR"}
    project(settings, {"lib/l10n/app_en.arb": json.dumps({"@@locale": "en", "hi": "Hi {name}", "@hi": {"description": "Greeting"}})})
    assert json.loads(Path("lib/l10n/app_pt_BR.arb").read_text()) == {"@@locale": "pt_BR", "hi": "[Portuguese (Brazil)] Hi {name}"}


PO = r'''# Shop
msgid ""
msgstr ""
"Language: en\n"
"Content-Type: text/plain; charset=UTF-8\n"

#: app.py:1
msgid "Say \"hi\"\n"
msgstr ""

#, python-format
msgid "%d item"
msgid_plural "%d items"
msgstr[0] ""
msgstr[1] ""

msgctxt "button"
msgid "Next"
msgstr ""

#, python-format
msgid "Hi %(name)s"
msgstr ""
'''


def test_po_keeps_reviewed_plural_and_context_and_says_its_language(project):
    settings = {"source_path": "locale/en/LC_MESSAGES", "file_pattern": "*.po", "output_path": "locale/{locale}/LC_MESSAGES/{name}", "target_languages": "French"}
    first = project(settings, {"locale/en/LC_MESSAGES/django.po": PO}, FakeNativ(loses="%(name)s"))
    target = Path("locale/fr/LC_MESSAGES/django.po")
    assert first.sent == ['Say "hi"\n', "Next", "Hi %(name)s"]
    french = polib.pofile(str(target))
    assert french.metadata["Language"] == "fr" and french.find("Hi %(name)s").msgstr == ""
    assert french.find('Say "hi"\n').msgstr == '[French] Say "hi"\n' and french.find('Say "hi"\n').occurrences == [("app.py", "1")]
    french.find("Next", msgctxt="button").msgstr = "Suivant"
    french.find("%d item").msgstr_plural = {0: "%d article", 1: "%d articles"}
    french.save(str(target))
    second = project(settings, {"locale/en/LC_MESSAGES/django.po": PO + '\nmsgid "Save"\nmsgstr ""\n'})
    assert second.sent == ["Hi %(name)s", "Save"]
    french = polib.pofile(str(target))
    assert french.find("Next", msgctxt="button").msgstr == "Suivant"
    assert french.find("%d item").msgstr_plural == {0: "%d article", 1: "%d articles"}
    before = target.read_text()
    assert project(settings).changed == [] and target.read_text() == before


def test_po_uses_the_sources_own_wording_and_replaces_fuzzy_guesses(project):
    settings = {"source_path": "en.po", "output_path": "{lang}.po", "target_languages": "French"}
    project(settings, {"en.po": 'msgid ""\nmsgstr "Language: en\\n"\n\nmsgid "home_title"\nmsgstr "Welcome"\n',
                       "fr.po": 'msgid ""\nmsgstr "Language: fr\\n"\n\n#, fuzzy\nmsgid "home_title"\nmsgstr "Maison"\n'})
    entry = polib.pofile("fr.po").find("home_title")
    assert entry.msgstr == "[French] Welcome" and not entry.fuzzy
    push = project(settings, {"en.po": 'msgid ""\nmsgstr "Language: en\\n"\n\nmsgid "home_title"\nmsgstr "Welcome back"\n'})
    assert push.sent == ["Welcome back"]


def test_text_keeps_reviewed_lines(project):
    settings = {"source_path": "en.txt", "output_dir": "out", "target_languages": "French"}
    project(settings, {"en.txt": "One\n\nTwo\nThree\n"})
    assert Path("out/french/en.txt").read_text() == "[French] One\n\n[French] Two\n[French] Three\n"
    push = project(settings, {"out/french/en.txt": "[French] One\n\nDeux\n[French] Three\n", "en.txt": "One\n\nNew\n\nTwo\nThree!\n"})
    assert push.sent == ["New", "Three!"]
    assert Path("out/french/en.txt").read_text() == "[French] One\n\n[French] New\n\nDeux\n[French] Three!\n"


def test_paid_work_is_saved_when_a_later_request_fails(project, capsys):
    settings = {"source_path": "locales/en", "target_languages": "French"}
    source = json.dumps({f"k{number}": f"Text {number}" for number in range(510)})
    push = project(settings, {"locales/en/app.json": source}, FakeNativ(fails_after=1))
    assert push.code == 1 and len(read("locales/french/app.json")) == 500
    assert "::error::Not enough credits" in capsys.readouterr().out
    push = project(settings)
    assert push.sent == [f"Text {number}" for number in range(500, 510)]
    assert push.calls[0][2]["context_list"] == [f"k{number}" for number in range(500, 510)]
    push = project(settings, {"locales/en/app.json": '{"new": "New"}'}, FakeNativ(fails_after=0, error=httpx.ReadTimeout("")))
    assert push.code == 1 and "could not be reached (ReadTimeout)" in capsys.readouterr().out


def test_broken_target_file_is_not_replaced(project, capsys):
    settings = {"source_path": "locales/en", "target_languages": "French"}
    push = project(settings, {"locales/en/app.json": '{"a": "One"}', "locales/french/app.json": '{"a": "Un",}'})
    assert push.code == 1 and push.sent == [] and Path("locales/french/app.json").read_text() == '{"a": "Un",}'
    assert "::error::locales/french/app.json cannot be read" in capsys.readouterr().out


def test_first_run_without_a_lock_file_asks_git_what_changed(project, tmp_path, monkeypatch):
    def git(*arguments):
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    settings = {"source_path": "locales/en", "target_languages": "French"}
    Path("locales/en").mkdir(parents=True), Path("locales/french").mkdir()
    Path("locales/en/app.json").write_text('{"a": "Old", "b": "Same"}')
    Path("locales/french/app.json").write_text('{"a": "Ancien", "b": "Pareil"}')
    git("init", "-q"), git("add", "."), git("commit", "-qm", "one")
    (tmp_path / "event.json").write_text(json.dumps({"before": git("rev-parse", "HEAD")}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    push = project(settings, {"locales/en/app.json": '{"a": "New", "b": "Same"}'})
    assert push.sent == ["New"] and read("locales/french/app.json") == {"a": "[French] New", "b": "Pareil"}


def test_outputs_and_unknown_language(project, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    project({**RAILS, "target_languages": "French, Klingon"}, {"config/locales/en.yml": rails(save="Save")})
    assert (tmp_path / "output").read_text() == "files_translated=2\nstrings_translated=2\nlanguages=French,Klingon\n"
    assert read("config/locales/klingon/en.yml") == {"en": {"save": "[Klingon] Save"}} and "'Klingon' has no language code" in capsys.readouterr().out
    project({"source_path": "app.json", "output_dir": "out", "target_languages": "Klingon"}, {"app.json": '{"a": "Hi"}'})
    assert "language code" not in capsys.readouterr().out, "a flat file has no code inside"
    assert project({**RAILS, "source_path": "nowhere"}).code == 1


def test_inputs_match_the_action_file():
    root = Path(__file__).parent.parent
    inputs = set(yaml.safe_load((root / "action.yml").read_text())["inputs"])
    shell = {name.lower() for name in re.findall(r"INPUT_([A-Z_]+)", (root / "entrypoint.sh").read_text())}
    python = re.findall(r'"([a-z_]+)"', (root / "localize.py").read_text().split("names = (")[1].split(")")[0])
    assert inputs == {*shell, *python, "api_key"}
    readme = (root / "README.md").read_text()
    assert all(f"`{name}`" in readme for name in inputs)
