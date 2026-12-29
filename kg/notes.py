"""Read-only import of one unambiguous ATX Markdown section into an owner draft."""
import hashlib
import json
import re

from .cards import fields, safe_text
from .projects import checked_file


def section(text, title):
    headings = list(re.finditer(r'^(#{1,6})[ \t]+(.+)$', text, re.M))
    matches = [h for h in headings if h[2].strip() == title]
    if len(matches) != 1:
        raise ValueError('expected one matching Markdown heading')
    heading = matches[0]
    end = next((h.start() for h in headings if h.start() > heading.start()
                and len(h[1]) <= len(heading[1])), len(text))
    return text[heading.end():end].strip()


def selected_note(graph, args):
    path = checked_file(graph.root, args.path)
    if path.suffix.lower() not in ('.md', '.markdown') or '#' in str(path.relative_to(graph.root)):
        raise ValueError('expected a relative Markdown path')
    with path.open('rb') as stream:
        content = stream.read(1_048_577)
    if len(content) > 1_048_576:
        raise ValueError('source too large')
    source = f'{path.relative_to(graph.root)}#{args.section}'
    key = 'note-' + hashlib.sha256(source.encode()).hexdigest()[:24]
    excerpt = section(content.decode(), args.section)
    if not safe_text(excerpt):
        raise ValueError('unsafe or oversized section')
    body = fields({'title': args.section, 'rule': args.rule if args.rule is not None else 'pending',
                   'source': source, 'source_version': hashlib.sha256(content).hexdigest(),
                   **{k: vars(args)[k] for k in ('scope', 'rationale', 'exceptions') if vars(args)[k]}})
    previous = next((card for card in graph.history(key) if card['revision']), None)
    if args.rule is None:
        del body['rule']
    preview = {'excerpt': excerpt, 'previous': previous, 'proposal': body | {'key': key,
                'expected_revision': previous['revision'] if previous else 0}}
    data = json.dumps(preview, sort_keys=True).encode()
    preview_id = hashlib.sha256(data).hexdigest()
    if args.apply is None:
        return preview | {'preview_id': preview_id}
    if preview_id != args.apply:
        raise ValueError('preview changed, review again')
    if args.rule is None:
        raise ValueError('provide a separate owner summary with --rule before applying')
    return graph.propose(preview['proposal'])
