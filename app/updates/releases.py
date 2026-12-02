"""Bounded HTTPS Release discovery and SHA-256 verified background downloads."""
from dataclasses import dataclass
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlsplit

import requests

from .package import UpdateError, version_key
from app.logic.diagnostic_bundle import error_details, sanitize_details, safe_url


SOURCES = (
    ('gitee', 'https://gitee.com/api/v5/repos/clover23333/CS2-ToolKit/releases?per_page=10'),
    ('github', 'https://api.github.com/repos/clover-233/CS2Toolkit/releases?per_page=10'),
    ('fork', 'https://api.github.com/repos/wdsj-cmd/CS2Toolkit/releases?per_page=10'),
)
HEX = re.compile(r'^[0-9a-fA-F]{64}$')
MAX_ARCHIVE = 1024 * 1024 * 1024


class UpdateCancelled(UpdateError):
    pass


@dataclass(frozen=True)
class Release:
    source: str
    version: str
    name: str
    url: str
    sha256: str
    build_id: str = ''


class ReleaseClient:
    def __init__(self, sources=SOURCES, *, allow_loopback=False, bytes_per_second=2*1024*1024):
        self.sources = tuple(sources)
        self.allow_loopback = allow_loopback
        self.bytes_per_second = bytes_per_second
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': 'CS2Toolkit-Verified-Updater',
                                     'X-GitHub-Api-Version': '2022-11-28'})
        self.errors = []
        self.diagnostic = None
        self.stage = 'release_list'
        self._source = ''
        self._last_url = ''

    def _debug(self, event, **details):
        if self.diagnostic is not None:
            try:
                self.diagnostic(event, sanitize_details({'source': self._source, 'stage': self.stage, **details}))
            except Exception:
                pass  # Diagnostics must never interrupt a verified download.

    def close(self):
        self.session.close()

    def _validate_url(self, url):
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        loopback = host in ('127.0.0.1', 'localhost', '::1')
        if parsed.username or parsed.password or not host:
            raise UpdateError('无效的更新地址')
        if self.allow_loopback and loopback and parsed.scheme == 'http':
            return
        if parsed.scheme != 'https' or loopback:
            raise UpdateError('更新只允许 HTTPS 地址')
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if host.lower().endswith(('.local', '.localhost')):
                raise UpdateError('更新地址不能指向本地网络')
        else:
            if not address.is_global:
                raise UpdateError('更新地址不能指向本地网络')

    def _open(self, url, accept='application/json'):
        for _ in range(6):
            self._validate_url(url)
            self._last_url = url
            self._debug('http_request', url=safe_url(url))
            started = time.monotonic()
            response = self.session.get(url, timeout=(4, 8), stream=True, allow_redirects=False,
                                        headers={'Accept': accept})
            self._debug('http_response', url=safe_url(url), http_status=response.status_code,
                        elapsed_ms=round((time.monotonic()-started)*1000),
                        content_type=response.headers.get('Content-Type', ''),
                        content_length=response.headers.get('Content-Length', ''))
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get('Location')
                response.close()
                if not location:
                    raise UpdateError('更新下载重定向缺少目标')
                self._debug('http_redirect', url=safe_url(url), destination=safe_url(urljoin(url, location)))
                url = urljoin(url, location)
                continue
            try:
                response.raise_for_status()
            except Exception:
                response.close()
                raise
            return response
        raise UpdateError('更新下载重定向次数过多')

    def _bytes(self, url):
        response = self._open(url)
        try:
            chunks, count = [], 0
            for chunk in response.iter_content(65536):
                count += len(chunk)
                if count > 2*1024*1024:
                    raise UpdateError('发布信息过大')
                chunks.append(chunk)
            return b''.join(chunks)
        finally:
            response.close()

    @staticmethod
    def _assets(release):
        assets = release.get('assets', [])
        if isinstance(assets, dict):
            assets = assets.get('links', [])
        return [item for item in assets if isinstance(item, dict)] if isinstance(assets, list) else []

    @staticmethod
    def _url(asset):
        return asset.get('browser_download_url') or asset.get('direct_asset_url') or asset.get('url') or ''

    def _checksum(self, asset, assets, version):
        digest = str(asset.get('digest') or '')
        expected = digest[7:].lower() if digest.startswith('sha256:') and HEX.fullmatch(digest[7:]) else ''
        build_id = ''
        name = asset['name']
        explicit_name=name+'.update.json'
        descriptor_name=explicit_name if any(x.get('name')==explicit_name for x in assets) else str(Path(name).with_suffix('.update.json'))
        descriptor = next((x for x in assets if x.get('name') == descriptor_name), None)
        if descriptor:
            info = json.loads(self._bytes(self._url(descriptor)).decode('utf-8-sig'))
            if name.lower().endswith('.7z') and descriptor_name!=explicit_name and info.get('archive')!=name:
                info=None  # Keep the legacy ZIP descriptor independent.
        else:info=None
        if info is not None:
            value = str(info.get('sha256', ''))
            if (info.get('schema') != 1 or info.get('archive') != name
                    or version_key(info.get('version', '')) != version_key(version)
                    or not HEX.fullmatch(value)):
                raise UpdateError('发布校验描述与压缩包不一致')
            if expected and expected != value.lower():
                raise UpdateError('发布方提供的 SHA-256 相互冲突')
            expected = value.lower()
            build_id = str(info.get('build_id', ''))
            if build_id and not HEX.fullmatch(build_id):
                raise UpdateError('发布构建标识无效')
        if not expected:
            checksum = next((x for x in assets if x.get('name') in (name+'.sha256', 'SHA256SUMS')), None)
            if checksum:
                text = self._bytes(self._url(checksum)).decode('utf-8-sig')
                for line in text.splitlines():
                    match = re.fullmatch(r'([0-9a-fA-F]{64})[ \t]+\*?(.+)', line.strip())
                    if match and match[2].strip() == name:
                        expected = match[1].lower()
                        break
                if not expected and HEX.fullmatch(text.strip()) and checksum['name'] == name+'.sha256':
                    expected = text.strip().lower()
        if not expected:
            raise UpdateError('发布压缩包尚未提供 SHA-256')
        return expected, build_id

    def candidates(self, current_version):
        current = version_key(current_version)
        allow_preview = bool(re.search(r'alpha|beta|bate|rc', current_version, re.I))
        self.errors.clear()
        for source, api in self.sources:
            self._source, self.stage = source, 'release_list'
            candidate_version = None
            offered = False
            self._debug('source_start', url=safe_url(api))
            try:
                data = json.loads(self._bytes(api).decode('utf-8-sig'))
                if not isinstance(data, list):
                    raise UpdateError('发布列表格式无效')
                releases = []
                for item in data:
                    if not isinstance(item, dict) or item.get('draft'):
                        continue
                    version = str(item.get('tag_name') or '').lstrip('vV')
                    try:
                        key = version_key(version)
                    except ValueError:
                        continue
                    preview = item.get('prerelease') or re.search(r'alpha|beta|bate|rc', version, re.I)
                    if key >= current and (allow_preview or not preview):
                        releases.append((key, version, item))
                for _, version, item in sorted(releases, key=lambda x: x[0], reverse=True):
                    assets = self._assets(item)
                    archives = [a for a in assets if isinstance(a.get('name'), str)
                                and a['name'].lower().startswith('cs2toolkit')
                                and a['name'].lower().endswith(('.zip','.7z'))
                                and not re.search(r'arm64|linux|macos|source|symbols|debug', a['name'], re.I)
                                and '/' not in a['name'] and '\\' not in a['name']]
                    archives.sort(key=lambda a: (not a['name'].lower().endswith('.7z'),'portable' not in a['name'].lower(), a['name']))
                    for asset in archives:
                        candidate_version = version
                        self.stage = 'checksum'
                        try:
                            sha, build_id = self._checksum(asset, assets, version)
                            self._validate_url(self._url(asset))
                        except Exception as error:
                            detail = error_details(error, source=source, stage=self.stage,
                                                   version=version, url=safe_url(self._last_url))
                            self.errors.append(detail)
                            self._debug('archive_skip', archive=asset['name'], **detail)
                            continue
                        offered = True
                        self._debug('release_candidate', version=version, archive=asset['name'], sha256=sha, build_id=build_id)
                        yield Release(source, version, asset['name'], self._url(asset), sha, build_id)
                    if archives:
                        break
                if not offered:
                    self._debug('source_skip', reason='no_applicable_package', current_version=current_version)
            except Exception as error:
                detail = error_details(error, source=source, stage=self.stage,
                                       version=candidate_version, url=safe_url(self._last_url))
                self.errors.append(detail)
                self._debug('source_error', **detail)

    def download(self, release, destination, cancel, on_progress=None):
        self._source, self.stage = release.source, 'download'
        if cancel.is_set():
            raise UpdateCancelled('预下载已取消')
        if not HEX.fullmatch(release.sha256):
            raise UpdateError('压缩包 SHA-256 无效')
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_suffix(destination.suffix+'.part')
        response = self._open(release.url, 'application/octet-stream')
        try:
            expected_size = int(response.headers.get('Content-Length', 0))
            if expected_size < 0 or expected_size > MAX_ARCHIVE:
                raise UpdateError('更新压缩包过大')
            digest, count, started = hashlib.sha256(), 0, time.monotonic()
            last_report = started
            with partial.open('wb') as output:
                for chunk in response.iter_content(262144):
                    if cancel.is_set():
                        raise UpdateCancelled('预下载已取消')
                    count += len(chunk)
                    if count > MAX_ARCHIVE:
                        raise UpdateError('更新压缩包过大')
                    output.write(chunk)
                    digest.update(chunk)
                    if on_progress:
                        on_progress(count, expected_size)
                    if time.monotonic() - last_report >= 5:
                        self._debug('download_progress', received_bytes=count, expected_bytes=expected_size)
                        last_report = time.monotonic()
                    if self.bytes_per_second:
                        delay = count/self.bytes_per_second - (time.monotonic()-started)
                        if delay > 0 and cancel.wait(delay):
                            raise UpdateCancelled('预下载已取消')
            self.stage = 'archive_hash'
            self._debug('download_complete', received_bytes=count, expected_bytes=expected_size,
                        elapsed_seconds=round(time.monotonic()-started, 2))
            if expected_size and expected_size != count:
                raise UpdateError('更新压缩包未下载完整')
            if digest.hexdigest() != release.sha256.lower():
                self._debug('archive_hash_mismatch', expected_sha256=release.sha256.lower(), actual_sha256=digest.hexdigest())
                raise UpdateError('更新压缩包 SHA-256 校验失败')
            if cancel.is_set():
                raise UpdateCancelled('预下载已取消')
            partial.replace(destination)
            return destination
        finally:
            response.close()
            partial.unlink(missing_ok=True)
