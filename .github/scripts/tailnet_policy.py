"""Read the static parts of the Tailscale policy template."""
import re


def strip_hujson(text):
    """HuJSON to JSON: drop // and /* */ comments outside strings, and trailing commas."""
    out, i, in_string = [], 0, False
    while i < len(text):
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\":
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
            out.append(c)
        elif text.startswith("//", i):
            i = text.find("\n", i)
            if i < 0:
                break
            continue
        elif text.startswith("/*", i):
            i = text.index("*/", i) + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def untemplate(text):
    """The policy template with its generated parts (groups, identity tests) left empty."""
    text = re.sub(r'"groups": \$\{\w+\}', '"groups": {}', text)
    return re.sub(r"\$\{\w+\}", "", text)
