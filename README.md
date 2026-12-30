# Nativ Localize: GitHub Action

Localize your app's i18n files on every push or pull request. [Nativ](https://www.usenativ.com) translates them in your brand's voice, with your team's translation memory, glossary and style guides.

Reads **JSON**, **YAML**, **PO (gettext)** and plain text files.

**Reviewed translations stay.** A run sends only the strings that are missing from a translated file and those whose source text has changed. Everything else is left exactly as it is, including lines you corrected by hand. A translation that lost a placeholder, such as `%{name}` or `{count}`, is not saved, and the run tells you which one.

Create an API key in the [Nativ dashboard](https://dashboard.usenativ.com/settings?tab=api-keys) and save it as a repository secret called `NATIV_API_KEY`. Translating uses Nativ credits: related strings go together, up to 500 in one paid request. Together they cost as much as one text: 10 credits a word for the first 100 words, then 1 a word, and at least 100.

To translate JSON files on your own computer, or from a coding agent, use the command line: `npx nativ-sdk localize locales/en.json --to fr,de,ja`, or `uvx nativ localize` with Python.

## Quick Start

```yaml
name: Localize

on:
  push:
    paths:
      - "locales/en/**"

jobs:
  translate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: Nativ-Technologies/nativ-github-action@v1
        with:
          api_key: ${{ secrets.NATIV_API_KEY }}
          source_path: locales/en
          target_languages: "French,German,Japanese"
          output_dir: locales
          commit: true

      - run: git push
```

This will:
1. Watch for changes to your English locale files
2. Translate them into French, German, and Japanese
3. Write output to `locales/french/`, `locales/german/`, `locales/japanese/`
4. Commit the translated files and `locales/.nativ.lock`

Use `output_path` if your framework expects other names, for example `locales/{lang}.json` for `locales/fr.json`.

## Inputs

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `api_key` | **Yes** | — | Your Nativ API key. Store as `NATIV_API_KEY` in repo secrets. |
| `source_path` | **Yes** | `locales/en` | File or directory containing source locale files |
| `target_languages` | **Yes** | — | Comma-separated target languages, as names or codes (e.g. `French,German,pt-BR`) |
| `source_language` | No | `English` | Source language name |
| `file_pattern` | No | `*.json` | Glob pattern for i18n files |
| `output_dir` | No | `locales` | Base directory for translated output. Each language gets a folder |
| `output_path` | No | — | Where to save each file, instead of `output_dir`. `{lang}` is `pt-BR`, `{locale}` is `pt_BR`, `{language}` is the language as you wrote it, `{name}` is the source file's name |
| `force` | No | `false` | Translate every string again and replace the translations that are already there |
| `formality` | No | — | `very_informal`, `informal`, `neutral`, `formal`, `very_formal` |
| `commit` | No | `false` | Auto-commit translated files |
| `commit_message` | No | `chore(i18n): update translations via Nativ` | Commit message |
| `create_pr` | No | `false` | Push to a branch for PR creation |
| `pr_branch` | No | `nativ/translations` | Branch name when `create_pr=true`. If someone else has committed to it, the run uses a new branch instead |
| `pr_title` | No | `chore(i18n): update translations via Nativ` | Title in the `gh pr create` command that the run prints |

## Outputs

| Output | Description |
|--------|-------------|
| `files_translated` | Number of translated files that changed |
| `strings_translated` | Number of strings translated |
| `languages` | Comma-separated list of languages translated |

## Supported File Formats

| Format | Pattern | Notes |
|--------|---------|-------|
| JSON | `*.json` | Flat and nested keys, arrays |
| Flutter | `*.arb` | Sets `@@locale`. Descriptions stay in the source file |
| YAML | `*.yaml`, `*.yml` | Rails-style nested locale files. `en:` at the top becomes `fr:`. Comments are not kept in the files it writes |
| PO/gettext | `*.po` | Django, WordPress, PHP projects. Sets the `Language` header. Entries with plural forms are left as they are |
| Plain text | `*` | Line-by-line translation |

## How it knows what changed

`.nativ.lock` sits next to the translations and remembers which source text each one was made from. Commit it with them. With `commit: true` or `create_pr: true` the action does that for you.

| What happened | What the action does |
|---------------|----------------------|
| You added a string | Translates it |
| You changed a source string | Translates it again and replaces the old translation |
| You corrected a translation | Keeps your version |
| You want to start over, for example after changing your brand voice | Run once with `force: true` |

## Examples

### Translate on PR (with review)

```yaml
name: Localize PR

on:
  pull_request:
    paths:
      - "src/i18n/en.json"

jobs:
  translate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: Nativ-Technologies/nativ-github-action@v1
        with:
          api_key: ${{ secrets.NATIV_API_KEY }}
          source_path: src/i18n/en.json
          target_languages: "Spanish,Portuguese,French"
          output_dir: src/i18n

      - name: Show diff
        run: git diff
```

### Rails YAML locales

```yaml
- uses: Nativ-Technologies/nativ-github-action@v1
  with:
    api_key: ${{ secrets.NATIV_API_KEY }}
    source_path: config/locales/en.yml
    target_languages: "French,German"
    output_path: "config/locales/{lang}.yml"
```

This writes `config/locales/fr.yml` with `fr:` at the top, where Rails looks for it.

### Django PO files with formal tone

```yaml
- uses: Nativ-Technologies/nativ-github-action@v1
  with:
    api_key: ${{ secrets.NATIV_API_KEY }}
    source_path: locale/en/LC_MESSAGES
    target_languages: "German,Japanese"
    file_pattern: "*.po"
    output_path: "locale/{locale}/LC_MESSAGES/{name}"
    formality: formal
```

### Use outputs in subsequent steps

```yaml
- uses: Nativ-Technologies/nativ-github-action@v1
  id: localize
  with:
    api_key: ${{ secrets.NATIV_API_KEY }}
    source_path: locales/en
    target_languages: "French"

- run: echo "Translated ${{ steps.localize.outputs.files_translated }} files"
```

## Getting Your API Key

1. Go to [dashboard.usenativ.com](https://dashboard.usenativ.com)
2. Navigate to **Settings → API Keys**
3. Create a new key
4. Add it as `NATIV_API_KEY` in your repo's **Settings → Secrets → Actions**

## How It Works

The action uses the [Nativ Python SDK](https://pypi.org/project/nativ/) under the hood. For each source file, it:

1. Reads the source file and the translation that is already there
2. Sends new and changed strings to the Nativ API in batches (respecting your brand voice, translation memory, and style guides)
3. Checks that each translation kept its placeholders and tags
4. Saves the translated file, with everything else as it was

Your brand voice, translation memory, and style guides are automatically applied — the same quality you get from the Nativ dashboard.

## License

MIT — see [LICENSE](LICENSE).
