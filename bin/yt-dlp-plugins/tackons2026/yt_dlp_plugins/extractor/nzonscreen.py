# NZ On Screen extractor override for yt-dlp (MediaRipper bundle), 2026-12-09.
# The site was rebuilt on a Brightcove player whose playback API is only
# reachable through NZ On Screen's own /api/v3/user/playback/<video id> POST,
# which hands out a short-lived edge-auth Bearer token for the Brightcove
# playback edge. Upstream NZOnScreenIE greps the removed data-video-config
# attribute and dies with "Unable to extract media data".
# Titles carry FairPlay + Widevine/PlayReady DRM, so downloading one needs a
# CDM; the extractor only lists them (with has_drm).
# No credentials or downloaded video are bundled.

import json

from yt_dlp.extractor.nzonscreen import NZOnScreenIE as _BuiltInNZOSIE
from yt_dlp.utils import ExtractorError, url_or_none


class NZOnScreenTackonIE(_BuiltInNZOSIE, plugin_name='tackons2026'):
    _VALID_URL = (
        r'https?://www\.nzonscreen\.com/'
        r'(?:title|m/player|all-music-videos|all-tv-series|all-documentaries|all-short-films|all-features)'
        r'/(?P<id>[^/?#]+)')
    _TESTS = [{
        'url': 'https://www.nzonscreen.com/title/shes-a-mod-1964',
        'only_matching': True,
    }, {
        'url': 'https://www.nzonscreen.com/m/player/ray-columbus-shes-a-mod',
        'only_matching': True,
    }]
    _PLAYBACK_PAYLOAD = {
        'platform': 'web',
        'name': 'nzonscreen',
        'appVersion': '1.0.0',
        'eventType': 'play',
        'device': {'deviceId': 'yt-dlp', 'model': 'Chrome', 'os': 'Windows'},
    }

    def _real_extract(self, url):
        display_id = self._match_id(url)
        webpage = self._download_webpage(url, display_id, 'Downloading title page')
        account_id = self._search_regex(
            r'\\"account_id\\":\\"(\d+)\\"', webpage, 'account id')
        bc_id = self._search_regex(
            r'\\"video_id\\":\\"?(\d{10,15})', webpage, 'video id')
        edge = self._download_json(
            'https://www.nzonscreen.com/api/v3/user/playback/%s' % bc_id,
            display_id, 'Asking NZ On Screen for the playback token',
            data=json.dumps(self._PLAYBACK_PAYLOAD).encode(),
            headers={'Content-Type': 'application/json', 'Referer': url})
        content = edge.get('content') or {}
        api_url = url_or_none(content.get('url'))
        if not api_url:
            raise ExtractorError(
                'NZ On Screen returned no playback for this title', expected=True)
        auth = (content.get('headers') or {}).get('Authorization')
        meta = self._download_json(
            api_url, display_id, 'Reading the playback manifest list',
            headers={'Authorization': auth} if auth else None)
        formats = []
        for src in meta.get('sources') or []:
            src_url = url_or_none(src.get('src'))
            if not src_url:
                continue
            is_hls = 'mpegURL' in (src.get('type') or '')
            f = {
                'url': src_url,
                'ext': 'm3u8' if is_hls else 'mpd',
                'format_id': src.get('type'),
                'protocol': 'm3u8_native' if is_hls else None,
                'height': src.get('avg_height'),
            }
            if src.get('key_systems'):
                f['has_drm'] = True
            formats.append(f)
        subtitles = {}
        for track in meta.get('text_tracks') or []:
            if track.get('kind') not in ('captions', 'subtitles'):
                continue
            lang = track.get('srclang') or 'en'
            subtitles.setdefault(lang, []).append({'url': track.get('src')})
        self._sort_formats(formats)
        return {
            'id': str(meta.get('id') or bc_id),
            'display_id': display_id,
            'title': meta.get('name') or display_id,
            'description': meta.get('description'),
            'duration': (meta.get('duration') / 1000.0) if meta.get('duration') else None,
            'thumbnail': meta.get('poster') or meta.get('thumbnail'),
            'uploader': account_id,
            'formats': formats,
            'subtitles': subtitles,
        }
