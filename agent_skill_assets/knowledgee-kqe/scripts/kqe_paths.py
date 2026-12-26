"""Shared KQE data contracts. No channel API credentials or publishing calls."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib import request, error, parse
import hashlib
import ipaddress
import json
import math
import os
import re
import signal
import socket
import subprocess
import time

SCHEMA_VERSION = '2.0'
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_ESCALATED = 2
EXIT_BLOCKED = 3
EXIT_REVIEW_REQUIRED = 4

DEFAULT_LOCK_TIMEOUT = 15.0
DEFAULT_DNS_TIMEOUT = 5.0
DEFAULT_HTTP_PER_URL_TIMEOUT = 8.0
DEFAULT_HTTP_TOTAL_TIMEOUT = 30.0
MAX_HTTP_REDIRECTS = 5
TRANSIENT_HTTP_CODES = {408, 429, 500, 502, 503, 504}


class OperationalError(RuntimeError):
    """Base error for transient operational, lock, DNS/HTTP, or subprocess timeout failures."""


class OperationalTimeoutError(OperationalError):
    """Transient lock or subprocess timeout; maps to BLOCKED (exit 3) without burning repairs."""


class LockTimeoutError(OperationalTimeoutError):
    """Raised when an exclusive file lock cannot be acquired within the bounded deadline."""


class SubprocessTimeoutError(OperationalTimeoutError):
    """Raised when a bounded subprocess exceeds its deadline and its process group is terminated."""


@contextmanager
def acquire_lock(lock_path, timeout=DEFAULT_LOCK_TIMEOUT, poll=0.05):
    """Acquire an exclusive flock with a bounded monotonic wait deadline."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout))
    with lock_path.open('a+') as stream:
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f'Timed out after {timeout:g}s waiting for lock {lock_path}'
                    )
                time.sleep(min(poll, max(0.005, deadline - time.monotonic())))
        try:
            yield stream
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def duration_timeout(duration_sec, *, floor=60.0, factor=3.0, ceiling=1800.0):
    """Compute a duration-aware subprocess timeout bounded to [floor, ceiling]."""
    try:
        dur = float(duration_sec)
        if not math.isfinite(dur) or dur < 0:
            dur = 0.0
    except (TypeError, ValueError):
        dur = 0.0
    return min(float(ceiling), max(float(floor), float(floor) + dur * float(factor)))


def _kill_process_group(proc):
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = None
    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGTERM)
        else:
            proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def run_bounded_subprocess(
    argv,
    *,
    timeout,
    capture_output=True,
    text=True,
    cwd=None,
    env=None,
    stdin=subprocess.DEVNULL,
    check=False,
):
    """Run a subprocess in its own process group and kill the whole group on timeout."""
    stdout_pipe = subprocess.PIPE if capture_output else None
    stderr_pipe = subprocess.PIPE if capture_output else None
    kwargs = dict(
        stdin=stdin,
        stdout=stdout_pipe,
        stderr=stderr_pipe,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )
    if text:
        kwargs.update(text=True, encoding='utf-8', errors='replace')
    proc = subprocess.Popen(argv, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
        raise SubprocessTimeoutError(
            f'{argv[0]} timed out after {timeout:g}s (process group terminated)'
        ) from exc
    result = subprocess.CompletedProcess(argv, proc.returncode, out, err)
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, argv, output=out, stderr=err)
    return result

FOLDERS = {'manager': '01_brief', 'script': '02_script', 'factcheck': '02_script',
           'visual': '03_visuals', 'video': '04_edit'}
STAGES = ('manager', 'script', 'visual', 'video')

PILLAR_TAXONOMY = {
    1: 'Optical Perception Lab',
    2: 'Psychoacoustics',
    3: 'Everyday Indian Tech X-Ray',
    4: 'Behavioral Psychology & Mind Traps',
    5: 'Neuroscience & Brain Bio-Hacks',
    6: 'Mathematical Finance & Money Logic',
    7: 'Hidden Everyday Engineering & Space/Physics',
    8: 'Education',
    9: 'Comedy (Edutainment)',
    10: 'Geopolitics & Global Strategy',
}

CANONICAL_CLAIM_TYPES = {'factual', 'statistic', 'scientific', 'geopolitical', 'quote', 'other'}
CLAIM_TYPE_ALIASES = {
    'factual': 'factual',
    'historical': 'factual',
    'scientific': 'scientific',
    'technical': 'scientific',
    'statistic': 'statistic',
    'financial': 'statistic',
    'quote': 'quote',
    'attribution': 'quote',
    'geopolitical': 'geopolitical',
    'other': 'other',
}


def report_path(root, stage):
    return Path(root) / FOLDERS[stage] / f'kqe_{stage}_report.json'


def now():
    return datetime.now(timezone.utc).isoformat()


def local(base, relative):
    base = Path(base).resolve()
    if not isinstance(relative, (str, Path)) or Path(relative).is_absolute():
        raise ValueError('expected relative path')
    p = (base / relative).resolve()
    if not p.is_relative_to(base) or p == base:
        raise ValueError('path escapes allowed directory')
    return p


def _unique(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError('duplicate JSON key')
    return d


def _invalid(value):
    raise ValueError(f'invalid numeric value {value}')


def load(path):
    with Path(path).open(encoding='utf-8-sig') as f:
        return json.load(f, object_pairs_hook=_unique, parse_constant=_invalid,
                         parse_float=lambda v: float(v) if math.isfinite(float(v)) else _invalid(v))


def atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(temp, path)
            try:
                dfd = os.open(str(path.parent), os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass
        finally:
            temp.unlink(missing_ok=True)


def save(path, obj):
    atomic_text(path, json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + '\n')


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False,
                          separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def row(id, passed, measured, threshold, message='', kind='code', origin='core'):
    return {'id': id, 'type': kind, 'passed': bool(passed), 'measured': measured,
            'threshold': threshold, 'message': message, 'rule_origin': origin}


def canonical_report(stage, attempt, status, checks, escalation_note='',
                     input_digest='', max_attempts=2, extra=None):
    failed = [c for c in checks if c.get('passed') is not True]
    report = {
        'schema_version': SCHEMA_VERSION,
        'stage': stage,
        'attempt': attempt,
        'max_attempts': max_attempts,
        'status': status,
        'checks': checks,
        'failed_checks': failed,
        'escalation_note': escalation_note or '',
        'timestamp': now(),
        'input_digest': input_digest or '',
    }
    if extra:
        for k, v in extra.items():
            if k not in report:
                report[k] = v
    return report


def text(s):
    return isinstance(s, str) and bool(s.strip())


def number(n):
    return type(n) in (int, float) and math.isfinite(n)


def words(s):
    # Keep Devanagari combining marks with their words; don't count standalone punctuation.
    return sum(any(c.isalnum() for c in token) for token in re.split(r'[\s—–…/|,!?;:]+', s))


_PLATFORM_ALIASES = {
    'shorts': 'shorts', 'short': 'shorts', 'youtube_short': 'shorts', 'youtube_shorts': 'shorts',
    'reels': 'reels', 'reel': 'reels', 'instagram_reel': 'reels', 'instagram_reels': 'reels', 'ig_reel': 'reels', 'ig_reels': 'reels',
    'long_form': 'long_form', 'longform': 'long_form', 'youtube_long': 'long_form', 'long': 'long_form',
}


def normalize_platform(value):
    if not isinstance(value, str):
        raise KeyError(value)
    key = value.strip().lower()
    if key not in _PLATFORM_ALIASES:
        raise KeyError(value)
    return _PLATFORM_ALIASES[key]


def normalize_claim_type(value):
    if not isinstance(value, str):
        raise ValueError('invalid or missing claim_type')
    key = value.strip().lower()
    if key not in CLAIM_TYPE_ALIASES:
        raise ValueError('invalid or missing claim_type')
    return CLAIM_TYPE_ALIASES[key]


def platform_of(brief):
    vals = []
    for k in ('platform', 'primary_format', 'format'):
        if k in brief and brief[k] is not None:
            vals.append(normalize_platform(brief[k]))
    if not vals:
        raise KeyError('platform')
    if len(set(vals)) != 1:
        raise ValueError(f'conflicting platform/format fields in brief: {vals}')
    return vals[0]


def target_duration_of(brief):
    vals = []
    for k in ('target_duration', 'duration_sec', 'target_duration_sec'):
        if k in brief and brief[k] is not None:
            vals.append(brief[k])
    if not vals:
        raise KeyError('target_duration')
    if not all(number(v) for v in vals):
        raise ValueError('target_duration must be a finite number')
    if len({float(v) for v in vals}) != 1:
        raise ValueError(f'conflicting target_duration fields in brief: {vals}')
    return vals[0]


def dimensions(brief):
    return {'shorts': (1080, 1920), 'reels': (1080, 1920), 'long_form': (1920, 1080)}[platform_of(brief)]


def bounds(brief):
    if 'duration_tolerance_sec' in brief and brief['duration_tolerance_sec'] is not None:
        raise ValueError("Unsupported field 'duration_tolerance_sec'; use fractional 'tolerance' in [0, 1)")
    t, tol = target_duration_of(brief), brief.get('tolerance', 0.1)
    if not (number(t) and t > 0 and number(tol) and 0 <= tol < 1):
        raise ValueError('target_duration > 0; 0 <= tolerance < 1')
    return round(t * (1 - tol), 9), round(t * (1 + tol), 9)


def _resolve_addrs_bounded(host, port, dns_timeout=DEFAULT_DNS_TIMEOUT):
    pool = ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    try:
        return fut.result(timeout=max(0.1, float(dns_timeout)))
    except FuturesTimeoutError as exc:
        raise TimeoutError(f'DNS lookup timed out after {dns_timeout:g}s for {host}') from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _public(url, dns_timeout=DEFAULT_DNS_TIMEOUT):
    u = parse.urlsplit(url)
    if u.scheme not in ('http', 'https') or not u.hostname or u.username is not None or any(c.isspace() for c in url):
        raise ValueError('public HTTP(S) URL required')
    for addr in _resolve_addrs_bounded(u.hostname, u.port or (80 if u.scheme == 'http' else 443), dns_timeout=dns_timeout):
        ip = ipaddress.ip_address(addr[4][0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError('non-public URL')


class _Redirect(request.HTTPRedirectHandler):
    max_redirections = MAX_HTTP_REDIRECTS

    def __init__(self, dns_timeout=DEFAULT_DNS_TIMEOUT, deadline=None):
        self._dns_timeout = dns_timeout
        self._deadline = deadline

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        rem = self._dns_timeout
        if self._deadline is not None:
            rem = min(rem, max(0.1, self._deadline - time.monotonic()))
            if self._deadline - time.monotonic() <= 0:
                raise TimeoutError('HTTP batch deadline exceeded during redirect')
        _public(newurl, dns_timeout=rem)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def is_transient_http_status(status):
    """True when an http_status() return value represents a transient operational failure."""
    if isinstance(status, int):
        return status in TRANSIENT_HTTP_CODES
    if isinstance(status, str):
        if status.startswith(('TimeoutError:', 'TRANSIENT_HTTP:')):
            return True
        if status.startswith('URLError:'):
            low = status.lower()
            return any(tok in low for tok in (
                'timed out', 'timeout', 'temporary failure', 'name or service not known',
                'nodename nor servname', 'connection reset', 'connection refused',
                'network is unreachable', 'try again', 'eof occurred',
            ))
    return False


def http_status(url, *, per_url_timeout=DEFAULT_HTTP_PER_URL_TIMEOUT,
                dns_timeout=DEFAULT_DNS_TIMEOUT, deadline=None):
    try:
        if not text(url):
            return 'invalid URL'
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return 'TimeoutError: HTTP total deadline exceeded'
            eff_dns = min(float(dns_timeout), rem)
            eff_http = min(float(per_url_timeout), rem)
        else:
            eff_dns = float(dns_timeout)
            eff_http = float(per_url_timeout)
        _public(url, dns_timeout=eff_dns)
        opener = request.build_opener(_Redirect(dns_timeout=eff_dns, deadline=deadline))
        for method in ('HEAD', 'GET'):
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return 'TimeoutError: HTTP total deadline exceeded'
                eff_http = min(float(per_url_timeout), rem)
            req = request.Request(url, method=method, headers={'User-Agent': 'Knowledgee-KQE/1.0'})
            try:
                with opener.open(req, timeout=max(0.1, eff_http)) as response:
                    return response.status
            except error.HTTPError as exc:
                exc.close()
                if method == 'HEAD' and exc.code in (405, 501):
                    continue
                return exc.code
    except Exception as exc:
        return f'{type(exc).__name__}: {exc}'


def url_rows(urls, prefix, *, per_url_timeout=DEFAULT_HTTP_PER_URL_TIMEOUT,
             total_timeout=DEFAULT_HTTP_TOTAL_TIMEOUT, dns_timeout=DEFAULT_DNS_TIMEOUT):
    if not urls:
        return []
    result = []
    deadline = time.monotonic() + max(1.0, float(total_timeout))
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        futures = [
            (i, url, pool.submit(
                http_status,
                url,
                per_url_timeout=per_url_timeout,
                dns_timeout=dns_timeout,
                deadline=deadline,
            ))
            for i, url in enumerate(urls, 1)
        ]
        for i, url, fut in futures:
            rem = deadline - time.monotonic()
            if rem <= 0:
                status = f'TimeoutError: HTTP batch deadline ({total_timeout:g}s) exceeded'
            else:
                try:
                    status = fut.result(timeout=rem)
                except FuturesTimeoutError:
                    status = f'TimeoutError: HTTP batch deadline ({total_timeout:g}s) exceeded'
                except Exception as exc:
                    status = f'{type(exc).__name__}: {exc}'
            passed = isinstance(status, int) and (200 <= status < 300 or status == 403)
            if passed:
                label = 'WARNING: 403 — verify manually; bot blocking possible. ' if status == 403 else ''
                result.append(row(f'{prefix}_{i}', True, status, 'HTTP 2xx (403 warning)', label + str(url)))
            elif is_transient_http_status(status):
                result.append(row(
                    f'{prefix}_{i}', False, f'TRANSIENT_HTTP: {status}',
                    'HTTP 2xx (403 warning)',
                    f'TRANSIENT_OPERATIONAL: {status} — {url}',
                ))
            else:
                result.append(row(f'{prefix}_{i}', False, status, 'HTTP 2xx (403 warning)', str(url)))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return result


def url_shape_ok(url):
    """Validate public HTTP(S) URL syntax without live DNS/network calls."""
    if not text(url):
        return False, 'invalid URL'
    try:
        u = parse.urlsplit(url)
        if (u.scheme not in ('http', 'https') or not u.hostname
                or u.username is not None or u.password is not None
                or any(c.isspace() for c in url)):
            return False, 'public HTTP(S) URL required'
        _ = u.port  # reject malformed port numbers
        host = u.hostname.strip().lower()
        if host in ('localhost', 'localhost.localdomain') or host.endswith('.local'):
            return False, 'non-public URL'
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global or ip.is_multicast:
                return False, 'non-public URL'
        except ValueError:
            if '.' not in host:
                return False, 'invalid URL hostname'
        return True, 'syntax valid (HTTP skipped)'
    except Exception as exc:
        return False, f'{type(exc).__name__}: {exc}'


def url_shape_rows(urls, prefix):
    if not urls:
        return []
    result = []
    for i, url in enumerate(urls, 1):
        ok, status = url_shape_ok(url)
        result.append(row(f'{prefix}_{i}', ok, status, 'valid public HTTP(S) URL', str(url)))
    return result
