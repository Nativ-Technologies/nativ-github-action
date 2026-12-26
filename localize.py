"""Translate an app's locale files with Nativ, and leave reviewed translations alone.

Reads JSON, ARB, YAML, PO and plain text files. A run sends only the strings that a
translated file is missing, and those whose source text has changed since they were
translated. ``.nativ.lock``, saved with the translations, remembers that text.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import httpx
import polib
import yaml
from nativ import Nativ, NativError
from nativ import _localize as sdk
from nativ._client import _shared_requests

LOCK_NAME = ".nativ.lock"
LOCK_NOTE = (
    "Written by nativ-github-action. It remembers which source text each translation "
    "was made from, so only new and changed strings are translated. Commit this file."
)


class Stop(Exception):
    """Something the person has to change. The message says what."""


# --- Languages ----------------------------------------------------------------

REGIONAL = {
    "american english": "en-US", "us english": "en-US",
    "british english": "en-GB", "uk english": "en-GB",
    "brazilian portuguese": "pt-BR", "european portuguese": "pt-PT",
    "canadian french": "fr-CA", "swiss german": "de-CH", "austrian german": "de-AT",
    "mexican spanish": "es-MX", "latin american spanish": "es-419",
    "european spanish": "es-ES", "castilian spanish": "es-ES",
    "simplified chinese": "zh-CN", "chinese (simplified)": "zh-CN",
    "traditional chinese": "zh-TW", "chinese (traditional)": "zh-TW",
}
REGION_CODES = {name.lower(): code for code, name in reversed(sdk._REGIONS.items())}


@dataclass(frozen=True)
class Language:
    typed: str
    name: str
    code: str | None  # None for a name we have no code for

    @classmethod
    def read(cls, typed: str) -> Language:
        """Accepts ``French``, ``fr``, ``Portuguese (Brazil)`` and ``pt-BR``."""
        typed = typed.strip()
        if typed.lower() in REGIONAL:
            return cls(typed, typed, REGIONAL[typed.lower()])
        code = sdk.language_code(typed)
        with_region = re.fullmatch(r"(.+?) \((.+)\)", typed)
        if with_region:
            base = sdk.language_code(with_region[1])
            region = REGION_CODES.get(with_region[2].lower())
            known = base != with_region[1] and region
            return cls(typed, typed, f"{base}-{region}" if known else None)
        try:
            name = sdk.language_name(code)
        except sdk.LocalizeError:
            return cls(typed, typed, None)
        return cls(typed, name if code == typed else typed, code)

    @property
    def folder(self) -> str:
        return self.typed.lower().replace(" ", "-")

    def owns(self, key: Any) -> bool:
        """Is ``key`` this language's code, as in the ``en:`` at the top of a Rails file?"""
        base = re.split(r"[-_]", self.code or "")[0].lower()
        return bool(base) and isinstance(key, str) and bool(
            re.fullmatch(rf"{base}([-_][A-Za-z0-9]+)*", key, re.IGNORECASE)
        )


# --- Strings ------------------------------------------------------------------

RUBY = re.compile(r"%\{[^{}]*\}|%<(\w+)>[-+ 0#]*\d*(?:\.\d+)?[A-Za-z]")
DATE_PART = re.compile(r"%[-_0^#]?[A-Za-z]")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def take_ruby(text: str) -> tuple[str, set[str]]:
    """The text without Ruby's ``%{name}`` and ``%<price>.2f``, and those it had.

    ``20%<br>off`` and ``20%<b>off</b>`` hold tags, not placeholders.
    """
    found: set[str] = set()

    def take(match: re.Match[str]) -> str:
        name = (match[1] or "").lower()
        if name in ("br", "hr", "img", "wbr") or (name and f"</{name}" in text.lower()):
            return match[0]
        found.add(match[0])
        return " "

    return RUBY.sub(take, text), found


def placeholders(text: str) -> Counter[str]:
    """What the app fills in. The SDK knows every kind except Ruby's."""
    rest, ruby = take_ruby(text)
    found = sdk.placeholders(rest)
    found.update(ruby)
    return found


def problem(text: str, translation: str) -> str | None:
    """Why a translation would break the app, or None."""
    if not translation.strip():
        return "it came back empty"
    before, after = placeholders(text), placeholders(translation)
    lost, added = sorted(before - after), sorted(after - before)
    parts = [f"it {verb} {', '.join(names)}" for verb, names in (("lost", lost), ("added", added)) if names]
    return " and ".join(parts) or None


def has_words(text: str) -> bool:
    """False for ``%{count}``, ``%d/%m/%Y`` and Ruby symbols such as ``:year``."""
    if re.fullmatch(r":\w+", text):
        return False
    return sdk._has_words(DATE_PART.sub("", take_ruby(text)[0]))


@dataclass
class Item:
    key: str
    text: str
    old: str | None = None  # The translation that is already there
    was: str | None = None  # Digest of the text it was made from, when known
    label: str = ""


# --- Files --------------------------------------------------------------------


@dataclass
class Job:
    source: Path
    target: Path
    source_language: Language
    language: Language
    state: Any = None  # What the lock file says about the target
    previous: str | None = None  # The source file before this push


class TreeFile:
    """JSON, ARB and YAML: strings under keys."""

    def __init__(self, job: Job) -> None:
        self.job = job
        self.data, self.root = self._unwrap(self._parse(job.source.read_text("utf-8-sig"), job.source))
        self.original = self._parse(job.target.read_text("utf-8-sig"), job.target) if job.target.exists() else None
        self.existing = self._existing()
        state = job.state
        if state is None and job.previous is not None:
            state = {key: digest(text) for key, text in self._texts(job.previous)}
        self.keys = {}
        self.items = []
        for key, text in sdk._strings(self.data, job.source):
            if not text.strip():
                continue
            name = sdk._dotted(key)
            old = sdk._at(self.existing, key)
            self.keys[name] = key
            self.items.append(Item(name, text, old if isinstance(old, str) and old.strip() else None, (state or {}).get(name)))

    @property
    def new_root(self) -> str | None:
        """``en:`` becomes ``fr:``, because Rails and others go by this key."""
        code = self.job.language.code
        if self.root is None or code is None:
            return self.root
        return code.replace("-", "_") if "_" in self.root else code

    def _parse(self, text: str, path: Path) -> Any:
        try:
            data = yaml.safe_load(text) if path.suffix in (".yml", ".yaml") else json.loads(text)
        except (ValueError, yaml.YAMLError) as error:
            raise Stop(f"{path} cannot be read: {' '.join(str(error).split())}") from None
        return {} if data is None else data

    def _unwrap(self, data: Any) -> tuple[Any, str | None]:
        if isinstance(data, dict) and len(data) == 1:
            root, inside = next(iter(data.items()))
            if isinstance(inside, dict) and self.job.source_language.owns(root):
                return inside, root
        return data, None

    def _texts(self, text: str) -> list[tuple[str, str]]:
        try:
            data, _ = self._unwrap(self._parse(text, self.job.source))
        except Stop:
            return []
        return [(sdk._dotted(key), value) for key, value in sdk._strings(data, self.job.source)]

    def _existing(self) -> Any:
        if self.root is None or not isinstance(self.original, dict):
            return self.original
        # Versions before 1.2 left the source language's key at the top.
        for root in (self.new_root, self.root):
            if isinstance(self.original.get(root), dict):
                return self.original[root]
        return None

    def save(self, done: dict[str, str]) -> bool:
        ours = {key for key, text in sdk._strings(self.data, self.job.source) if text.strip()}
        kept = {self.keys[item.key]: item.old for item in self.items if item.old}
        built = sdk._build(self.data, self.existing, {**kept, **{self.keys[key]: text for key, text in done.items()}}, ours)
        target, source = self.job.target, self.job.source
        if source.suffix == ".arb":
            # Descriptions belong in the source file only.
            old = self.existing if isinstance(self.existing, dict) else {}
            locale = {"@@locale": self.job.language.code.replace("-", "_")} if self.job.language.code else {}
            built = {**locale, **{name: value for name, value in built.items()
                                  if name != "@@locale" and (not name.startswith("@") or name in old)}}
        if self.root is not None:
            others = {name: value for name, value in self.original.items() if name not in (self.root, self.new_root)} if isinstance(self.original, dict) else {}
            built = {self.new_root: built, **others}
        if built == self.original:
            return False
        if source.suffix in (".yml", ".yaml"):
            text = yaml.dump(built, allow_unicode=True, default_flow_style=False, sort_keys=False)
        else:
            style = target if target.exists() else source
            text = json.dumps(built, indent=sdk._indent(style.read_text("utf-8-sig")), ensure_ascii=False) + "\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return True

    def state(self, made_from: dict[str, str]) -> Any:
        return made_from


class PoFile:
    """gettext. Entries with plural forms are left alone: languages differ in how many they need."""

    def __init__(self, job: Job) -> None:
        self.job = job
        source = self._open(job.source)
        texts = self._texts(source)
        if job.target.exists():
            self.po = self._open(job.target)
            self.before: str | None = str(self.po)
            self.po.merge(source)
        else:
            self.po, self.before = self._open(job.source), None
            for entry in self.po:
                entry.msgstr = ""
                entry.msgstr_plural = {form: "" for form in entry.msgstr_plural}
        code = job.language.code
        if code and (self.before is None or job.source_language.owns(self.po.metadata.get("Language", ""))):
            self.po.metadata["Language"] = code.replace("-", "_")
        state = job.state
        if state is None and job.previous is not None:
            state = {key: digest(text) for key, text in self._texts(self._open(job.previous)).items()}
        self.entries = {self._key(entry): entry for entry in self.po if self._key(entry) in texts and not entry.obsolete}
        self.items = [
            Item(key, texts[key], entry.msgstr if entry.msgstr.strip() and not entry.fuzzy else None,
                 (state or {}).get(key), entry.msgid[:60])
            for key, entry in self.entries.items()
        ]

    @staticmethod
    def _open(path: Path | str) -> polib.POFile:
        try:
            text = path.read_text("utf-8-sig") if isinstance(path, Path) else path
            long_lines = any(len(line) > 85 for line in text.splitlines() if line.startswith(('"', "msg")))
            return polib.pofile(str(path), wrapwidth=0 if long_lines else 78)
        except (OSError, ValueError) as error:
            raise Stop(f"{path} cannot be read: {error}") from None

    @staticmethod
    def _key(entry: polib.POEntry) -> str:
        return digest(entry.msgid_with_context)

    def _texts(self, po: polib.POFile) -> dict[str, str]:
        """What to translate: the source file's own wording if it has one, or the msgid."""
        return {self._key(entry): entry.msgstr or entry.msgid for entry in po
                if entry.msgid.strip() and not entry.msgid_plural and not entry.obsolete}

    def save(self, done: dict[str, str]) -> bool:
        for key, text in done.items():
            entry = self.entries[key]
            entry.msgstr = text
            entry.fuzzy = False
            entry.previous_msgid = entry.previous_msgctxt = entry.previous_msgid_plural = None
        if str(self.po) == self.before:
            return False
        self.job.target.parent.mkdir(parents=True, exist_ok=True)
        self.po.save(str(self.job.target))
        return True

    def state(self, made_from: dict[str, str]) -> Any:
        # A msgid is its own source text. Only a file with its own wording needs more.
        return {key: value for key, value in made_from.items() if value != digest(self.entries[key].msgid)}


class TextFile:
    """Any other file, translated line by line."""

    def __init__(self, job: Job) -> None:
        self.job = job
        self.lines = job.source.read_text("utf-8").splitlines()
        numbers = [number for number, line in enumerate(self.lines) if line.strip()]
        now = [digest(self.lines[number]) for number in numbers]
        old: list[str] = []
        if job.target.exists():
            old = [line for line in job.target.read_text("utf-8").splitlines() if line.strip()]
        was = job.state
        if was is None and job.previous is not None:
            was = [digest(line) for line in job.previous.splitlines() if line.strip()]
        if was is None and len(old) == len(now):
            was = now
        self.unchanged = bool(old) and was == now
        self.items = [Item(str(number), self.lines[number], label=f"line {number + 1}") for number in numbers]
        if was is not None and len(was) == len(old):
            for block in SequenceMatcher(None, was, now, autojunk=False).get_matching_blocks():
                for step in range(block.size):
                    item = self.items[block.b + step]
                    item.old, item.was = old[block.a + step], now[block.b + step]
        elif self.unchanged:
            # Someone split or joined lines. Nothing changed in the source, so leave them.
            for item, value in zip(self.items, now):
                item.old, item.was = item.text, value
        elif old:
            warn(job.target, "its lines no longer match the source file, so all of it is translated again")

    def save(self, done: dict[str, str]) -> bool:
        if self.unchanged and not done:
            return False
        lines = list(self.lines)
        for item in self.items:
            # A line that could not be translated stays in the source language.
            lines[int(item.key)] = done.get(item.key) or item.old or item.text
        text = "\n".join(lines) + "\n"
        if self.job.target.exists() and self.job.target.read_text("utf-8") == text:
            return False
        self.job.target.parent.mkdir(parents=True, exist_ok=True)
        self.job.target.write_text(text, encoding="utf-8")
        return True

    def state(self, made_from: dict[str, str]) -> Any:
        return [made_from.get(item.key, "") for item in self.items]


def open_file(job: Job) -> TreeFile | PoFile | TextFile:
    kinds = {".json": TreeFile, ".arb": TreeFile, ".yml": TreeFile, ".yaml": TreeFile, ".po": PoFile}
    return kinds.get(job.source.suffix, TextFile)(job)


# --- One file, one language -----------------------------------------------------


@dataclass
class Result:
    new: int = 0
    changed: int = 0
    kept: int = 0
    saved: bool = False
    left_out: list[str] = field(default_factory=list)
    state: Any = None


def localize(client: Any, job: Job, *, formality: str | None = None, force: bool = False,
             result: Result | None = None) -> Result:
    result = result if result is not None else Result()
    document = open_file(job)
    if job.language.code is None and (getattr(document, "root", None) or job.source.suffix in (".po", ".arb")):
        warn(job.target, f"'{job.language.typed}' has no language code here, so the code inside the file stays as it is. Write it as a code, such as de or pt-BR")
    done: dict[str, str] = {}
    made_from: dict[str, str] = {}
    todo: list[Item] = []
    for item in document.items:
        now = digest(item.text)
        if item.old and not force and item.was in (None, now):
            made_from[item.key] = now
            result.kept += 1
        elif not has_words(item.text):
            done[item.key], made_from[item.key] = item.text, now
        else:
            todo.append(item)
            if item.old and item.was:
                made_from[item.key] = item.was  # Out of date until its translation arrives
    try:
        waiting = iter(todo)
        for group in _shared_requests([item.text for item in todo]):
            items = [next(waiting) for _ in group]
            ruby = any(take_ruby(text)[1] for text in group)
            translations = client.translate_batch(
                group, job.language.name,
                target_language_code=job.language.code,
                source_language=job.source_language.name,
                source_language_code=job.source_language.code,
                context=sdk._context("Keep %{name} placeholders exactly as they are." if ruby else None,
                                     [(item.label or item.key,) for item in items]),
                formality=formality or None,
                shared_context=True,
            )
            for item, translation in zip(items, translations):
                trouble = problem(item.text, translation.translated_text)
                if trouble:
                    result.left_out.append(f"{item.label or item.key} ({trouble})")
                    continue
                done[item.key], made_from[item.key] = translation.translated_text, digest(item.text)
                if item.old:
                    result.changed += 1
                else:
                    result.new += 1
    finally:
        # Keep work that is already paid for, even if a later request failed.
        result.saved = document.save(done)
        result.state = document.state(made_from)
    return result


# --- The whole run ------------------------------------------------------------


def say(command: str, message: str, path: Path | None = None) -> None:
    """Print a warning or an error that GitHub shows on the run's page."""
    message = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    where = f" file={path}" if path else ""
    print(f"::{command}{where}::{message}")


def warn(path: Path, message: str) -> None:
    say("warning", f"{path}: {message}.", path)


def target_for(name: Path, language: Language, output_dir: str, output_path: str) -> Path:
    if not output_path:
        return Path(output_dir) / language.folder / name
    if language.code is None and ("{lang}" in output_path or "{locale}" in output_path):
        raise Stop(f"'{language.typed}' has no language code here. Write it as a code, such as de or pt-BR.")
    code = language.code or ""
    return Path(output_path.replace("{lang}", code).replace("{locale}", code.replace("-", "_"))
                .replace("{language}", language.folder).replace("{name}", str(name)))


def find_sources(source_path: Path, pattern: str) -> dict[Path, Path]:
    """Source files, with the name each one is saved under."""
    if source_path.is_file():
        return {source_path: Path(source_path.name)}
    if not source_path.is_dir():
        raise Stop(f"source_path '{source_path}' does not exist.")
    files = sorted(path for path in source_path.rglob("*") if path.is_file() and not path.is_symlink()
                   and fnmatchcase(path.name, pattern) and path.name != LOCK_NAME)
    return {path: Path(path.name) for path in files}


def plan(source_path: Path, pattern: str, languages: list[Language], output_dir: str, output_path: str,
         written_before: set[str]) -> list[tuple[Path, Path, Language]]:
    """Every (source, target, language). Files this action wrote are never read as sources."""
    found = find_sources(source_path, pattern)
    targets = {target_for(name, language, output_dir, output_path) for name in found.values() for language in languages}
    if source_path.is_dir():
        found = {path: name for path, name in found.items() if path not in targets}
        # Unless there is nothing else, as when French is the source for Canadian French.
        found = {path: name for path, name in found.items() if path.as_posix() not in written_before} or found
    # Two files with the same name keep their folders, so one does not replace the other.
    names = Counter(name for name in found.values())
    found = {path: path.relative_to(source_path) if names[name] > 1 else name for path, name in found.items()}
    jobs = [(path, target_for(name, language, output_dir, output_path), language)
            for language in languages for path, name in found.items()]
    for path, target, language in jobs:
        if path == target:
            raise Stop(f"Translating {path} to {language.typed} would replace the source file itself. Check output_path.")
    if output_path and len({target for _, target, _ in jobs}) < len(jobs):
        raise Stop("output_path gives several translations the same file. Use {lang}, and {name} if there are several source files.")
    return jobs


def previous_source(path: Path) -> str | None:
    """The source file before this push. Only needed once, before there is a lock file."""
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text("utf-8"))
        commit = event.get("before") or event["pull_request"]["base"]["sha"]
    except (KeyError, OSError, TypeError, ValueError):
        return None
    if not re.fullmatch(r"[0-9a-f]{40,64}", str(commit)) or not commit.strip("0"):
        return None

    def git(*arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *arguments], check=False, capture_output=True, timeout=90)

    try:
        for attempt in range(2):
            shown = git("show", f"{commit}:./{path.as_posix()}")
            if shown.returncode == 0:
                return shown.stdout.decode("utf-8-sig")
            if attempt == 0 and git("fetch", "--quiet", "--no-tags", "--depth=1", "origin", commit).returncode:
                return None
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        pass
    return None


def read_lock(path: Path) -> dict[str, Any]:
    try:
        files = json.loads(path.read_text("utf-8"))["files"]
        return files if isinstance(files, dict) else {}
    except (FileNotFoundError, KeyError, TypeError, ValueError):
        return {}


def run(settings: dict[str, str], client: Any = None) -> tuple[int, list[str]]:
    """Returns the exit code and the paths of the files that changed."""
    languages = [Language.read(name) for name in settings["target_languages"].split(",") if name.strip()]
    source_language = Language.read(settings.get("source_language") or "English")
    output_dir, output_path = settings.get("output_dir") or "locales", settings.get("output_path") or ""
    start = Path(output_path.split("{")[0])
    folder = Path(output_dir) if not output_path else start if output_path[: output_path.find("{")].endswith("/") else start.parent
    lock_path = folder / LOCK_NAME
    lock = read_lock(lock_path)
    before = json.dumps(lock, sort_keys=True)
    changed: list[str] = []
    total = Result()
    code = 0
    try:
        jobs = plan(Path(os.path.normpath(settings["source_path"])), settings.get("file_pattern") or "*.json",
                    languages, output_dir, output_path, set(lock))
        if not jobs:
            say("warning", f"No files matching '{settings.get('file_pattern') or '*.json'}' found in '{settings['source_path']}'")
        client = client or Nativ()
        for source, target, language in jobs:
            state = lock.get(target.as_posix())
            previous = previous_source(source) if state is None and target.exists() else None
            job = Job(source, target, source_language, language, state, previous)
            result = Result()
            try:
                localize(client, job, formality=settings.get("formality"), force=settings.get("force") == "true", result=result)
            finally:
                if result.state is not None:
                    lock[target.as_posix()] = result.state
                if result.saved:
                    changed.append(target.as_posix())
                total.new, total.changed, total.kept = total.new + result.new, total.changed + result.changed, total.kept + result.kept
            print(f"  {source} -> {target}: {result.new} new, {result.changed} changed, {result.kept} kept")
            if result.left_out:
                warn(target, f"{len(result.left_out)} not translated, because the app needs what is missing. "
                             f"They will be tried again next time: {'; '.join(result.left_out[:20])}")
    except (Stop, NativError) as error:
        # The API's own errors come with a hint that says what to do.
        say("error", f"{error} {getattr(error, 'hint', '')}".strip())
        code = 1
    except httpx.HTTPError as error:
        say("error", f"Nativ could not be reached ({type(error).__name__}). What was translated so far is saved. Run it again.")
        code = 1
    finally:
        if json.dumps(lock, sort_keys=True) != before:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text(json.dumps({"about": LOCK_NOTE, "files": lock}, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
            changed.append(lock_path.as_posix())
    files = sum(1 for path in changed if path != lock_path.as_posix())
    print(f"\n{total.new} new and {total.changed} changed strings translated, {total.kept} kept, {files} file(s) saved.")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"files_translated={files}\nstrings_translated={total.new + total.changed}\n"
                         f"languages={','.join(language.typed for language in languages)}\n")
    return code, changed


def main() -> int:
    names = ("source_path", "target_languages", "source_language", "file_pattern", "output_dir", "output_path", "formality", "force")
    code, changed = run({name: os.environ.get(f"INPUT_{name.upper()}", "").strip() for name in names})
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text("".join(f"{path}\0" for path in changed), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
