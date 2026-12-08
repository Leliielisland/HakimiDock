import re
import unicodedata


_WORD_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[\W_]+")


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _match(query, text):
    label = _normalize(text)
    start = label.find(query)
    if start >= 0:
        tier = 0 if label == query else 1 if start == 0 else 2
        return tier, 0, start, len(label)

    letters = "".join(query.split())
    words = _WORD_BOUNDARY.split(unicodedata.normalize("NFKC", text))
    initials = "".join(word[0].casefold() for word in words if word)
    if len(letters) > 1 and initials.startswith(letters):
        return 3, len(initials) - len(letters), 0, len(label)

    # Try each possible start and favor the tightest ordered match.
    best = None
    start = label.find(letters[0])
    while start >= 0:
        end = start
        for letter in letters[1:]:
            end = label.find(letter, end + 1)
            if end < 0:
                return best
        score = (4, end - start + 1 - len(letters), start, len(label))
        if best is None or score < best:
            best = score
        if score[1] == 0:
            break
        start = label.find(letters[0], start + 1)
    return best


def ranked_matches(items, query, search_fields):
    """Rank name matches first, then aliases, retaining input order for ties."""
    query = " ".join(_normalize(query).split())
    if not query:
        return list(items)

    matches = []
    for item in items:
        name, *aliases = search_fields(item)
        score = _match(query, name)
        if score is not None:
            matches.append(((0, *score), item))
            continue
        alias_score = min(
            (match for alias in aliases if (match := _match(query, alias)) is not None),
            default=None,
        )
        if alias_score is not None:
            matches.append(((1, *alias_score), item))
    matches.sort(key=lambda match: match[0])
    return [item for _, item in matches]
