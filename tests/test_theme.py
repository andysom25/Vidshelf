"""Guards the design-token system (static/css/theme.css).

    python tests/test_theme.py

Every colour in the UI comes from a CSS variable so the light and dark themes stay in
step. A hard-coded hex colour (or a translucent white/ink rgba) in the stylesheet, the
templates or the dashboard script would look right in one theme and wrong in the other,
and nothing else would notice. This fails the build instead.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = [
    'static/css/dashboard.css',
    'static/js/dashboard.js',
    'static/js/shell.js',
    'templates/dashboard.html',
    'templates/login.html',
]
HEX = re.compile(r'#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-zA-Z_-])')
RGBA = re.compile(r'rgba?\(\s*\d')
# A '#' that is clearly not a colour: an id selector or an anchor.
ID_LIKE = re.compile(r'''(?:getElementById|querySelector|querySelectorAll|closest|href=|\bid=)\W{0,3}#''')


def _problems():
    out = []
    for rel in FILES:
        path = os.path.join(ROOT, rel)
        if not os.path.exists(path):
            continue
        for n, line in enumerate(open(path, encoding='utf-8'), 1):
            for m in HEX.finditer(line):
                before = line[max(0, m.start() - 40):m.end()]
                if ID_LIKE.search(before):
                    continue
                out.append(f'{rel}:{n}: hard-coded colour {m.group(0)}')
            for m in RGBA.finditer(line):
                # Black shadows and scrims are the same in both themes.
                if re.match(r'rgba?\(\s*0[\s,]+0[\s,]+0', line[m.start():]):
                    continue
                out.append(f'{rel}:{n}: raw rgb()/rgba() colour; use a token')
    return out


def test_no_hard_coded_colours_outside_the_token_file():
    problems = _problems()
    assert not problems, '\n' + '\n'.join(problems[:40])


def test_light_and_dark_define_the_same_tokens():
    css = open(os.path.join(ROOT, 'static/css/theme.css'), encoding='utf-8').read()
    blocks = re.findall(r'(:root[^{]*)\{([^}]*)\}', css)
    sets = {}
    for selector, body in blocks:
        names = set(re.findall(r'(--[a-z0-9-]+)\s*:', body))
        if names:
            sets[selector.strip()] = names
    base = sets[':root']
    for selector, names in sets.items():
        if selector == ':root':
            continue
        assert names == base, f'{selector} differs from the dark base: {sorted(names ^ base)}'


def test_every_used_token_is_defined():
    css = open(os.path.join(ROOT, 'static/css/theme.css'), encoding='utf-8').read()
    defined = set(re.findall(r'(--[a-z0-9-]+)\s*:', css))
    used = set()
    for rel in FILES:
        path = os.path.join(ROOT, rel)
        if os.path.exists(path):
            used |= set(re.findall(r'var\((--[a-z0-9-]+)\)', open(path, encoding='utf-8').read()))
    local = {'--ov', '--accent-rgb'}  # defined in theme.css, listed for clarity
    missing = sorted(u for u in used if u not in defined and u not in local)
    # Component-local custom properties (declared in dashboard.css itself) are fine.
    css_local = set(re.findall(r'(--[a-z0-9-]+)\s*:', open(os.path.join(ROOT, 'static/css/dashboard.css'), encoding='utf-8').read()))
    missing = [m for m in missing if m not in css_local]
    assert not missing, f'tokens used but never defined: {missing}'


def test_icons_are_svg_not_emoji():
    """Emoji render differently on every OS and ignore the theme; icons come from
    templates/_icons.svg. Typographic arrows and ellipses are fine."""
    pictograph = re.compile(
        '[' + chr(0x1F000) + '-' + chr(0x1FAFF) + chr(0x2600) + '-' + chr(0x27BF) + chr(0x2B50) + chr(0x2B1B) + chr(0x2B1C) + ']')
    bad = []
    for rel in FILES:
        path = os.path.join(ROOT, rel)
        if os.path.exists(path):
            for n, line in enumerate(open(path, encoding='utf-8'), 1):
                if pictograph.search(line):
                    bad.append(f'{rel}:{n}: {line.strip()[:80]}')
    assert not bad, chr(10) + chr(10).join(bad[:20])


def test_every_icon_used_exists_in_the_sprite():
    sprite = open(os.path.join(ROOT, 'templates/_icons.svg'), encoding='utf-8').read()
    defined = set(re.findall(r'<symbol id="(i-[a-z0-9-]+)"', sprite))
    used = set()
    for rel in FILES:
        path = os.path.join(ROOT, rel)
        if os.path.exists(path):
            used |= set(re.findall(r'href="?#(i-[a-z0-9-]+)', open(path, encoding='utf-8').read()))
            used |= set(re.findall(r"'(i-[a-z0-9-]+)'", open(path, encoding='utf-8').read()))
    missing = sorted(u for u in used if u not in defined)
    assert not missing, f'icons used but not in templates/_icons.svg: {missing}'


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith('test_') and callable(f)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f'FAIL  {name}: {type(exc).__name__}: {exc}')
        else:
            print(f'ok    {name}')
    print(f'\n{len(tests) - failures}/{len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
