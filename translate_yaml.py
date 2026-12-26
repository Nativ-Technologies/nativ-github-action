"""Translate a YAML i18n file using the Nativ SDK."""
import argparse
import sys

try:
    import yaml
except ImportError:
    print("PyYAML not installed, skipping YAML file", file=sys.stderr)
    sys.exit(0)

from nativ import Nativ


def collect_strings(obj, path=()):
    """Every string with its path. A path is a tuple, so keys can contain dots."""
    if isinstance(obj, str):
        return [(path, obj)] if path and obj.strip() else []
    if isinstance(obj, dict):
        items = obj.items()
    elif isinstance(obj, list):
        items = enumerate(obj)
    else:
        return []
    return [pair for key, value in items for pair in collect_strings(value, (*path, key))]


def set_nested(obj, path, value):
    for key in path[:-1]:
        obj = obj[key]
    obj[path[-1]] = value


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-file", required=True)
    parser.add_argument("--output-file", required=True)
    parser.add_argument("--target-language", required=True)
    parser.add_argument("--source-language", default="English")
    parser.add_argument("--formality", default=None)
    args = parser.parse_args()

    with open(args.source_file, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    pairs = collect_strings(data)
    if not pairs:
        with open(args.output_file, "w", encoding="utf-8") as f:
            yaml.dump(data, f, allow_unicode=True, default_flow_style=False, sort_keys=False)
        return

    texts = [v for _, v in pairs]
    keys = [k for k, _ in pairs]

    client = Nativ()
    try:
        kwargs = {
            "target_language": args.target_language,
            "source_language": args.source_language,
        }
        if args.formality:
            kwargs["formality"] = args.formality

        # Related strings go together, up to 32 in one paid request.
        results = client.translate_batch(texts, shared_context=True, **kwargs)
        translated = [r.translated_text for r in results]
    finally:
        client.close()

    import copy
    output = copy.deepcopy(data)
    for key, val in zip(keys, translated):
        set_nested(output, key, val)

    with open(args.output_file, "w", encoding="utf-8") as f:
        yaml.dump(output, f, allow_unicode=True, default_flow_style=False, sort_keys=False)

    print(f"    Translated {len(translated)} strings")


if __name__ == "__main__":
    main()
