"""Owner-only preview and opt-in installation of the groups from kg hooks-config."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import shlex
import stat
import sys
import tomllib

from . import hooks, owner


def _read(directory, name):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f'expected an owner file: {name}')
        return file.read()


def _write(directory, suffix, data):
    name = f'hooks.json.kg-{secrets.token_hex(8)}.{suffix}'
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    with os.fdopen(fd, 'wb') as file:
        file.write(data)
        file.flush()
        os.fsync(fd)
    return name


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key in hooks.json')
    return obj


def _has_kg(group):
    handlers = group.get('hooks') if isinstance(group, dict) else None
    if not isinstance(handlers, list) or not handlers:
        raise ValueError('invalid hook group')
    for handler in handlers:
        command = handler.get('command', '') if isinstance(handler, dict) else None
        if not isinstance(command, str):
            raise ValueError('invalid hook handler')
        if 'kg' in command and 'hook' in command:
            words = shlex.split(command)
            if any(Path(a).name == 'kg' and b == 'hook' for a, b in zip(words, words[1:])):
                return True
    return False


def _same(group, expected):
    # JSON booleans are distinct from numbers, even though True == 1 in Python.
    return json.dumps(group, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _merge(events, remove, inline):
    if not isinstance(events, dict) or not isinstance(inline, dict):
        raise ValueError('expected a hooks object')
    generated = hooks.configuration()['hooks']
    for event, groups in events.items():
        if not isinstance(groups, list):
            raise ValueError('expected an array of hook groups')
        matches = [group for group in groups if _has_kg(group)]
        if not remove and matches and not _same(matches, generated.get(event)):
            raise ValueError('conflicting KG hooks in hooks.json, review manually')
    for groups in inline.values():
        if not remove and isinstance(groups, list) and any(_has_kg(group) for group in groups):
            raise ValueError('conflicting KG hooks in config.toml, review manually')
    changes = {}
    for event, desired in generated.items():
        groups = events.get(event, [])
        if remove:
            kept = [group for group in groups if not _same(group, desired[0])]
            if len(kept) == len(groups):
                continue
            if kept:
                events[event] = kept
            else:
                del events[event]
        elif desired[0] not in groups:
            events[event] = groups + desired
        else:
            continue
        changes[event] = desired
    return changes


def setup(apply, remove):
    owner.require_owner()
    home = Path(os.getenv('CODEX_HOME') or '~/.codex').expanduser()
    result = {'path': str(home / 'hooks.json'), 'action': 'remove' if remove else 'install',
              'applied': False, 'backup': None}
    if not home.is_absolute() or home.resolve() != home:
        raise ValueError('use an absolute CODEX_HOME without symlinks')
    if not home.exists():
        if not apply or remove:
            return result | {'changes': _merge({}, remove, {})}
        home.mkdir(mode=0o700)
    directory = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(directory).st_uid != os.getuid():
            raise ValueError('expected an owner directory')
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = _read(directory, 'hooks.json')
        config = _read(directory, 'config.toml')
        inline = tomllib.loads((config or b'').decode()).get('hooks', {})
        data = {} if original is None else json.loads(original.decode(), object_pairs_hook=_unique)
        if not isinstance(data, dict):
            raise ValueError('expected an object in hooks.json')
        result['changes'] = _merge(data.setdefault('hooks', {}), remove, inline)
        if not apply or not result['changes']:
            return result
        replacement = (json.dumps(data, indent=2, allow_nan=False) + '\n').encode()
        temp = _write(directory, 'tmp', replacement)
        try:
            if original is not None:
                result['backup'] = _write(directory, 'bak', original)
            if _read(directory, 'config.toml') != config or _read(directory, 'hooks.json') != original:
                raise ValueError('configuration changed, preview again')
            if original is None:
                os.link(temp, 'hooks.json', src_dir_fd=directory, dst_dir_fd=directory)
            else:
                os.replace(temp, 'hooks.json', src_dir_fd=directory, dst_dir_fd=directory)
                temp = None
        finally:
            if temp:
                os.unlink(temp, dir_fd=directory)
        return result | {'applied': True}
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--apply', action='store_true', help='write changes (default: preview only)')
    parser.add_argument('--remove', action='store_true', help='remove only exactly matching KG groups')
    args = parser.parse_args()
    try:
        print(json.dumps(setup(args.apply, args.remove), indent=2))
    except (ValueError, OSError, RecursionError) as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
