"""Bounded diagnostic export: logs only, with credentials and identities removed."""
import json
import logging
import os
from pathlib import Path
import platform
import re
import tempfile
import traceback
from urllib.parse import urlsplit
import zipfile


MAX_LOG_BYTES = 2 * 1024 * 1024
LOG_NAMES = ('flashfix-events.jsonl', 'flashfix-events.jsonl.1',
             'flashfix-errors.log', 'flashfix-errors.log.1')
_PRIVATE_KEYS = ('token', 'secret', 'password', 'authorization', 'cookie',
                 'steamid', 'steam_id', 'player_name', 'username')


def log_directory():
    return Path(os.environ.get('LOCALAPPDATA', os.getcwd())) / 'CS2Toolkit'


def safe_url(value):
    try:
        url = urlsplit(value)
        if url.scheme not in ('https', 'http') or not url.hostname:
            return '[url]'
        port = ':' + str(url.port) if url.port else ''
        return url.scheme + '://' + url.hostname + port + url.path + ('?[redacted]' if url.query else '')
    except ValueError:
        return '[url]'


def redact_text(value):
    text = str(value)
    text = re.sub(r'https?://[^\s\"\'<>]+', lambda m: safe_url(m.group()), text)
    text = re.sub(r'(?i)\bBearer\s+[^\s,;\"\']+', 'Bearer [redacted]', text)
    text = re.sub(r'(?im)\b(?:Proxy-Authorization|Authorization|Cookie)\s*:[^\r\n]+', 'Credential: [redacted]', text)
    text = re.sub(r'''(?ix)(["']?(?:[\w-]*(?:token|secret|password)[\w-]*|authorization|cookie|steam_?id|player_name|username)["']?\s*[:=]\s*)
                      (?:"[^"]*"|'[^']*'|[^\s,;]+)''', r'\1[redacted]', text)
    text = re.sub(r'\\\\[^\r\n"<>]*', '[path]', text)
    text = re.sub(r'(?i)\b[a-z]:[\\/][^\r\n"<>]*', '[path]', text)
    text = re.sub(r'(?<!\d)7656119\d{10}(?!\d)', '[steamid]', text)
    return text


def sanitize_details(value):
    if isinstance(value, dict):
        return {str(key): ('[redacted]' if any(part in str(key).casefold() for part in _PRIVATE_KEYS)
                           else sanitize_details(item)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_details(item) for item in value]
    return redact_text(value) if isinstance(value, str) else value


def error_details(error, **context):
    chain, seen, current = [], set(), error
    while current is not None and id(current) not in seen and len(chain) < 4:
        seen.add(id(current))
        item = {'error': type(current).__name__, 'message': str(current)[:2000]}
        for name in ('errno', 'winerror'):
            code = getattr(current, name, None)
            if code is not None:
                item[name] = code
        item['frames'] = [{'file': Path(frame.filename).name, 'line': frame.lineno, 'function': frame.name}
                          for frame in traceback.extract_tb(current.__traceback__)[-8:]]
        response = getattr(current, 'response', None)
        if response is not None:
            item['http_status'] = response.status_code
        chain.append(item)
        current = current.__cause__ or current.__context__
    return sanitize_details({**context, **chain[0], 'error_chain': chain})


def _read_log(path):
    if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0) & 0x400:
        raise OSError('Linked diagnostic files are not exported')
    with path.open('rb') as stream:
        offset = max(0, path.stat().st_size - MAX_LOG_BYTES)
        stream.seek(offset)
        if offset:
            # Never export an unidentifiable fragment of a truncated JSON line.
            stream.readline(MAX_LOG_BYTES)
        content = stream.read(MAX_LOG_BYTES).decode('utf-8-sig', errors='replace')
    lines = []
    for line in content.splitlines():
        try:
            lines.append(json.dumps(sanitize_details(json.loads(line)), ensure_ascii=False))
        except ValueError:
            lines.append(redact_text(line))
    return '\n'.join(lines) + '\n'


def export_logs(directories, destination, version, update_cache=None):
    """Atomically write an allowlisted diagnostic ZIP to a user-selected path."""
    for handler in logging.getLogger('cs2toolkit.flash').handlers:
        if isinstance(handler, logging.FileHandler):
            handler.flush()
    destination = Path(destination)
    contents, errors, visited = {}, [], set()
    for directory in directories:
        directory = Path(directory)
        identity = str(directory.absolute()).casefold()
        if identity in visited:
            continue
        visited.add(identity)
        prefix = 'logs' if len(visited) == 1 else 'logs-' + str(len(visited))
        for name in LOG_NAMES:
            path = directory / name
            try:
                if path.is_file():
                    contents[prefix + '/' + name] = _read_log(path)
            except OSError as error:
                errors.append({'file': name, 'error': type(error).__name__})
    if update_cache is not None:
        path = Path(update_cache) / 'install-result.json'
        try:
            if path.is_file():
                result = json.loads(_read_log(path))
                result = {key: result[key] for key in ('status', 'message', 'notification', 'version') if key in result}
                contents['update/install-result.json'] = json.dumps(result, ensure_ascii=False, indent=2)
        except (OSError, ValueError, TypeError) as error:
            errors.append({'file': path.name, 'error': type(error).__name__})
    info = {'version': version, 'platform': platform.system(), 'python': platform.python_version(),
            'files': sorted(contents), 'read_errors': errors, 'redacted': True}
    contents['diagnostic-info.json'] = json.dumps(info, ensure_ascii=False, indent=2)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.cs2toolkit-logs-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, content in contents.items():
                archive.writestr(name, content)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return info
