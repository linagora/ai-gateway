#!/usr/bin/env python3
"""Compares a file embedded in a rendered ConfigMap (as a literal block) with its source, byte for byte.

    embedded.py RENDERED.yaml KEY SOURCE

RENDERED.yaml is the output of `helm template --show-only templates/<configmap>.yaml`; KEY is the key of the file in
`data:`. Exits 0 when the two are identical, 1 when they differ or the key is missing.
"""

import sys


def main(argv):
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    rendered, key, source = argv[1:]
    with open(rendered, encoding="utf-8") as handle:
        lines = handle.read().split("\n")
    marker = "  %s: |" % key
    if marker not in lines:
        print("DIFFERENT: no key %r in %s" % (key, rendered))
        return 1
    block = []
    for line in lines[lines.index(marker) + 1:]:
        if line.startswith("    ") or line == "":
            block.append(line[4:])
        else:
            break
    while block and block[-1] == "":
        block.pop()
    embedded = "\n".join(block) + "\n"
    with open(source, encoding="utf-8") as handle:
        original = handle.read()
    if embedded != original:
        print("DIFFERENT: %s in %s is not %s (%d bytes against %d)" % (key, rendered, source, len(embedded), len(original)))
        return 1
    print("identical: %s is %s (%d bytes)" % (key, source, len(original)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
