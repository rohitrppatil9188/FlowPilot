"""Redact local literal echoes using the same Unicode comparison as ranking."""


def replace_casefold(value, literal, replacement):
    if not literal:
        return value
    folded, positions = [], []
    for index, character in enumerate(value):
        part = character.casefold()
        folded.append(part)
        positions.extend([index] * len(part))
    text, needle = "".join(folded), literal.casefold()
    cursor, original, output = 0, 0, []
    while (start := text.find(needle, cursor)) >= 0:
        end = start + len(needle)
        first, last = positions[start], positions[end - 1] + 1
        if first >= original:
            output.extend((value[original:first], replacement))
            original = last
        cursor = end
    output.append(value[original:])
    return "".join(output)
