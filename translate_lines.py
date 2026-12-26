"""Translate a plain text file line-by-line using the Nativ SDK."""
import argparse

from nativ import Nativ


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-file", required=True)
    parser.add_argument("--output-file", required=True)
    parser.add_argument("--target-language", required=True)
    parser.add_argument("--source-language", default="English")
    parser.add_argument("--formality", default=None)
    args = parser.parse_args()

    with open(args.source_file, encoding="utf-8") as f:
        lines = [line.rstrip("\n") for line in f]

    non_empty = [(i, line) for i, line in enumerate(lines) if line.strip()]

    if not non_empty:
        with open(args.output_file, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return

    texts = [line for _, line in non_empty]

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

    output = list(lines)
    for (idx, _), tr in zip(non_empty, translated):
        output[idx] = tr

    with open(args.output_file, "w", encoding="utf-8") as f:
        f.write("\n".join(output) + "\n")

    print(f"    Translated {len(translated)} lines")


if __name__ == "__main__":
    main()
