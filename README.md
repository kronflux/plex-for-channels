# Plex for Channels

## About

**Plex for Channels** is a utility for generating dynamic `.m3u` playlists and `epg.xml` files from Plex's linear TV feed, suitable for IPTV clients such as Jellyfin, Channels DVR, and others.

This project is a fork of the original [jgomez177/plex-for-channels](https://github.com/jgomez177/plex-for-channels), with significant improvements in HLS proxying, token handling, dynamic routing, logo caching, and EPG integration.

## Running

The recommended way to run is using the published Docker container:

```bash
docker run -d --restart unless-stopped --network=host \
    -e PORT=[your_port_number_here] \
    --name plex-for-channels \
    ghcr.io/kronflux/plex-for-channels
```

Alternatively:

```bash
docker run -d --restart unless-stopped \
    -p [your_port_number_here]:7777 \
    --name plex-for-channels \
    ghcr.io/kronflux/plex-for-channels
```

Once running, access the status page to retrieve the playlist and EPG URLs:

```
http://127.0.0.1:[your_port_number_here]
```

## Sources

Besides Plex, the server reads channels from other free services. Each source has its own playlist and guide, and `all` combines them.

| Source | Playlist | Guide |
|--------|----------|-------|
| Plex | `/plex/playlist.m3u` | `/plex/epg.xml` |
| Roku | `/roku/playlist.m3u` | `/roku/epg.xml` |
| Samsung TV Plus | `/samsung/playlist.m3u` | `/samsung/epg.xml` |
| Pluto TV | `/pluto/playlist.m3u` | `/pluto/epg.xml` |
| Your own M3U lists | `/m3u-<name>/playlist.m3u` | none |
| Everything combined | `/all/playlist.m3u` | `/all/epg.xml` |

Roku and Samsung TV Plus channel lists, guides and playback go through a third party (the i.mjh.nz feeds and the jmp2.uk redirector). The Pluto TV guide comes from the same feeds. If that third party is unavailable, those parts stop working.

### Stream checks

Every stream is tested in the background: its playlist, its best variant and one video segment must download. A stream that fails two checks in a row is left out of the playlists, and it returns after one check passes. If more than half of a source fails in one round, that round is ignored, at most twice in a row, so a network outage does not hide everything.

Add `?health=all` to a playlist URL to list hidden channels too. `/status` shows what was measured for each source, and `/status.json?channels=1` lists every channel.

Results are kept in `data/health.json`. Mount `/app/data` as a volume to keep them when the container is replaced:

```bash
docker run -d --restart unless-stopped \
    -p [your_port_number_here]:7777 \
    -v plex-for-channels-data:/app/data \
    --name plex-for-channels \
    ghcr.io/kronflux/plex-for-channels
```

### The combined list

In `/all/playlist.m3u`, two channels from different sources become one entry only when their names match and their guides show the same programmes at the same times. The healthiest stream with the highest resolution plays, and the others are backups that are tried when it does not answer. Channels that share a name but show different programmes stay separate, labelled with their source, each with its own guide.

## Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `PORT`   | Port the server listens on. Override if necessary to avoid conflicts. | 7777 |
| `SOURCES` | Comma-separated sources to enable. Use `plex` for Plex only. | `plex,roku,samsung,pluto,m3u` |
| `SAMSUNG_REGION` | Samsung TV Plus region, or several separated by commas (`us`, `ca`, `gb`, `de` and others). Pick the one you are in: other regions are mostly refused. | `us` |
| `PLUTO_REGION` | Country code of the Pluto TV guide to use. `local` uses the country Pluto reports for your connection. | `local` |
| `M3U_URLS` | Your own lists as `name=url` pairs separated by `\|`. Names use lower-case letters and digits. | empty |
| `CHECK_STREAMS` | Set to `false` to turn stream checks off and list everything. | `true` |
| `CHECK_INTERVAL_MINUTES` | Minutes between check rounds (minimum 15). | 120 |
| `CHECK_FAILS_TO_HIDE` | Failed checks in a row before a stream is hidden. | 2 |

## URL Parameters

These parameters can be added to the `/playlist.m3u` or `/epg.xml` request URLs.

| Parameter  | Description |
|------------|-------------|
| `regions`  | Comma-separated list of geo regions to include in the playlist. Example: `regions=local,nyc`<br>Defaults to `local`. |
| `gracenote`| Use `include` to filter to streams that provide Gracenote EPG metadata, or `exclude` to filter those out. |

---

For updates, see the [Releases](https://github.com/kronflux/plex-for-channels/releases) page.
