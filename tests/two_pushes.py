"""Prepares and checks the project that CI runs the real action on, twice."""
import json
import subprocess
import sys
from pathlib import Path

import yaml

EN, FR, DE = (Path(f"config/locales/{code}.yml") for code in ("en", "fr", "de"))


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def read(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def git(*arguments):
    return subprocess.run(["git", *arguments], check=True, capture_output=True, text=True).stdout.strip()


def first_push():
    save(EN, {"en": {"hello": "Hello %{name}", "trial": "Free for 7 days", "broken": "It forgets %{name}"}})
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Developer")
    git("config", "user.email", "developer@example.com")
    git("add", ".")
    git("commit", "-qm", "Add English")


def second_push():
    assert read(FR) == {"fr": {"hello": "[French] Hello %{name}", "trial": "[French] Free for 7 days"}}
    assert read(DE)["de"]["hello"] == "[German] Hello %{name}"
    assert git("log", "-1", "--format=%an") == "nativ-bot" and not git("status", "--porcelain")
    save(FR, {"fr": {**read(FR)["fr"], "hello": "Salut %{name}"}})
    save(EN, {"en": {"hello": "Hello %{name}", "trial": "Free for 14 days", "broken": "It forgets %{name}", "save": "Save"}})
    git("add", ".")
    git("commit", "-qm", "Correct the French and change the English")


def check(log):
    assert read(FR) == {"fr": {"hello": "Salut %{name}", "trial": "[French] Free for 14 days", "save": "[French] Save"}}
    assert read(DE)["de"] == {"hello": "[German] Hello %{name}", "trial": "[German] Free for 14 days", "save": "[German] Save"}
    sent = [text for line in Path(log).read_text().splitlines() for text in json.loads(line)["texts"]]
    assert sorted(sent) == sorted(["Hello %{name}", "Free for 7 days", "It forgets %{name}"] * 2 + ["Free for 14 days", "It forgets %{name}", "Save"] * 2)
    assert git("log", "-1", "--format=%an") == "nativ-bot" and not git("status", "--porcelain")
    print("The second run kept the corrected line and sent only what was new, changed or missing.")


if __name__ == "__main__":
    {"first": first_push, "second": second_push, "check": check}[sys.argv[1]](*sys.argv[2:])
