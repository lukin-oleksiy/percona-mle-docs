#!/usr/bin/env python3
"""Writes the method tables of user-guide/helper-library.md from the helper library's Javadoc.

    helper_reference.py [PERCONA_MLE_DIR]

The page's text outside the generated part (between <!-- reference: begin --> and
<!-- reference: end -->) is kept. Each public class of com.percona.mle.vectors and .stats becomes a table: one row
per method name and arity, overloads for JavaScript and Python (Object parameters) folded into the
row of the Java signature; the description is the method's first Javadoc sentence.
"""
import html
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, '../percona-mle'),
                    'worker/graalvm/src/main/java/com/percona/mle')
SRCS = [os.path.join(ROOT, 'vectors'), os.path.join(ROOT, 'stats')]


def source(cls):
    """The class's source file, in com.percona.mle.vectors or .stats."""
    for d in SRCS:
        p = os.path.join(d, cls + '.java')
        if os.path.exists(p):
            return p
    raise SystemExit('helper_reference.py: no %s.java in %s' % (cls, ' or '.join(SRCS)))
PAGE = os.path.join(HERE, 'user-guide/helper-library.md')
CLASSES = ['Vectors', 'VectorSet', 'QuantizedSet', 'Matches', 'Pairs', 'Groups', 'Clusters', 'Pca',
           'Stats', 'Frame', 'Grouped', 'Summary', 'Histogram', 'Regression', 'LinearModel', 'TTest']
METHOD = re.compile(r'^  public\s+(static\s+)?([\w<>\[\], .]+?)\s+(\w+)\(([^)]*)\)\s*(\{|throws)')


def clean(doc, whole=False):
    doc = re.sub(r'\{@link\s+#?([\w.#]+)(?:\([^)]*\))?(?:\s+[^}]*)?\}', lambda m: '`' + m.group(1).replace('#', '.') + '`', doc)
    doc = re.sub(r'\{@code\s+([^}]*)\}', r'`\1`', doc)
    doc = re.sub(r'</?(p|b|i|ul|li|code|em)>', '', doc)
    doc = re.sub(r'\s*\(exp notes? [^)]*\)', '', doc)
    doc = html.unescape(re.sub(r'\s+', ' ', doc).strip())
    if not whole:  # the first sentence: up to a '.' or ':' outside parentheses and code
        depth, code = 0, False
        for i, ch in enumerate(doc):
            if ch == '`':
                code = not code
            elif not code and ch == '(':
                depth += 1
            elif not code and ch == ')':
                depth -= 1
            elif not code and depth == 0 and ch in '.:' and (i + 1 == len(doc) or doc[i + 1] == ' '):
                doc = doc[:i]
                break
    return doc.rstrip(':').rstrip('.').replace('|', '\\|')


def methods(cls):
    lines = open(source(cls)).read().split('\n')
    out, doc = [], ''
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith('/**'):
            buf = [line]
            while '*/' not in lines[i]:
                i += 1
                buf.append(lines[i])
            doc = ' '.join(l.strip().lstrip('/*').rstrip('*/').strip() for l in buf)
            i += 1
            continue
        if line.strip().startswith('@'):
            i += 1
            continue
        full = line
        if re.match(r'^\s+public\s', line) and '(' in line and ')' not in line:
            while ')' not in full and i + 1 < len(lines):
                i += 1
                full += ' ' + lines[i].strip()
        m = METHOD.match(full)
        if m and m.group(3) not in ('toString', 'equals', 'hashCode') and m.group(3) != cls:
            params = [p.strip() for p in m.group(4).split(',') if p.strip()]
            types = [p.rsplit(' ', 1)[0] for p in params]
            names = [p.rsplit(' ', 1)[1] for p in params]
            out.append({'static': bool(m.group(1)), 'ret': m.group(2).strip(), 'name': m.group(3), 'types': types,
                        'names': names, 'doc': clean(doc) if doc else ''})
        elif line.strip() and not line.strip().startswith('*'):
            pass
        if line.strip().endswith(';') or line.strip().endswith('}') or line.strip().endswith('{'):
            doc = '' if not m else doc
        if m:
            doc = ''
        i += 1
    return out


def table(cls):
    ms = methods(cls)
    rows, seen = [], {}
    for m in ms:
        key = (m['name'], len(m['names']))
        guest = any(t == 'Object' or t == 'Object...' for t in m['types'])
        if key in seen:
            r = seen[key]
            if not r['doc'] or (r['guest'] and not guest and m['doc']):
                r['doc'] = m['doc'] or r['doc']
            r['guest'] = r['guest'] and guest
            continue
        seen[key] = r = {'name': m['name'], 'names': m['names'], 'static': m['static'], 'ret': m['ret'],
                         'doc': m['doc'], 'guest': guest}
        rows.append(r)
    # Fold arities of one name that extend each other into name(a, b[, c]).
    folded = []
    for r in rows:
        prev = folded[-1] if folded else None
        if prev and prev['name'] == r['name'] and r['names'][:len(prev['base'])] == prev['base'] and \
                len(r['names']) == len(prev['base']) + len(prev['opt']) + 1 and not prev.get('stop'):
            prev['opt'].append(r['names'][-1])
            if not prev['doc']:
                prev['doc'] = r['doc']
            continue
        folded.append({'name': r['name'], 'base': r['names'], 'opt': [], 'static': r['static'], 'doc': r['doc']})
    out = ['| Method | |', '|---|---|']
    for r in folded:
        sig = ', '.join(r['base'])
        for o in r['opt']:
            sig += ('[, %s]' if sig else '[%s]') % o
        prefix = cls + '.' if r['static'] else ''
        out.append('| `%s%s(%s)` | %s |' % (prefix, r['name'], sig, r['doc']))
    return '\n'.join(out)


def class_doc(cls):
    s = open(source(cls)).read()
    m = re.search(r'/\*\*(.*?)\*/\s*public final class', s, re.S)
    if not m:
        return ''
    text = ' '.join(l.strip().lstrip('*').strip() for l in m.group(1).split('\n'))
    text = text.split('<p>')[0]  # the first paragraph
    return clean(text, whole=True) + '.'


def main():
    parts = []
    for cls in CLASSES:
        parts.append('### %s\n\n%s\n\n%s\n' % (cls, class_doc(cls), table(cls)))
    gen = '<!-- reference: begin (helper_reference.py writes this part; edit the Javadoc instead) -->\n\n' + \
          '\n'.join(parts) + '\n<!-- reference: end -->'
    page = open(PAGE).read()
    page = re.sub(r'<!-- reference: begin.*?<!-- reference: end -->', lambda _: gen, page, flags=re.S)
    open(PAGE, 'w').write(page)


if __name__ == '__main__':
    main()
