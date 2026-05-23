<div align="center">

# iptv-catt

**Web-based IPTV browser and Chromecast launcher**

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.0+-000000?style=flat-square&logo=flask&logoColor=white)
![catt](https://img.shields.io/badge/catt-0.13+-FF6B35?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-green?style=flat-square)
![Chromecast](https://img.shields.io/badge/requires-Chromecast-4285F4?style=flat-square&logo=googlechrome&logoColor=white)

Browse any M3U/IPTV playlist in the browser and cast channels to a **Google Chromecast** on the same network with a single click. No media player required on the client — the Chromecast does all the heavy lifting via [catt](https://github.com/skorokithakis/catt).

</div>

---

## How it works

iptv-catt is a small Flask web app you run on any machine that can reach your Chromecast. It parses M3U playlists, stores them server-side, and when you click a channel it shells out to `catt` to instruct the Chromecast to pull the stream directly. The browser is only used for browsing — no video is proxied through the server.

---

## Requirements

- Python 3.11+
- A Google Chromecast on the same LAN as the host running the app

Everything else, including `catt`, is installed by `pip`.

---

## Setup

```sh
git clone <repo> iptv-catt && cd iptv-catt
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Run

```sh
source venv/bin/activate
python iptv.py                       # listen on all interfaces, port 5500
python iptv.py --host <ip>           # bind to a specific interface
python iptv.py --host <ip> --port 8080
```

Open `http://<host-ip>:5500` in any browser on the LAN.

---

## Playlist management

Load channels from any standard M3U file or URL. Multiple playlists can be loaded — new channels are merged in and duplicates (matched by URL) are silently skipped. Channels and entire groups can be deleted individually, each requiring confirmation. Deletions are persisted so they survive restarts.

The playlist is stored server-side and shared across all clients on the LAN — any browser that opens the app sees the same channel list.

---

## Casting workflow

1. Open the app and load an M3U file or URL
2. Click **Scan** to discover Chromecast devices on the network
   - If only one device is found it is selected automatically and remembered for all future sessions
   - If multiple devices are found a picker is shown
3. Click any channel — casting starts immediately
4. The channel appears as a card at the top of the main area showing cast status
5. Click **Stop** on the card to end playback
6. Previously cast channels remain as dimmed cards; click one to re-cast it (it moves back to the top)

---

## Features

| Feature | Detail |
|---|---|
| **Search** | Filters by channel name and group simultaneously |
| **Favourites** | Star any channel; favourites are pinned to the top of the list and persisted server-side |
| **History stack** | Every cast session is a card; re-casting moves the card to the top rather than duplicating it |
| **Debug mode** | Toggle button in the header reveals the raw `catt` command on each card for troubleshooting |
| **Keyboard navigation** | Arrow keys move through the channel list; Enter casts; F toggles favourite |
| **Shared state** | Playlist, selected device, favourites, and last viewed channel are all stored on the server and shared across clients |

---

## Keyboard shortcuts

| Key | Action |
|:---:|---|
| `↓` / `↑` | Navigate channel list |
| `Enter` | Cast focused channel |
| `F` | Toggle favourite on focused channel |

---

## Persistent files

Stored next to `iptv.py`, created automatically on first use:

| File | Contents |
|---|---|
| `playlist_cache.json` | Full merged channel list |
| `device_cache.json` | Last selected Chromecast |
| `favourites.json` | Starred channel URLs |
| `last_channel.json` | Last viewed channel |

---

---

## License

MIT License — Copyright (c) 2026 Rui Ribeiro + Claude

---

## Known limitations

- Streams that require custom `User-Agent` or `Referer` headers will fail with *"No suitable format was found"*. This is a catt/VLC limitation — the app has no way to inject headers into the cast request. Remove those channels from the list.
- `catt scan` has a 30 s timeout. The Chromecast must be on the same subnet as the host running the app.
- Maximum M3U upload size is 50 MB.
