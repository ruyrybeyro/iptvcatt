#!/usr/bin/env python3
"""
iptv-catt  —  M3U/IPTV web player with Chromecast (catt) support
Flask backend: parses any M3U file or URL, scans for Cast devices,
returns channel list and catt commands.

Playlist is cached in memory and persisted to JSON on disk so it
survives restarts without re-parsing the source file.
"""

import json
import logging
import os
import re
import subprocess
from pathlib import Path

import requests
from flask import Flask, request, jsonify, render_template

# ── Config ────────────────────────────────────────────────────────────────────

BASE_DIR   = Path(__file__).parent
CACHE_FILE = BASE_DIR / 'playlist_cache.json'

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('iptv-catt')

app = Flask(__name__, template_folder=str(BASE_DIR / 'templates'))
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50 MB

# ── In-memory cache ───────────────────────────────────────────────────────────
# Structure: {'channels': [...], 'groups': [...], 'total': N, 'source': str}

_cache: dict = {}


def _build_response(channels: list[dict], source: str = '') -> dict:
    """Build the standard playlist response dict from a channel list."""
    groups: list[str] = []
    seen: set[str] = set()
    for c in channels:
        g = c['group']
        if g not in seen:
            groups.append(g)
            seen.add(g)
    return {
        'channels': channels,
        'groups':   groups,
        'total':    len(channels),
        'source':   source,
    }


DEVICE_FILE   = BASE_DIR / 'device_cache.json'
FAVS_FILE     = BASE_DIR / 'favourites.json'
LAST_CH_FILE  = BASE_DIR / 'last_channel.json'

def _save_device(device: dict) -> None:
    try:
        with open(DEVICE_FILE, 'w', encoding='utf-8') as f:
            json.dump(device, f)
        log.info('Device saved: %s (%s)', device.get('name'), device.get('ip'))
    except Exception as e:
        log.warning('Could not save device: %s', e)

def _load_device() -> dict:
    if not DEVICE_FILE.exists():
        return {}
    try:
        with open(DEVICE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        log.warning('Device cache unreadable: %s', e)
        return {}

def _load_json_set(path: Path) -> set:
    if not path.exists():
        return set()
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return set(json.load(f))
    except Exception:
        return set()

def _save_json_set(path: Path, data: set) -> None:
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(list(data), f)
    except Exception as e:
        log.warning('Could not save %s: %s', path.name, e)

def _load_last_channel() -> dict:
    if not LAST_CH_FILE.exists():
        return {}
    try:
        with open(LAST_CH_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}

def _save_last_channel(ch: dict) -> None:
    try:
        with open(LAST_CH_FILE, 'w', encoding='utf-8') as f:
            json.dump(ch, f, ensure_ascii=False)
    except Exception as e:
        log.warning('Could not save last channel: %s', e)

_saved_device:   dict = _load_device()
_favourites:     set  = _load_json_set(FAVS_FILE)
_last_channel:   dict = _load_last_channel()


def _save_cache(data: dict) -> None:
    """Persist playlist data to disk as JSON."""
    try:
        with open(CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        log.info('Playlist cache saved to %s (%d channels)', CACHE_FILE, data['total'])
    except Exception as e:
        log.warning('Could not save cache: %s', e)


def _load_cache() -> dict:
    """Load playlist data from disk JSON cache. Returns {} if absent/corrupt."""
    if not CACHE_FILE.exists():
        return {}
    try:
        with open(CACHE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        log.info('Playlist cache loaded from disk: %d channels (source: %s)',
                 data.get('total', 0), data.get('source', '—'))
        return data
    except Exception as e:
        log.warning('Cache file unreadable, ignoring: %s', e)
        return {}


# Auto-load cache at startup
_cache = _load_cache()

# ── M3U parser ────────────────────────────────────────────────────────────────

def parse_m3u(content: str) -> list[dict]:
    """Parse any #EXTM3U content into a list of channel dicts."""
    channels = []
    entries = re.split(r'(?=#EXTINF)', content)
    for entry in entries:
        if '#EXTINF' not in entry:
            continue
        lines = [l.strip() for l in entry.strip().splitlines() if l.strip()]
        extinf = next((l for l in lines if l.startswith('#EXTINF')), None)
        if not extinf:
            continue
        url = next(
            (l for l in lines if not l.startswith('#') and l.startswith('http')),
            None,
        )
        if not url:
            continue

        name_m  = re.search(r',(.+)$',              extinf)
        group_m = re.search(r'group-title="([^"]*)"', extinf)
        logo_m  = re.search(r'tvg-logo="([^"]*)"',   extinf)
        tvgid_m = re.search(r'tvg-id="([^"]*)"',     extinf)

        channels.append({
            'name':  name_m.group(1).strip() if name_m  else 'Unknown',
            'group': group_m.group(1)         if group_m else 'Other',
            'logo':  logo_m.group(1)          if logo_m  else '',
            'tvgid': tvgid_m.group(1)         if tvgid_m else '',
            'url':   url,
            'radio': 'radio="true"' in extinf,
        })
    return channels

# ── Routes ────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/channels', methods=['GET'])
def api_channels():
    """Return the currently cached playlist, or {} if none loaded yet."""
    if _cache:
        return jsonify(_cache)
    return jsonify({'total': 0, 'channels': [], 'groups': [], 'source': ''})


@app.route('/api/parse', methods=['POST'])
def api_parse():
    """
    Accept a file upload or a remote URL, parse it, merge into cache, and return it.
    Channels with duplicate URLs are skipped. New groups are appended.
    """
    global _cache
    content = None
    source  = ''

    if 'file' in request.files and request.files['file'].filename:
        f       = request.files['file']
        source  = f.filename
        content = f.read().decode('utf-8', errors='replace')

    elif request.is_json and request.json.get('url'):
        source = request.json['url']
        try:
            resp = requests.get(source, timeout=20,
                                headers={'User-Agent': 'Mozilla/5.0'})
            resp.raise_for_status()
            content = resp.text
        except Exception as e:
            return jsonify({'error': f'Failed to fetch URL: {e}'}), 400

    else:
        return jsonify({'error': 'No file or URL provided'}), 400

    new_channels = parse_m3u(content)
    if not new_channels:
        return jsonify({'error': 'No valid channels found in file'}), 400

    # Merge: skip channels whose URL already exists
    existing_urls = {c['url'] for c in _cache.get('channels', [])}
    added = [c for c in new_channels if c['url'] not in existing_urls]

    merged_channels = _cache.get('channels', []) + added

    # Rebuild ordered groups preserving existing order, appending new ones
    seen, merged_groups = set(), []
    for c in merged_channels:
        g = c['group']
        if g not in seen:
            merged_groups.append(g)
            seen.add(g)

    data   = {'channels': merged_channels, 'groups': merged_groups,
              'total': len(merged_channels), 'source': source}
    _cache = data
    _save_cache(data)
    log.info('Merged playlist from "%s": %d added, %d total', source, len(added), data['total'])
    return jsonify({
        'ok':      True,
        'added':   len(added),
        'skipped': len(new_channels) - len(added),
        'total':   data['total'],
        'source':  source,
        'groups':  merged_groups,
    })


@app.route('/api/cache/clear', methods=['POST'])
def api_cache_clear():
    """Wipe in-memory cache and delete the disk file."""
    global _cache
    _cache = {}
    try:
        CACHE_FILE.unlink(missing_ok=True)
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    log.info('Playlist cache cleared')
    return jsonify({'ok': True})


@app.route('/api/favourites', methods=['GET'])
def api_favs_get():
    return jsonify({'favourites': list(_favourites)})

@app.route('/api/favourites', methods=['POST'])
def api_favs_set():
    global _favourites
    data = request.json or {}
    url  = data.get('url')
    if not url:
        return jsonify({'error': 'url required'}), 400
    if data.get('fav'):
        _favourites.add(url)
    else:
        _favourites.discard(url)
    _save_json_set(FAVS_FILE, _favourites)
    return jsonify({'ok': True, 'fav': url in _favourites})


@app.route('/api/last_channel', methods=['GET'])
def api_last_ch_get():
    return jsonify(_last_channel)

@app.route('/api/last_channel', methods=['POST'])
def api_last_ch_set():
    global _last_channel
    data = request.json or {}
    if not data.get('url'):
        return jsonify({'error': 'url required'}), 400
    _last_channel = data
    _save_last_channel(_last_channel)
    return jsonify({'ok': True})


@app.route('/api/device', methods=['GET'])
def api_device_get():
    """Return the last selected Cast device."""
    return jsonify(_saved_device)

@app.route('/api/device', methods=['POST'])
def api_device_set():
    """Persist the selected Cast device."""
    global _saved_device
    data = request.json or {}
    if not data.get('ip'):
        return jsonify({'error': 'ip required'}), 400
    _saved_device = data
    _save_device(_saved_device)
    return jsonify({'ok': True})


@app.route('/api/cast/stop', methods=['POST'])
def api_cast_stop():
    """Run: catt -d <ip> stop"""
    data   = request.json or {}
    device = data.get('device')
    if not device:
        return jsonify({'error': 'device required'}), 400
    try:
        result = subprocess.run(
            ['catt', '-d', device, 'stop'],
            capture_output=True, text=True, timeout=10,
        )
        return jsonify({
            'ok':     result.returncode == 0,
            'stdout': result.stdout.strip(),
            'stderr': result.stderr.strip(),
        })
    except FileNotFoundError:
        return jsonify({'error': 'catt not found in PATH'}), 500
    except subprocess.TimeoutExpired:
        return jsonify({'error': 'catt timed out'}), 504
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/group/delete', methods=['POST'])
def api_group_delete():
    """Remove all channels belonging to a group and persist."""
    global _cache
    data  = request.json or {}
    group = data.get('group')
    if not group:
        return jsonify({'error': 'group required'}), 400
    if not _cache:
        return jsonify({'error': 'no playlist loaded'}), 400
    before = len(_cache['channels'])
    _cache['channels'] = [c for c in _cache['channels'] if c['group'] != group]
    seen, groups = set(), []
    for c in _cache['channels']:
        g = c['group']
        if g not in seen:
            groups.append(g)
            seen.add(g)
    _cache['groups'] = groups
    _cache['total']  = len(_cache['channels'])
    _save_cache(_cache)
    removed = before - len(_cache['channels'])
    log.info('Deleted group "%s": %d channels removed', group, removed)
    return jsonify({'ok': True, 'removed': removed})


@app.route('/api/channel/delete', methods=['POST'])
def api_channel_delete():
    """Remove a channel by URL from the in-memory cache and persist."""
    global _cache
    data = request.json or {}
    url  = data.get('url')
    if not url:
        return jsonify({'error': 'url required'}), 400
    if not _cache:
        return jsonify({'error': 'no playlist loaded'}), 400
    before = len(_cache['channels'])
    _cache['channels'] = [c for c in _cache['channels'] if c['url'] != url]
    # Rebuild groups preserving order
    seen, groups = set(), []
    for c in _cache['channels']:
        g = c['group']
        if g not in seen:
            groups.append(g)
            seen.add(g)
    _cache['groups'] = groups
    _cache['total']  = len(_cache['channels'])
    _save_cache(_cache)
    removed = before - len(_cache['channels'])
    log.info('Deleted %d channel(s) with url: %s', removed, url)
    return jsonify({'ok': True, 'removed': removed})


@app.route('/api/cast', methods=['POST'])
def api_cast():
    """Actually run: catt -d <device> cast <url>"""
    data   = request.json or {}
    device = data.get('device')
    url    = data.get('url')
    if not device or not url:
        return jsonify({'error': 'device and url required'}), 400
    try:
        result = subprocess.run(
            ['catt', '-d', device, 'cast', url],
            capture_output=True, text=True, timeout=15
        )
        return jsonify({
            'ok':     result.returncode == 0,
            'stdout': result.stdout.strip(),
            'stderr': result.stderr.strip(),
        })
    except FileNotFoundError:
        return jsonify({'error': 'catt not found in PATH'}), 500
    except subprocess.TimeoutExpired:
        return jsonify({'error': 'catt timed out'}), 504
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/scan', methods=['GET'])
def api_scan():
    """Run `catt scan` and return discovered Cast devices."""
    try:
        result = subprocess.run(
            ['catt', 'scan'],
            capture_output=True, text=True, timeout=30,
        )
        output = result.stdout + result.stderr
        devices = []
        for line in output.splitlines():
            line = line.strip()
            if not line or line.lower().startswith('scanning'):
                continue
            # catt scan output: "192.168.1.91 - Friendly Name"
            m = re.match(r'^([\d.]+)\s+-\s+(.+)$', line)
            if m:
                devices.append({'ip': m.group(1).strip(), 'name': m.group(2).strip()})
            else:
                devices.append({'ip': '', 'name': line})
        return jsonify({'devices': devices, 'raw': output})
    except FileNotFoundError:
        return jsonify({'error': 'catt not found in PATH'}), 500
    except subprocess.TimeoutExpired:
        return jsonify({'error': 'catt scan timed out after 30 s'}), 504
    except Exception as e:
        return jsonify({'error': str(e)}), 500


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='iptv-catt — IPTV web player with Chromecast support')
    parser.add_argument('--host', default='0.0.0.0', help='Bind address (default: 0.0.0.0)')
    parser.add_argument('--port', type=int, default=5500, help='Port (default: 5500)')
    args = parser.parse_args()
    log.info('Listening on %s:%d', args.host, args.port)
    app.run(host=args.host, port=args.port, debug=False)
